"""Report the loop to Sprintly: the roadmap as workstreams, the tasks beneath them, and whether it runs.

Usage:
  sprintly.py check                       ask Sprintly which project the key speaks for
  sprintly.py sync [--status S] [--stage S] [--detail T] [--pr-url U]
                                          send a snapshot: the loop's state, every milestone of MILESTONES.md
                                          in order, and the tasks of the current one from PROGRESS.md
  sprintly.py heartbeat [--status S] [--stage S] [--detail T]
                                          say the loop is still there; the board is not touched
  sprintly.py beat --pid P [--every S]    a heartbeat every S seconds while process P lives (kickoff.sh
                                          starts it in the background)
  sprintly.py stopped                     the last word of a loop that exits: a snapshot with status stopped,
                                          unless it had just said finished
  sprintly.py backfill                    a snapshot in which every archived milestone
                                          (archive/<milestone>/PROGRESS.md) carries its tasks too; run once
                                          after setting the key
  sprintly.py snapshot [--backfill]       print the snapshot a sync would send, and send nothing

One way: the loop's files stay the source of truth and Sprintly mirrors them; nothing is read back.
Sprintly makes its agent board match each snapshot, so the same one twice changes nothing, and a
milestone sent without tasks keeps the cards it has.

What is sent, from the files:
  loop.status      --status when given; else from STATUS in PROGRESS.md: RUNNING running, BLOCKED blocked,
                   MILESTONE_DONE waiting_merge, STOPPED stopped (the iteration cap). kickoff.sh names the
                   others (sleeping, finished).
  loop.questions   the open questions of QUESTIONS.md
  workstreams      "## M<n>: title" headings of MILESTONES.md, in order: before the current one done, the
                   current one in_progress (verification once STATUS is MILESTONE_DONE), after it planned
  tasks            of the current milestone, ref "<milestone>.<task id>": [ ] planned, [~] in_progress,
                   [!] in_progress and reopened, [x] verification until its verified: line is filled, then done.
                   While the loop is running a task run, the task that run picks is in_progress as well,
                   though its mark is still [ ].

Settings, in <project autoloop dir>/autoloop.env: SPRINTLY_URL (the address people open Sprintly at) and
SPRINTLY_TOKEN (the project's agent key, from its "agent workstreams" page). Without both every command
does nothing and exits 0, so the loop never depends on Sprintly. A failed request exits 1 with one line
on stderr; kickoff.sh logs it and goes on. The last status the loop named is kept in log/sprintly.state
for the heartbeats between syncs.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # python3 -I leaves the script's directory off the path
sys.dont_write_bytecode = True  # no __pycache__ in the core's checkout: nothing is written there

import progress  # noqa: E402
import qa  # noqa: E402

AUTOLOOP_DIR = qa.AUTOLOOP_DIR
REPO = qa.REPO
STATE_FILE = qa.LOG_DIR / "sprintly.state"
ARCHIVE = AUTOLOOP_DIR / "archive"
LOOP_STATUSES = ("running", "blocked", "waiting_merge", "sleeping", "stopped", "finished")
FROM_PROGRESS = {"RUNNING": "running", "BLOCKED": "blocked", "MILESTONE_DONE": "waiting_merge", "STOPPED": "stopped"}
MILESTONE_RE = re.compile(r"^## (M[0-9]+):\s*(.*)$")
TIMEOUT_S = 20
HEARTBEAT_S = 60
# Sprintly's limits (it answers 422 past them): cut here so a long title never costs a whole sync.
MAX_TITLE, MAX_REF, MAX_QUESTION, MAX_DETAIL, MAX_SHORT, MAX_FIELD = 200, 40, 4000, 2000, 40, 20000


def cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def ref(text: str) -> str:
    """A ref Sprintly accepts: letters, digits and . _ -, at most 40 characters."""
    return re.sub(r"[^A-Za-z0-9._-]", "-", text)[:MAX_REF]


def read_lines(path: pathlib.Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def milestones() -> list[tuple[str, str]]:
    """(id, title) of every milestone heading in MILESTONES.md outside a code fence, in order."""
    found, fence = [], False
    for line in read_lines(REPO / "MILESTONES.md"):
        if line.startswith("```"):
            fence = not fence
        match = None if fence else MILESTONE_RE.match(line)
        if match and match.group(1) not in [m for m, _ in found]:
            found.append((match.group(1), match.group(2).strip() or match.group(1)))
    return found


def task_state(mark: str, verified: str, archived: bool) -> tuple[str, bool]:
    """A task's state on the board and whether it was reopened."""
    if mark == "x":
        return ("done" if archived or verified.strip() else "verification"), False
    if mark == "!":
        return "in_progress", True
    return ("in_progress" if mark == "~" else "planned"), False


