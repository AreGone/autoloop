"""PROGRESS.md, read in one place for the wrapper and the status report.

Usage:
  progress.py <file> field <NAME>   the header field (STATUS, MILESTONE, UPDATED): the first "NAME: value" line,
                                    without whitespace
  progress.py <file> counts         "open inprogress reopened done verifying": the tasks by state ([ ], [~],
                                    [!], [x]) and the done ones whose verified: line is still empty
  progress.py <file> stage          the next stage: blocked, milestone_done, stopped or bad_status from STATUS;
                                    bad_progress for a task field outside a task; else plan (no tasks, or all
                                    done and verified), verify (a done task not yet verified) or task; held when
                                    the only work left is tasks named with --held
  progress.py <file> orphan         the first task field outside a task or repeated within one (a lost task
                                    heading): "<line>: <first 60 characters>"; nothing when there is none
  progress.py <file> task-model     the model: line of the task the implementer will pick (the first [~],
                                    else the first [!], else the first [ ]); nothing when it has none
  progress.py <file> task-id        the id of that task; nothing when no task is open
  progress.py <file> verify-id      the id of the task the verifier will pick (the first [x] whose verified: line
                                    is empty); nothing when there is none
  progress.py <file> verified-count the number of done tasks whose verified: line is filled
  progress.py <file> reopen <id> <note>
                                    the wrapper reopens a done task that is not verified: its mark becomes [!], its
                                    notes line becomes the note (in one line), UPDATED is set and a Log line added;
                                    exit 1 when the task is not a done, unverified one
  progress.py <file> tasks-json     every task as one JSON list, in file order: id, title, mark (" ", "~", "!",
                                    "x") and fields (each task field's text, continuation lines joined)

stage, task-model, task-id and verify-id take --held "<ids>" (after the command): the tasks that wait for the
owner's answer to an open question (qa.py holds) are passed over, as the runs are told to pass them over, and
--assume-running (stage only) reads the tasks as if STATUS were RUNNING.

The task format is MILESTONES.md "Task format in PROGRESS.md": a task is a "- [<state>] T<id> ..." line
followed by "  - <field>:" lines (files, reads, design, acceptance, model, notes, verified). A line indented
deeper is a continuation, never a field; the Log section is not searched for orphans.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re
import sys

TASK_RE = re.compile(r"^- \[(.)\] T")
HEADING_RE = re.compile(r"^- \[(.)\] (T\S*)\s*(.*)$")
FIELD_RE = re.compile(r"^  - (files|reads|design|acceptance|model|notes|verified):")
STATES = {" ": "open", "~": "inprogress", "!": "reopened", "x": "done"}


def field(lines: list[str], name: str) -> str:
    for line in lines:
        if line.startswith(name + ":"):
            return "".join(line[len(name) + 1 :].split())
    return ""


def tasks(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Each task's state and its body: the lines up to the next "- [" line."""
    found: list[tuple[str, list[str]]] = []
    for line in lines:
        match = TASK_RE.match(line)
        if match:
            found.append((match.group(1), []))
        elif line.startswith("- ["):
            found.append(("", []))  # a checkbox line that is not a task ends the task before it
        elif found:
            found[-1][1].append(line)
    return [task for task in found if task[0]]


def unverified(body: list[str]) -> bool:
    """True when a task's verified: line is still empty."""
    return any(re.match(r"^  - verified: *$", line) for line in body)


def task_ids(lines: list[str]) -> list[tuple[str, str, list[str]]]:
    """Each task's state, id and body, in file order."""
    found: list[tuple[str, str, list[str]]] = []
    for line in lines:
        match = HEADING_RE.match(line)
        if match and TASK_RE.match(line):
            found.append((match.group(1), match.group(2).rstrip(":.,"), []))
        elif line.startswith("- ["):
            found.append(("", "", []))
        elif found:
            found[-1][2].append(line)
    return [task for task in found if task[0]]


def counts(lines: list[str], held: frozenset[str] = frozenset()) -> dict[str, int]:
    """The tasks by state; the held ones are counted under "held" while they are not done and verified."""
    out = {name: 0 for name in STATES.values()}
    out["verifying"] = 0
    out["held"] = 0
    for state, task_id, body in task_ids(lines):
        if task_id in held:
            if state in STATES and (state != "x" or unverified(body)):
                out["held"] += 1
            continue
        if state in STATES:
            out[STATES[state]] += 1
        if state == "x" and unverified(body):
            out["verifying"] += 1
    return out


def orphan(lines: list[str]) -> str:
    in_task, seen = False, set()
    for number, line in enumerate(lines, 1):
        if line.startswith("## Log"):
            break
        if TASK_RE.match(line):
            in_task, seen = True, set()
            continue
        match = FIELD_RE.match(line)
        if match:
            if not in_task or match.group(1) in seen:
                return f"{number}: {line[:60]}"
            seen.add(match.group(1))
    return ""


def stage(lines: list[str], held: frozenset[str] = frozenset(), assume_running: bool = False) -> str:
    status = "RUNNING" if assume_running else field(lines, "STATUS")
    if status == "BLOCKED":
        return "blocked"
    if status == "MILESTONE_DONE":
        return "milestone_done"
    if status == "STOPPED":
        return "stopped"
    if status != "RUNNING":
        return "bad_status"
    if orphan(lines):
        return "bad_progress"
    c = counts(lines, held)
    if c["open"] + c["inprogress"] + c["done"] + c["reopened"] + c["held"] == 0:
        return "plan"
    if c["verifying"]:
        return "verify"
    if c["open"] + c["inprogress"] + c["reopened"]:
        return "task"
    if c["held"]:
        return "held"  # every task left waits for an answer of the owner
    return "plan"  # everything done and verified: the planning run runs the milestone acceptance


