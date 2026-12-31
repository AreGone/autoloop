"""Tests of several loops on one project: the board (board.py), the merge rules and two whole wrappers.

Every test has a bare remote on this machine and one clone per loop, with the core under tools/autoloop/core.
claude and gh are fakes; the fake gh merges a pull request for real, and refuses one that conflicts, as GitHub does.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import unittest

from test_kickoff import CORE, CORE_FILES, DECISIONS, IDENTITY, QUESTIONS_HEADER, git

BOARD = "autoloop-communicate"
MILESTONES = """# Milestones

## M0: done before

## M1: first

## M2: second

depends: M0

## M3: third

depends: M1, M2
"""
PROGRESS = "STATUS: MILESTONE_DONE\nMILESTONE: M0\nUPDATED: 2026-11-01T00:00:00Z\n\n## Tasks (M0)\n\n## Log\n\n"
# Every run finishes its milestone: a file of its own, a question with the next free number, its decision.
FAKE_CLAUDE = r"""#!/usr/bin/env python3
import pathlib, re, subprocess, time
progress = pathlib.Path("PROGRESS.md")
milestone = re.search(r"MILESTONE: (M\d+)", progress.read_text())[1]
time.sleep(1)
questions = pathlib.Path("QUESTIONS.md")
text = questions.read_text()
number = max(map(int, re.findall(r"^Last id used: Q(\d+)", text, re.M)), default=0) + 1
questions.write_text(text + f"\n## Q{number} (2026-11-01): what does {milestone} ask?\nAnswer: yes\n")
decisions = pathlib.Path("DECISIONS.md")
row = f"| Q{number} (2026-11-01): what does {milestone} ask? | yes |\n\n## 3. Process"
decisions.write_text(decisions.read_text().replace("\n## 3. Process", row))
pathlib.Path(f"{milestone}.txt").write_text("built\n")
done = f"- [x] T{milestone[1:]}.1 Build it\n  - verified: ok\n\n## Log"
progress.write_text(progress.read_text().replace("STATUS: RUNNING", "STATUS: MILESTONE_DONE").replace("## Log", done))
subprocess.run(["git", "add", "PROGRESS.md", "QUESTIONS.md", "DECISIONS.md", f"{milestone}.txt"], check=True)
subprocess.run(["git", "commit", "-q", "-m", f"Build {milestone}"], check=True)
print('{"is_error": false, "result": "ok"}')
"""
FAKE_GH = """#!/usr/bin/env bash
branch="$(git rev-parse --abbrev-ref HEAD)"
case "$*" in
  *"pr list"*) ;;
  *"pr view"*"state"*)
    git fetch -q origin main
    if git merge-base --is-ancestor HEAD FETCH_HEAD; then echo MERGED; else echo OPEN; fi ;;
  *"pr view"*"headRefOid"*) git ls-remote origin "refs/heads/$branch" | cut -f1 ;;
  *"pr view"*"url"*) echo "https://example.invalid/pr/$branch" ;;
  *"pr checks"*) echo "pass gate https://example.invalid/actions/runs/43/job/8" ;;
  *"pr merge"*)
    work="$(mktemp -d)"
    git clone -q -b main "$(git remote get-url origin)" "$work" && cd "$work" || exit 1
    git merge -q --no-ff -m "Merge $branch" "origin/$branch" \\
      || { echo "conflict in $branch" >> "$FAKE_REFUSED"; exit 1; }
    git push -q origin main ;;
  *) exit 1 ;;
