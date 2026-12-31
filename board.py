"""The board: which loop builds which milestone, when several loops work on one project (BOARD_BRANCH).

Usage:
  board.py take [--keep M] [--last-question N]
                             claim a milestone for this loop, or find the claim it has; prints one line:
                               mine M22 200     this loop already had it (the number: see "Question numbers")
                               taken M22 200    claimed now
                               other M22 name   --keep names a milestone another loop has claimed
                               wait <why>       milestones are left, but none is free to start now
                               finished         no milestone is left to claim
  board.py watch [--milestone M]
                             print "lost M name" when the claim on M is no longer this loop's, and
                             "stale M name seen" once for every other loop's claim that went silent
  board.py beat --pid P      refresh this loop's claim every BOARD_BEAT_S seconds while process P lives
  board.py release M [--force]
                             remove a claim, whoever has it (the owner, for a loop that is gone); a claim
                             that is not silent yet needs --force
  board.py list              print the claims

The board is an orphan branch of the project's own remote. It holds one file per claimed milestone,
claims/<id> ("key: value" lines: loop, id, claimed, seen, questions), and the file `questions`, the highest
question number given out. A change is a commit pushed without force: when another loop pushed first the push
is refused, the board is fetched again and the change decided again on what it says now, so two loops never
hold one milestone. The board's own clone is log/board; the project's checkout never sees the branch.

What may be claimed: the first milestone of the base branch's MILESTONES.md, in file order, that is not
finished (it has no archive on the base branch), not claimed, and whose dependencies are finished. A line
"depends: M17, M22" (or "depends: none") of its own in the milestone's section names them; a milestone without
the line depends on every milestone before it.

Question numbers: every claim gets a block of 100 above all blocks given before; the number printed by `take`
is the one below the block, which the fresh QUESTIONS.md carries as its "Last id used" line.

A claim belongs to one checkout, not to a name: log/board.id holds a random id, so two loops that were given
one LOOP_NAME do not share a claim. Exit status: 0, 1 when the remote cannot be reached or refuses the push
(nothing changed), 2 for a wrong use. Settings come from the environment, then from autoloop.env.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
import contextlib
import datetime as dt
import fcntl
import os
import pathlib
import random
import re
import socket
import subprocess
import sys
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
AUTOLOOP_DIR = pathlib.Path(os.environ.get("AUTOLOOP_DIR") or HERE.parent).resolve()
LOG_DIR = AUTOLOOP_DIR / "log"
CLONE = LOG_DIR / "board"
LOCK_FILE = LOG_DIR / "board.lock"
ID_FILE = LOG_DIR / "board.id"
TOLD_FILE = LOG_DIR / "board.stale"
QUESTION_BLOCK = 100
PUSH_ATTEMPTS = 8
GIT_TIMEOUT_S = 120
MILESTONE_RE = re.compile(r"^M\d+$")
README = """# The autoloops' board

Written by the autoloop wrappers (core/board.py), not by hand and never merged:
which loop builds which milestone. To free the milestone of a loop that is gone:
`python3 -I core/board.py release M<n>` in the project's autoloop directory.
"""


class Unreachable(Exception):
    """The remote did not answer, or kept refusing the push."""


def load_env() -> dict[str, str]:
    """The process environment, and under it the KEY=value lines of autoloop.env."""
    env = dict(os.environ)
    env_file = AUTOLOOP_DIR / "autoloop.env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return env


def now() -> str:
    """The time as the board writes it."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def age_s(stamp: str) -> float:
    """Seconds since a time the board wrote; a time that cannot be read is infinitely old."""
    try:
        then = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return float("inf")
    return (dt.datetime.now(dt.timezone.utc) - then).total_seconds()