def tasks_of(milestone: str, lines: list[str], archived: bool = False, running: dict | None = None) -> list[dict]:
    """The tasks of a PROGRESS.md as Sprintly takes them; a repeated id keeps its first task.

    running is the record of the task a task run is working on: in progress, whatever its mark says.
    """
    out, seen = [], set()
    for record in progress.task_records(lines):
        task_ref = ref(f"{milestone}.{record['id']}")
        if task_ref in seen:
            continue
        seen.add(task_ref)
        fields = record["fields"]
        state, reopened = task_state(record["mark"], fields.get("verified", ""), archived)
        if record == running and state == "planned":
            state = "in_progress"
        task: dict = {"ref": task_ref, "title": cut(record["title"] or record["id"], MAX_TITLE), "state": state}
        if reopened:
            task["reopened"] = True
        parts = [
            f"**{name.capitalize()}:** {fields[name]}" for name in ("design", "acceptance", "files") if fields.get(name)
        ]
        if parts:
            task["description"] = cut("\n\n".join(parts), MAX_FIELD)
        for name in ("notes", "verified"):
            if fields.get(name):
                task[name] = cut(fields[name], MAX_FIELD)
        if fields.get("model"):
            task["model"] = cut(fields["model"], 60)
        out.append(task)
    return out


def question_text(question: qa.Question) -> str:
    """The question as a reader of the board needs it: the question first, without its id (a field of its
    own) and its "(date, task):" stamp, and without an empty Answer: line."""
    lines = question.text().splitlines()
    lines[0] = re.sub(r"^Q[-_ ]?\w+\s*(\([^)]*\))?\s*:?\s*", "", lines[0]).strip() or lines[0]
    return "\n".join(line for line in lines if not re.match(r"^answer:\s*$", line, re.IGNORECASE))


def open_questions() -> list[dict]:
    if not qa.QUESTIONS.exists():
        return []
    opened = qa.open_questions()[:50]
    return [{"id": cut(f"Q{q.qid}", 20), "text": cut(question_text(q), MAX_QUESTION)} for q in opened]


def branch() -> str:
    done = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def picked(records: list[dict], stage: str) -> dict | None:
    """The record a run of the stage works on: the task the implementer picks, or the one awaiting verification."""
    if stage == "verify":
        found = [r for r in records if r["mark"] == "x" and not r["fields"].get("verified", "").strip()][:1]
    elif stage == "task":
        found = next(
            ([r for r in records if r["mark"] == m][:1] for m in "~! " if any(r["mark"] == m for r in records)), []
        )
    else:
        found = []
    return found[0] if found else None


def current_task(lines: list[str], stage: str) -> str:
    """What a run of the stage works on, as the loop's detail says it."""
    record = picked(progress.task_records(lines), stage)
    return f"{record['id']} {record['title']}".strip() if record else ""


def read_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass  # the state only saves the heartbeats a guess


def loop_state(args: argparse.Namespace, lines: list[str]) -> dict:
    """The loop's state: what the caller named, else what PROGRESS.md says."""
    status = args.status or FROM_PROGRESS.get(progress.field(lines, "STATUS"), "running")
    stage = args.stage if args.stage is not None else progress.stage(lines)
    detail = args.detail if args.detail is not None else (current_task(lines, stage) if status == "running" else "")
    state = {
        "status": status,
        "milestone": cut(progress.field(lines, "MILESTONE"), MAX_SHORT),
        "stage": cut(stage, MAX_SHORT),
    }
    if detail:
        state["detail"] = cut(detail, MAX_DETAIL)
    pr_url = getattr(args, "pr_url", None)
    if pr_url and re.match(r"^https?://", pr_url):
        state["pr_url"] = pr_url[:500]
    return state


def snapshot(args: argparse.Namespace, backfill: bool = False) -> dict:
    lines = read_lines(qa.PROGRESS)
    loop = loop_state(args, lines)
    if branch():
        loop["branch"] = branch()[:200]
    loop["questions"] = open_questions()
    current = loop["milestone"]
    roadmap = milestones()
    ids = [m for m, _ in roadmap]
    if current and current not in ids:
        roadmap.append((current, current))
        ids.append(current)
    at = ids.index(current) if current in ids else -1
    finished = loop["status"] == "finished"
    merging = progress.field(lines, "STATUS") == "MILESTONE_DONE"
    # The implementer has not marked its task yet when the snapshot leaves, so the wrapper's word that a
    # task run is on is what puts that task in progress; any other snapshot shows the marks as they are.
    running = None
    if loop["status"] == "running" and loop["stage"] == "task":
        running = picked(progress.task_records(lines), "task")
    workstreams = []
    for n, (milestone, title) in enumerate(roadmap):
        ws: dict = {"ref": ref(milestone), "title": cut(title, MAX_TITLE)}
        if n < at or finished:
            ws["status"] = "done"
        elif n == at:
            ws["status"] = "verification" if merging else "in_progress"
        else:
            ws["status"] = "planned"
        archive = ARCHIVE / milestone / "PROGRESS.md"
        if n == at:
            ws["tasks"] = tasks_of(milestone, lines, archived=finished, running=running)
        elif backfill and archive.exists():
            ws["tasks"] = tasks_of(milestone, read_lines(archive), archived=True)
        workstreams.append(ws)
    return {"loop": loop, "workstreams": workstreams}