def next_task(lines: list[str], held: frozenset[str] = frozenset()) -> tuple[str, str, list[str]] | None:
    """The task the implementer will pick: the first [~], else the first [!], else the first [ ]; never a held one."""
    for mark in ("~", "!", " "):
        for task in task_ids(lines):
            if task[0] == mark and task[1] not in held:
                return task
    return None


def task_model(lines: list[str], held: frozenset[str] = frozenset()) -> str:
    task = next_task(lines, held)
    for line in task[2] if task else []:
        match = re.match(r"\s+- model:\s*(\S+)\s*$", line)
        if match:
            return match.group(1)
    return ""


def verify_id(lines: list[str], held: frozenset[str] = frozenset()) -> str:
    """The id of the task the verifier will pick: the first done one, not held, whose verified: line is empty."""
    for state, task_id, body in task_ids(lines):
        if state == "x" and task_id not in held and unverified(body):
            return task_id
    return ""


def verified_count(lines: list[str]) -> int:
    return sum(1 for state, _, body in task_ids(lines) if state == "x" and not unverified(body))


def reopen(path: pathlib.Path, task_id: str, note: str) -> bool:
    """Reopen a done, unverified task for the wrapper: [!], the note as its notes line, UPDATED and a Log line."""
    lines = path.read_text(encoding="utf-8").splitlines()
    note = " ".join(note.split())
    start = None
    for number, line in enumerate(lines):
        if line.startswith("## Log"):
            break
        match = HEADING_RE.match(line)
        if match and match.group(1) == "x" and match.group(2).rstrip(":.,") == task_id:
            start = number
            break
    if start is None:
        return False
    end = next((n for n in range(start + 1, len(lines)) if lines[n].startswith(("- [", "## "))), len(lines))
    body = lines[start + 1 : end]
    if not unverified(body):
        return False
    kept: list[str] = []
    in_notes = False
    for line in body:
        if FIELD_RE.match(line):
            in_notes = line.startswith("  - notes:")
            if in_notes:
                kept.append(f"  - notes: {note}")
                continue
        elif in_notes and line.startswith("   ") and line.strip():
            continue  # a continuation line of the notes that were replaced
        else:
            in_notes = False
        kept.append(line)
    if not any(line.startswith("  - notes:") for line in kept):
        kept.insert(len(kept) - (1 if kept and kept[-1].startswith("  - verified:") else 0), f"  - notes: {note}")
    lines[start] = lines[start].replace("- [x]", "- [!]", 1)
    lines[start + 1 : end] = kept
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for number, line in enumerate(lines[:3]):
        if line.startswith("UPDATED:"):
            lines[number] = f"UPDATED: {now}"
    lines.append(f"- {now} wrapper: reopened {task_id}: {note[:300]}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return True


def task_records(lines: list[str]) -> list[dict]:
    """Every task with its id, title, mark and fields, for a reader outside the loop (sprintly.py).

    A field's text is its own line and the continuation lines under it (indented deeper), joined by
    newlines. A task with a mark the loop does not know is left out, as counts() leaves it out.
    """
    records: list[dict] = []
    current: dict | None = None
    name = ""
    for line in lines:
        if line.startswith("## Log"):
            break
        heading = HEADING_RE.match(line)
        if heading:
            current = None
            if heading.group(1) in STATES:
                current = {
                    "id": heading.group(2).rstrip(":.,"),
                    "title": heading.group(3).strip(),
                    "mark": heading.group(1),
                    "fields": {},
                }
                records.append(current)
            name = ""
            continue
        if line.startswith("- [") or current is None:
            current, name = None, ""
            continue
        match = FIELD_RE.match(line)
        if match:
            name = match.group(1)
            current["fields"].setdefault(name, line[match.end() :].strip())
        elif name and line.startswith("   ") and line.strip():
            current["fields"][name] = (current["fields"][name] + "\n" + line.strip()).strip()
        elif not line.strip():
            name = ""
    return records


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    lines = pathlib.Path(argv[1]).read_text(encoding="utf-8").splitlines()
    command = argv[2]
    held: frozenset[str] = frozenset()
    if "--held" in argv:
        at = argv.index("--held")
        held = frozenset(argv[at + 1].split()) if len(argv) > at + 1 else frozenset()
    if command == "field" and len(argv) > 3:
        print(field(lines, argv[3]))
    elif command == "counts":
        c = counts(lines)
        print(c["open"], c["inprogress"], c["reopened"], c["done"], c["verifying"])
    elif command == "stage":
        print(stage(lines, held, "--assume-running" in argv))
    elif command == "orphan":
        found = orphan(lines)
        if found:
            print(found)
    elif command == "task-model":
        print(task_model(lines, held))
    elif command == "task-id":
        task = next_task(lines, held)
        print(task[1] if task else "")
    elif command == "verify-id":
        print(verify_id(lines, held))
    elif command == "verified-count":
        print(verified_count(lines))
    elif command == "reopen" and len(argv) > 4:
        return 0 if reopen(pathlib.Path(argv[1]), argv[3], argv[4]) else 1
    elif command == "tasks-json":
        print(json.dumps(task_records(lines)))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