esac
"""


def load(name: str):
    """A module of the core, by its file."""
    spec = importlib.util.spec_from_file_location(name, CORE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BoardTest(unittest.TestCase):
    """A bare remote with main, and clones of it that each hold one loop."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="autoloop-board-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.remote = self.tmp / "remote.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = self.tmp / "seed"
        core = seed / "tools" / "autoloop" / "core"
        core.mkdir(parents=True)
        for name in CORE_FILES:
            shutil.copy(CORE / name, core / name)
        for name in ("lib", "prompts"):
            shutil.copytree(CORE / name, core / name)
        prompts = seed / "tools" / "autoloop" / "prompts"
        prompts.mkdir()
        for name in ("plan", "task", "verify"):
            (prompts / f"{name}.md").write_text(f"{name} prompt\n")
        archive = seed / "tools" / "autoloop" / "archive" / "M0"
        archive.mkdir(parents=True)
        (archive / "PROGRESS.md").write_text(PROGRESS)
        for name, text in (
            ("PROGRESS.md", PROGRESS),
            ("QUESTIONS.md", QUESTIONS_HEADER + "(no open questions)\n\nLast id used: Q42. The next is above it.\n"),
            ("DECISIONS.md", DECISIONS),
            ("MILESTONES.md", MILESTONES),
            ("HISTORY.md", "# History\n\n- M0 done.\n"),
            (".gitignore", "tools/autoloop/log/\n__pycache__/\n"),
        ):
            (seed / name).write_text(text)
        git(seed, "init", "-q", "-b", "main")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "initial")
        git(seed, "remote", "add", "origin", str(self.remote))
        git(seed, "push", "-q", "origin", "main")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, text in (("gh", FAKE_GH), ("claude", FAKE_CLAUDE)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.refused = self.tmp / "refused"

    def clone(self, name: str) -> Path:
        git(self.tmp, "clone", "-q", str(self.remote), name)
        return self.tmp / name

    def env(self, repo: Path, **extra: str) -> dict[str, str]:
        """The settings of a loop, as its autoloop.env would give them."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("TELEGRAM_")}
        env.update(IDENTITY, PATH=f"{self.bin}:{env['PATH']}", FAKE_REFUSED=str(self.refused))
        env.update(BOARD_BRANCH=BOARD, LOOP_NAME=repo.name, MERGE_POLL_S="1", CHECK_POLL_S="1", MILESTONE_MERGE="merge")
        return {**env, **extra}

    def board(self, repo: Path, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["python3", "-I", str(repo / "tools/autoloop/core/board.py"), *args],
            env=self.env(repo, **extra),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def take(self, repo: Path, *args: str, **extra: str) -> str:
        result = self.board(repo, "take", *args, **extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def start(self, repo: Path, *args: str, **extra: str) -> subprocess.Popen:
        """Starts a whole wrapper in the clone."""
        process = subprocess.Popen(
            [str(repo / "tools/autoloop/core/kickoff.sh"), *args],
            cwd=repo,
            env=self.env(repo, **extra),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.addCleanup(process.kill)
        return process

    def run_loop(self, repo: Path, *args: str, **extra: str) -> tuple[int, str]:
        process = self.start(repo, *args, **extra)
        output = process.communicate(timeout=100)[0]
        return process.returncode, output

    def on_main(self, name: str) -> str:
        return git(self.remote, "show", f"main:{name}")

    def on_board(self, name: str) -> str:
        return git(self.remote, "show", f"{BOARD}:{name}")

    def claimed(self) -> list[str]:
        return git(self.remote, "ls-tree", "-r", "--name-only", BOARD, "claims/").split()

    def land(self, message: str, **files: str) -> None:
        """Commits files on the remote's main; a double underscore in a name is a slash, a single one a dot."""
        work = Path(tempfile.mkdtemp(dir=self.tmp))
        git(self.tmp, "clone", "-q", str(self.remote), str(work))
        for name, text in files.items():
            path = work / name.replace("__", "/").replace("_", ".")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            git(work, "add", str(path))
        git(work, "commit", "-q", "-m", message)
        git(work, "push", "-q", "origin", "main")

    def finish(self, milestone: str) -> None:
        """The milestone is merged: its archive is on main."""
        self.land(f"Merge {milestone}", **{f"tools__autoloop__archive__{milestone}__PROGRESS_md": "done\n"})

    def age_claim(self, repo: Path, milestone: str) -> None:
        """Makes the claim look as if its loop had been silent for a day or more."""
        clone = repo / "tools/autoloop/log/board"
        path = clone / "claims" / milestone
        path.write_text(re.sub(r"(?m)^seen: .*$", "seen: 2026-01-01T00:00:00Z", path.read_text()))
        git(clone, "commit", "-q", "-am", "old")
        git(clone, "push", "-q", "origin", f"HEAD:{BOARD}")

    # The claims

    def test_loops_that_claim_at_the_same_moment_get_different_milestones(self):
        self.land("more", MILESTONES_md="".join(f"## M{n}: x\n\ndepends: none\n\n" for n in range(1, 7)))
        repos = [self.clone(f"loop{n}") for n in range(5)]
        started = [
            subprocess.Popen(
                ["python3", "-I", str(repo / "tools/autoloop/core/board.py"), "take", "--last-question", "42"],
                env=self.env(repo),
                stdout=subprocess.PIPE,
                text=True,
            )
            for repo in repos
        ]
        lines = [process.communicate(timeout=60)[0].split() for process in started]
        self.assertEqual({line[0] for line in lines}, {"taken"}, lines)
        self.assertEqual(sorted(line[1] for line in lines), ["M1", "M2", "M3", "M4", "M5"])
        self.assertEqual(sorted(int(line[2]) for line in lines), [100, 200, 300, 400, 500])
        self.assertEqual(len(self.claimed()), 5)

    def test_claim_is_found_again_and_dropped_once_merged(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertEqual(self.take(one, "--last-question", "42"), "taken M1 100")
        self.assertEqual(self.take(one, "--last-question", "150"), "mine M1 100")
        self.assertEqual(self.take(two), "taken M2 200")
        self.finish("M1")
        self.assertEqual(self.take(one), "wait M3 waits for M2 (two)")
        self.assertEqual(self.claimed(), ["claims/M2"])
        self.finish("M2")
        # The other loop's merged claim goes as well, and its number block is not given again.
        self.assertEqual(self.take(one), "taken M3 300")
        self.assertEqual(self.claimed(), ["claims/M3"])
        self.assertEqual(self.take(two), "finished")
        self.assertIn("loop: one\n", self.on_board("claims/M3"))

    def test_board_shares_no_history_with_main_and_leaves_the_checkout_alone(self):
        one = self.clone("one")
        self.take(one)
        base = subprocess.run(["git", "merge-base", "main", BOARD], cwd=self.remote, capture_output=True, check=False)
        self.assertEqual(base.returncode, 1)
        self.assertEqual(
            git(self.remote, "ls-tree", "--name-only", BOARD).split(), ["README.md", "claims", "questions"]
        )
        self.assertEqual(git(one, "status", "--porcelain"), "")
        self.assertEqual(git(one, "branch", "--format=%(refname:short)").split(), ["main"])

    def test_two_loops_with_one_name_do_not_share_a_claim(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertEqual(self.take(one, LOOP_NAME="same"), "taken M1 0")
        self.assertEqual(self.take(two, LOOP_NAME="same"), "taken M2 100")

    def test_kept_milestone_is_claimed_or_refused(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertEqual(self.take(one, "--keep", "M3"), "taken M3 0")  # begun before there was a board
        self.assertEqual(self.take(two, "--keep", "M3"), "other M3 one")
        self.assertEqual(self.take(two, "--keep", "M0"), "taken M1 100")

    def test_remote_that_does_not_answer_changes_nothing(self):
        one = self.clone("one")
        self.take(one)
        git(one, "remote", "set-url", "origin", str(self.tmp / "gone.git"))
        for args in (("take",), ("watch", "--milestone", "M1"), ("release", "M1", "--force")):
            with self.subTest(args=args):
                result = self.board(one, *args)
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertIn("board: ", result.stderr)
        self.assertEqual(self.claimed(), ["claims/M1"])

    def test_silent_loop_is_told_once_and_its_milestone_is_not_taken(self):
        one, two = self.clone("one"), self.clone("two")
        self.take(one)
        self.assertEqual(self.board(two, "watch").stdout.strip(), "")
        self.age_claim(one, "M1")
        self.assertEqual(self.board(two, "watch").stdout.strip(), "stale M1 one 2026-01-01T00:00:00Z")
        self.assertEqual(self.board(two, "watch").stdout.strip(), "")
        self.assertEqual(self.take(two), "taken M2 100")
        self.assertEqual(self.board(one, "watch", "--milestone", "M1").stdout.strip(), "")

    def test_owner_releases_a_silent_claim_and_needs_force_for_a_live_one(self):
        one, two = self.clone("one"), self.clone("two")
        self.take(one)
        refused = self.board(two, "release", "M1")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("refused: one was at work on M1", refused.stdout)
        self.age_claim(one, "M1")
        released = self.board(two, "release", "M1")
        self.assertEqual((released.returncode, self.claimed()), (0, []), released.stdout + released.stderr)
        self.assertEqual(self.board(one, "watch", "--milestone", "M1").stdout.strip(), "lost M1 nobody")
        self.assertEqual(self.board(two, "release", "M1").returncode, 2)

    def test_beat_refreshes_the_claim_and_ends_with_the_loop(self):
        one = self.clone("one")
        self.take(one)
        self.age_claim(one, "M1")
        parent = subprocess.Popen(["sleep", "60"])
        self.addCleanup(parent.kill)
        beat = subprocess.Popen(
            ["python3", "-I", str(one / "tools/autoloop/core/board.py"), "beat", "--pid", str(parent.pid)],
            env=self.env(one),
        )
        self.addCleanup(beat.kill)
        for _ in range(100):
            if "seen: 2026-01-01" not in self.on_board("claims/M1"):
                break
            time.sleep(0.1)
        self.assertNotIn("seen: 2026-01-01", self.on_board("claims/M1"))
        parent.kill()
        parent.wait()
        self.assertEqual(beat.wait(timeout=15), 0)

    def test_dependencies_are_read_from_their_own_line_only(self):
        text = (
            "## M1: a\n\nDepends on: M9 in prose\n\n## M2: b\ndepends: none\n\n"
            "## M3: c\n```\ndepends: none\n## M8: x\n```\n## M4: d\ndepends: M2,M3\n\n## Notes\ndepends: none\n\n"
            "## M5: e\ndepends: M2 and later\n\n## M6: f\ndepends:\n"
        )
        self.assertEqual(
            load("board").dependencies(text),
            {
                "M1": [],
                "M2": [],
                "M3": ["M1", "M2"],
                "M4": ["M2", "M3"],
                "M5": ["M1", "M2", "M3", "M4"],
                "M6": ["M1", "M2", "M3", "M4", "M5"],
            },
        )

    def test_unknown_dependency_is_named(self):
        self.land("typo", MILESTONES_md="## M1: a\n\ndepends: M77\n")
        self.assertEqual(self.take(self.clone("one")), "wait M1 waits for M77 (not in MILESTONES.md)")

    # Merging what another loop finished

    def test_only_added_lines_are_merged(self):
        cases = (
            ("a\nz\n", "a\nx\nz\n", "a\ny\nz\n", "a\ny\nx\nz\n"),
            ("a\n", "a\nx\n", "a\n", "a\nx\n"),
            ("a\nb\nz\n", "a\nx\nz\n", "a\ny\nz\n", None),
        )
        for base, ours, theirs, expected in cases:
            with self.subTest(ours=ours, theirs=theirs):
                for name, text in (("base", base), ("ours", ours), ("theirs", theirs)):
                    (self.tmp / name).write_text(text)
                result = subprocess.run(
                    ["python3", "-I", str(CORE / "merge_added.py"), "ours", "base", "theirs"],
                    cwd=self.tmp,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual((result.returncode, result.stdout), (0, expected) if expected else (1, ""))

    def test_code_conflict_is_left_to_the_owner_with_the_branch_unchanged(self):
        one = self.clone("one")
        self.assertEqual(self.run_loop(one, "--once")[0], 0)  # claims M1 and builds it
        head = git(one, "rev-parse", "HEAD")
        self.land("other", M1_txt="another version\n", PROGRESS_md=PROGRESS.replace("M0", "M2"))
        process = self.start(one, MILESTONE_MERGE="wait")
        time.sleep(6)
        process.terminate()
        output = process.communicate(timeout=30)[0]
        self.assertIn("main does not merge cleanly into autoloop/M1", output)
        self.assertNotIn("<<<<<<<", (one / "M1.txt").read_text())
        self.assertEqual(git(one, "status", "--porcelain"), "")
        self.assertIn(head.strip(), git(one, "log", "--format=%H").split())

    # Whole loops

    def test_two_loops_build_every_milestone_once_and_merge_them_all(self):
        repos = [self.clone("one"), self.clone("two")]
        outputs = [process.communicate(timeout=100)[0] for process in [self.start(repo) for repo in repos]]
        everything = "\n=====\n".join(outputs)
        listed = git(self.remote, "ls-tree", "--name-only", "main:tools/autoloop/archive").split()
        self.assertEqual(listed, ["M0", "M1", "M2", "M3"], everything)
        subjects = git(self.remote, "log", "--format=%s", "main").splitlines()
        for milestone in ("M1", "M2", "M3"):
            self.assertEqual(subjects.count(f"Build {milestone}"), 1, everything)
            self.assertEqual(self.on_main("HISTORY.md").count(f"milestone {milestone} done"), 1)
        numbers = re.findall(r"^\| Q(\d+) \(2026-11-01\): what does (M\d) ask", self.on_main("DECISIONS.md"), re.M)
        self.assertEqual({milestone for _, milestone in numbers}, {"M1", "M2", "M3"}, numbers)
        self.assertEqual(sorted(int(number) for number, _ in numbers), [101, 201, 301])
        self.assertNotIn(
            "<<<<", self.on_main("DECISIONS.md") + self.on_main("PROGRESS.md") + self.on_main("QUESTIONS.md")
        )
        self.assertNotIn("by hand", everything)
        # A merge refused because the other loop's milestone landed a moment earlier is settled without the owner.
        self.assertNotIn("The merge is yours", everything)
        self.assertEqual(self.claimed(), [])
        tags = git(self.remote, "tag").split()
        self.assertEqual(tags, ["milestone/M0", "milestone/M1", "milestone/M2", "milestone/M3"])

    def test_next_milestone_carries_this_loops_open_answers_and_not_another_loops(self):
        def question(number: int) -> str:
            answer = "Answer: Proceed as proposed: 8080. (provisional, 2026-11-01)"
            return f"\n## Q{number} (2026-11-01, task T1.1): a port?\nProposed: 8080.\n{answer}\n"

        header = QUESTIONS_HEADER + "(no open questions)\n"
        one, fresh = self.clone("one"), self.clone("fresh")
        git(one, "checkout", "-q", "-b", "autoloop/M1")
        (one / "PROGRESS.md").write_text(PROGRESS.replace("M0", "M1"))
        (one / "QUESTIONS.md").write_text(header + question(101))
        git(one, "commit", "-q", "-am", "M1 done")
        self.land("another loop's M2", QUESTIONS_md=header + question(201))
        for repo, carried in ((one, ["101"]), (fresh, [])):
            core = repo / "tools/autoloop/core"
            script = f"""set -uo pipefail
HERE={core}; AUTOLOOP_REL=tools/autoloop; ARCHIVE_ROOT={repo}/tools/autoloop/archive; REPO_ROOT={repo}
PROGRESS={repo}/PROGRESS.md; QUESTIONS={repo}/QUESTIONS.md; RUN_LOG=/dev/null; GIT_REMOTE=origin; BASE_BRANCH=main
BOARD_LAST_QUESTION=300; log() {{ echo "$*"; }}
progress_field() {{ python3 -I "$HERE/progress.py" "$PROGRESS" field "$1"; }}
source "$HERE/lib/milestone.sh"; start_next_milestone M3"""
            result = subprocess.run(
                ["bash", "-c", script], cwd=repo, env=self.env(repo), capture_output=True, text=True, check=False
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            text = (repo / "QUESTIONS.md").read_text().split("```")[-1]
            self.assertEqual(re.findall(r"(?m)^## Q(\d+)", text), carried)
            self.assertIn("Last id used: Q300.", text)

    def test_loop_goes_on_with_its_own_milestone_after_a_restart(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertEqual(self.run_loop(one, "--once")[0], 0)
        self.assertEqual(self.take(two), "taken M2 200")
        self.land("a third loop has the last one", MILESTONES_md=MILESTONES.split("## M3")[0])
        code, output = self.run_loop(one)
        self.assertEqual(code, 0, output)
        self.assertIn("board: mine M1", output)
        self.assertNotIn("started M1", output)
        self.assertIn("M1 merged and it was the last milestone", output)
        self.assertEqual(self.claimed(), ["claims/M2"])

    def test_loop_whose_milestone_was_given_to_another_stops(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertEqual(self.run_loop(one, "--once")[0], 0)
        self.assertEqual(self.board(two, "release", "M1", "--force").returncode, 0)
        self.assertEqual(self.take(two), "taken M1 200")
        code, output = self.run_loop(one)
        self.assertEqual(code, 3, output)
        self.assertIn("another loop has claimed M1", output)

    def test_released_milestone_is_taken_up_from_its_pushed_branch(self):
        one, two = self.clone("one"), self.clone("two")
        self.assertEqual(self.run_loop(one, "--once")[0], 0)
        git(one, "push", "-q", "origin", "autoloop/M1")
        self.assertEqual(self.board(two, "release", "M1", "--force").returncode, 0)
        code, output = self.run_loop(two)
        self.assertEqual(code, 0, output)
        self.assertIn("took up M1 on autoloop/M1 where it stands", output)
        self.assertEqual(git(self.remote, "log", "--format=%s", "main").splitlines().count("Build M1"), 1)

    def test_board_settings_that_cannot_work_are_a_setup_error(self):
        one = self.clone("one")
        for extra in (
            {"BOARD_BRANCH": "main"},
            {"BOARD_BRANCH": "autoloop/board"},
            {"BOARD_BRANCH": "two words"},
            {"AUTOLOOP_BRANCH": "work"},
            {"BOARD_STALE_H": "0"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(self.run_loop(one, "--print-stage", **extra)[0], 3)

    def test_without_a_board_nothing_is_pushed_beside_the_milestone(self):
        one = self.clone("one")
        code, output = self.run_loop(one, "--once", BOARD_BRANCH="")
        self.assertNotIn("board", output)
        self.assertNotIn(BOARD, git(self.remote, "branch"))
        self.assertFalse((one / "tools/autoloop/log/board.id").exists())


if __name__ == "__main__":
    unittest.main()