def settings() -> tuple[str, str]:
    """(base URL of the agent API, key); empty strings when Sprintly is not configured."""
    env = qa.load_env()
    url, token = env.get("SPRINTLY_URL", "").strip().rstrip("/"), env.get("SPRINTLY_TOKEN", "").strip()
    if not url or not token:
        return "", ""
    if not re.match(r"^https?://", url):
        raise SystemExit("sprintly: SPRINTLY_URL must start with http:// or https://")
    if not url.endswith("/api/v1"):
        url += "/api/v1"
    return url + "/agent", token


def call(method: str, path: str, body: dict | None = None) -> dict:
    """One request to the agent API; raises RuntimeError with a one-line reason on failure."""
    base, token = settings()
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method)  # noqa: S310
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            text = response.read().decode()
    except urllib.error.HTTPError as error:
        reason = " ".join(error.read().decode(errors="replace").split())[:300]
        raise RuntimeError(f"{method} {path}: HTTP {error.code} {reason}".strip()) from None
    except (urllib.error.URLError, OSError) as error:
        raise RuntimeError(f"{method} {path}: {getattr(error, 'reason', error)}") from None
    try:
        return json.loads(text) if text.strip() else {}
    except ValueError:
        return {}


def send_sync(args: argparse.Namespace, backfill: bool = False) -> int:
    snap = snapshot(args, backfill)
    result = call("PUT", "/sync", snap)
    loop = snap["loop"]
    write_state({k: loop[k] for k in ("status", "stage", "detail") if k in loop})
    counted = ", ".join(f"{result[k]} {k}" for k in ("created", "updated", "moved", "removed") if result.get(k))
    print(f"sprintly: synced {loop['milestone']} as {loop['status']} ({counted or 'nothing changed'})")
    return 0


def send_heartbeat(args: argparse.Namespace, remember: bool = True) -> int:
    lines = read_lines(qa.PROGRESS)
    kept = read_state()
    if args.status is None and kept.get("status") in LOOP_STATUSES:
        args.status = kept["status"]
        args.stage = kept.get("stage", "") if args.stage is None else args.stage
        args.detail = kept.get("detail", "") if args.detail is None else args.detail
    loop = loop_state(args, lines)
    body = {k: loop[k] for k in ("status", "milestone", "stage", "detail") if loop.get(k)}
    call("POST", "/heartbeat", body)
    if remember:
        write_state({k: loop[k] for k in ("status", "stage", "detail") if k in loop})
    return 0


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def beat(args: argparse.Namespace) -> int:
    """Heartbeats while the loop's process lives. A failed one is one line; the next is tried all the same."""
    failed = False
    while alive(args.pid):
        try:
            send_heartbeat(argparse.Namespace(status=None, stage=None, detail=None), remember=False)
            failed = False
        except RuntimeError as error:
            if not failed:
                print(
                    f"sprintly: heartbeat failed ({error}); trying again every {args.every}s",
                    file=sys.stderr,
                    flush=True,
                )
            failed = True
        waited = 0.0
        while waited < args.every and alive(args.pid):
            time.sleep(min(1.0, args.every - waited))
            waited += 1.0
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("sync", "heartbeat", "stopped", "backfill", "snapshot"):
        p = sub.add_parser(name)
        p.add_argument("--status", choices=LOOP_STATUSES)
        p.add_argument("--stage")
        p.add_argument("--detail")
        p.add_argument("--pr-url")
        if name == "snapshot":
            p.add_argument("--backfill", action="store_true")
    sub.add_parser("check")
    p = sub.add_parser("beat")
    p.add_argument("--pid", type=int, required=True)
    p.add_argument("--every", type=float, default=float(qa.load_env().get("SPRINTLY_HEARTBEAT_S") or HEARTBEAT_S))
    args = parser.parse_args(argv)

    if args.command == "snapshot":
        print(json.dumps(snapshot(args, args.backfill), indent=2, ensure_ascii=False))
        return 0
    if settings() == ("", ""):
        if args.command in ("check", "backfill"):
            print("sprintly: not configured (set SPRINTLY_URL and SPRINTLY_TOKEN in autoloop.env)")
        return 0
    try:
        if args.command == "check":
            who = call("GET", "/whoami")
            project = f"{who.get('project_key')} ({who.get('project_name')})"
            print(f"sprintly: the key speaks for {project} as {who.get('agent')}")
            return 0
        if args.command == "beat":
            return beat(args)
        if args.command == "heartbeat":
            return send_heartbeat(args)
        if args.command == "stopped":
            # A loop that finished its roadmap exits too; "finished" is the better last word.
            args.status = "finished" if read_state().get("status") == "finished" else "stopped"
            args.stage = args.stage if args.stage is not None else ""
            return send_sync(args)
        return send_sync(args, backfill=args.command == "backfill")
    except RuntimeError as error:
        print(f"sprintly: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