def clean(name: str) -> str:
    """A loop's name as it may stand in a file, a log line and a message."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")[:40] or "loop"


def sections(text: str) -> Iterator[tuple[str, list[str]]]:
    """The milestones of a MILESTONES.md in order: the id and the lines of its section, code fences left out."""
    current: tuple[str, list[str]] | None = None
    fenced = False
    for line in text.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            if current:
                yield current
            heading = re.match(r"^## (M\d+):", line)
            current = (heading[1], []) if heading else None
        elif not fenced and current:
            current[1].append(line)
    if current:
        yield current


def dependencies(text: str) -> dict[str, list[str]]:
    """Every milestone of a MILESTONES.md, in file order, with the ids it depends on."""
    result: dict[str, list[str]] = {}
    for milestone, lines in sections(text):
        named = next((line.split(":", 1)[1].strip() for line in lines if line.startswith("depends:")), None)
        before = list(result)
        if named is None:
            result[milestone] = before
        elif named.lower() == "none":
            result[milestone] = []
        else:
            words = [word for word in re.split(r"[\s,]+", named) if word]
            # A line that is not a plain list of ids is not guessed at: the safe reading is "all before it".
            result[milestone] = words if words and all(map(MILESTONE_RE.match, words)) else before
    return result


class Claim:
    """One claims/<milestone> file."""

    def __init__(self, milestone: str, fields: dict[str, str]) -> None:
        self.milestone = milestone
        self.fields = fields

    @property
    def loop(self) -> str:
        return clean(self.fields.get("loop", "unknown"))

    @property
    def seen(self) -> str:
        return self.fields.get("seen", "")

    @property
    def last_question(self) -> int:
        """The number below the claim's block of question numbers."""
        first = self.fields.get("questions", "").split("-")[0]
        return int(first) - 1 if first.isdigit() else 0

    def text(self) -> str:
        return "".join(f"{key}: {value}\n" for key, value in self.fields.items())


class Board:
    """The board's clone and the project it belongs to."""

    def __init__(self, env: dict[str, str]) -> None:
        self.branch = env.get("BOARD_BRANCH", "")
        self.remote = env.get("GIT_REMOTE") or "origin"
        self.base = env.get("BASE_BRANCH") or "main"
        self.name = clean(env.get("LOOP_NAME") or socket.gethostname())
        self.stale_s = float(env.get("BOARD_STALE_H") or 6) * 3600
        self.beat_s = float(env.get("BOARD_BEAT_S") or 3600)
        self.repo = pathlib.Path(
            env.get("AUTOLOOP_REPO") or self.git(AUTOLOOP_DIR, "rev-parse", "--show-toplevel").stdout.strip()
        ).resolve()
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        if not ID_FILE.exists():
            ID_FILE.write_text(uuid.uuid4().hex + "\n")
        self.id = ID_FILE.read_text().strip()

    @staticmethod
    def git(where: pathlib.Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """Runs git in a directory, without ever asking for a password."""
        try:
            return subprocess.run(
                ["git", "-C", str(where), *args],
                check=check,
                capture_output=True,
                text=True,
                timeout=GIT_TIMEOUT_S,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except subprocess.TimeoutExpired as error:
            raise Unreachable(f"git {args[0]} took longer than {GIT_TIMEOUT_S} s") from error
        except subprocess.CalledProcessError as error:
            raise Unreachable(f"git {args[0]}: {error.stderr.strip()[-300:]}") from error

    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        """One process of this checkout at a time works in the clone (the loop, its beat, the owner)."""
        with LOCK_FILE.open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def sync(self) -> None:
        """Brings the clone to what the remote's board says; a board that does not exist yet is an empty one."""
        url = self.git(self.repo, "remote", "get-url", self.remote).stdout.strip()
        if not (CLONE / ".git").exists():
            self.git(LOG_DIR, "init", "-q", str(CLONE))
        self.git(CLONE, "config", "remote.origin.url", url)
        for key, fallback in (("user.name", "autoloop"), ("user.email", "autoloop@localhost")):
            value = self.git(self.repo, "config", key, check=False).stdout.strip()
            self.git(CLONE, "config", key, value or fallback)
        self.git(CLONE, "config", "commit.gpgsign", "false")
        found = self.git(CLONE, "ls-remote", "--exit-code", "origin", f"refs/heads/{self.branch}", check=False)
        if found.returncode == 0:
            self.git(CLONE, "fetch", "-q", "origin", f"refs/heads/{self.branch}")
            self.git(CLONE, "checkout", "-q", "-f", "-B", "board", "FETCH_HEAD")
            self.git(CLONE, "clean", "-q", "-f", "-d")
        elif found.returncode == 2:  # the remote answered and has no such branch
            self.git(CLONE, "symbolic-ref", "HEAD", "refs/heads/board")
            self.git(CLONE, "update-ref", "-d", "refs/heads/board")
            self.git(CLONE, "read-tree", "--empty")
            self.git(CLONE, "clean", "-q", "-f", "-d", "-x")
            (CLONE / "README.md").write_text(README)
        else:
            raise Unreachable(found.stderr.strip()[-300:])

    def change(self, subject: str, decide: Callable[[], object]) -> object:
        """Fetches the board, lets `decide` change its files, and pushes them as one commit.

        A refused push means that another loop was faster: the board is fetched and `decide` runs again.
        A push that arrived although git reported a failure is found by the next fetch in the same way.
        """
        with self.locked():
            error = ""
            for attempt in range(PUSH_ATTEMPTS):
                if attempt:
                    time.sleep(random.uniform(0.1, 0.5) * attempt)
                self.sync()
                result = decide()
                self.git(CLONE, "add", "--all")
                if self.git(CLONE, "diff", "--cached", "--quiet", check=False).returncode == 0:
                    return result
                self.git(CLONE, "commit", "-q", "-m", f"{self.name}: {subject}")
                pushed = self.git(CLONE, "push", "-q", "origin", f"HEAD:refs/heads/{self.branch}", check=False)
                if pushed.returncode == 0:
                    return result
                error = pushed.stderr.strip()[-300:]
            raise Unreachable(f"the push was refused {PUSH_ATTEMPTS} times: {error}")

    def claims(self) -> dict[str, Claim]:
        """The claims in the clone, by milestone."""
        result = {}
        for path in sorted((CLONE / "claims").glob("M*")):
            if MILESTONE_RE.match(path.name):
                pairs = (line.split(":", 1) for line in path.read_text().splitlines() if ":" in line)
                result[path.name] = Claim(path.name, {key.strip(): value.strip() for key, value in pairs})
        return result

    def owns(self, claim: Claim | None) -> bool:
        return claim is not None and claim.fields.get("id") == self.id

    def write(self, claim: Claim) -> None:
        (CLONE / "claims").mkdir(exist_ok=True)
        (CLONE / "claims" / claim.milestone).write_text(claim.text())

    def project(self) -> tuple[dict[str, list[str]], set[str]]:
        """The base branch as the remote has it now: its milestones with their dependencies, and the finished ones."""
        self.git(self.repo, "fetch", "-q", self.remote, self.base)
        ref = self.git(self.repo, "rev-parse", "FETCH_HEAD").stdout.strip()
        milestones = dependencies(self.git(self.repo, "show", f"{ref}:MILESTONES.md").stdout)
        archive = (AUTOLOOP_DIR / "archive").relative_to(self.repo).as_posix()
        listed = self.git(self.repo, "ls-tree", "--name-only", f"{ref}:{archive}", check=False)
        return milestones, set(listed.stdout.split())

    def take(self, keep: str, last_question: int) -> str:
        """Claims a milestone; see the module's usage for the line returned."""
        milestones, finished = self.project()

        def decide() -> str:
            claims = self.claims()
            for milestone in list(claims):
                if milestone in finished:  # merged, whether or not its loop still runs
                    (CLONE / "claims" / milestone).unlink()
                    del claims[milestone]
            for milestone, claim in claims.items():
                if self.owns(claim):
                    return f"mine {milestone} {claim.last_question}"
            open_ones = [m for m in milestones if m not in finished]
            if keep and keep not in finished:
                if keep in claims:
                    return f"other {keep} {claims[keep].loop}"
                return self.claim(keep, last_question)
            unclaimed = [m for m in open_ones if m not in claims]
            for milestone in unclaimed:
                if finished.issuperset(milestones[milestone]):
                    return self.claim(milestone, last_question)
            if not unclaimed:
                return "finished"
            first = unclaimed[0]
            missing = [m for m in milestones[first] if m not in finished]
            named = ", ".join(
                f"{m} ({claims[m].loop})" if m in claims else m if m in milestones else f"{m} (not in MILESTONES.md)"
                for m in missing
            )
            return f"wait {first} waits for {named}"

        return str(self.change("take a milestone", decide))

    def claim(self, milestone: str, last_question: int) -> str:
        """Writes this loop's claim, with the next block of question numbers."""
        counter = CLONE / "questions"
        given = counter.read_text().strip() if counter.exists() else ""
        below = -(-max(int(given) if given.isdigit() else 0, last_question) // QUESTION_BLOCK) * QUESTION_BLOCK
        counter.write_text(f"{below + QUESTION_BLOCK}\n")
        stamp = now()
        block = f"{below + 1}-{below + QUESTION_BLOCK}"
        fields = {"loop": self.name, "id": self.id, "claimed": stamp, "seen": stamp, "questions": block}
        self.write(Claim(milestone, fields))
        return f"taken {milestone} {below}"

    def refresh(self) -> None:
        """Says on the board that this loop is alive, when it has a claim."""

        def decide() -> None:
            for claim in self.claims().values():
                if self.owns(claim):
                    claim.fields["seen"] = now()
                    self.write(claim)

        self.change("still at work", decide)

    def watch(self, milestone: str) -> list[str]:
        """What the loop has to know between two runs: a claim it lost, other loops' claims gone silent."""
        finished = self.project()[1]
        with self.locked():
            self.sync()
            claims = {m: claim for m, claim in self.claims().items() if m not in finished}
        lines = []
        if milestone and milestone not in finished and not self.owns(claims.get(milestone)):
            lines.append(f"lost {milestone} {claims[milestone].loop if milestone in claims else 'nobody'}")
        told = TOLD_FILE.read_text().splitlines() if TOLD_FILE.exists() else []
        silent = {
            f"{claim.milestone} {claim.loop} {claim.seen or 'never'}"
            for claim in claims.values()
            if not self.owns(claim) and age_s(claim.seen) > self.stale_s
        }
        lines += [f"stale {line}" for line in sorted(silent) if line not in told]
        if silent != set(told):
            TOLD_FILE.write_text("".join(f"{line}\n" for line in sorted(silent)))
        return lines

    def release(self, milestone: str, force: bool) -> str:
        """Removes a claim for the owner."""

        def decide() -> str:
            claim = self.claims().get(milestone)
            if claim is None:
                return f"{milestone} is not claimed"
            if age_s(claim.seen) <= self.stale_s and not force:
                return f"refused: {claim.loop} was at work on {milestone} at {claim.seen}; stop it, then use --force"
            (CLONE / "claims" / milestone).unlink()
            return f"released {milestone} ({claim.loop}, last seen {claim.seen or 'never'})"

        return str(self.change(f"release {milestone}", decide))


def alive(pid: int) -> bool:
    """True while the process exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def beat(board: Board, pid: int) -> None:
    """Refreshes the claim until the loop's process is gone; a remote that is down is tried again a beat later."""
    while alive(pid):
        try:
            board.refresh()
        except Unreachable as error:
            print(f"board: not refreshed: {error}", flush=True)
        due = time.monotonic() + board.beat_s
        while alive(pid) and time.monotonic() < due:
            time.sleep(min(5.0, max(0.05, due - time.monotonic())))


def main() -> int:
    parser = argparse.ArgumentParser(description="The board of the loops that share a project.")
    commands = parser.add_subparsers(dest="command", required=True)
    take = commands.add_parser("take")
    take.add_argument("--keep", default="")
    take.add_argument("--last-question", type=int, default=0)
    commands.add_parser("watch").add_argument("--milestone", default="")
    commands.add_parser("beat").add_argument("--pid", type=int, required=True)
    release = commands.add_parser("release")
    release.add_argument("milestone")
    release.add_argument("--force", action="store_true")
    commands.add_parser("list")
    args = parser.parse_args()
    env = load_env()
    if not env.get("BOARD_BRANCH"):
        print("BOARD_BRANCH is not set: this project has no board", file=sys.stderr)
        return 2
    try:
        board = Board(env)
        if args.command == "take":
            print(board.take(args.keep, args.last_question))
        elif args.command == "watch":
            print("\n".join(board.watch(args.milestone)))
        elif args.command == "beat":
            beat(board, args.pid)
        elif args.command == "release":
            answer = board.release(args.milestone, args.force)
            print(answer)
            return 0 if answer.startswith("released") else 2
        else:
            with board.locked():
                board.sync()
                for claim in board.claims().values():
                    mine = " (this loop)" if board.owns(claim) else ""
                    questions = claim.fields.get("questions", "?")
                    print(f"{claim.milestone} {claim.loop}{mine}: seen {claim.seen}, questions {questions}")
    except Unreachable as error:
        print(f"board: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
