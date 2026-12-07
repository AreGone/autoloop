"""Add a task the wrapper writes itself to PROGRESS.md, in the task format the runs use.

Usage:
  add_task.py <PROGRESS.md> <milestone> --title T --files F --reads R --design D --acceptance A
              [--model M] [--log L] [--first] [--reopen]

The task gets the next free id of the milestone (T<major>.<n>) and empty notes and verified lines. It is
placed after the last task; with --first before the first task that is still open ("- [ ]"), so that it
runs before the work that may depend on it. --reopen sets STATUS RUNNING when the milestone was
MILESTONE_DONE (a blocked loop stays blocked: its question is still open). UPDATED is set, and --log
appends a Log line "- <date> wrapper: <L>". Prints the task id. Committing is the caller's.

Callers: lib/dependabot.sh (a red pull request of Dependabot becomes a task) and qa.py (an owner's answer
that overrules a provisional one). The "Make CI green" task has its own writer, ci_task.py, which reads
the failed log for its acceptance.
"""

from __future__ import annotations

import argparse
import datetime
import pathlib
import re
import sys

PLACEHOLDER = "(none yet: the planning run writes them)"


def one_line(text: str) -> str:
    """The text with every run of whitespace as one space, so a field never breaks the task format."""
    return " ".join(text.split())


def add_task(
    path: pathlib.Path,
    milestone: str,
    title: str,
    files: str,
    reads: str,
    design: str,
    acceptance: str,
    model: str = "",
    log: str = "",
    first: bool = False,
    reopen: bool = False,
) -> str:
    """Insert the task, set UPDATED (and STATUS with reopen), append the Log line; return the task id."""
    lines = path.read_text(encoding="utf-8").splitlines()
    major = re.sub(r"\D", "", milestone) or "0"
    task_re = re.compile(r"- \[.\] T" + major + r"\.(\d+)\b")
    minors = [int(m.group(1)) for line in lines if (m := task_re.match(line))]
    task_id = f"T{major}.{max(minors, default=0) + 1}"
    entry = [
        f"- [ ] {task_id} {one_line(title)}",
        f"  - files: {one_line(files)}",
        f"  - reads: {one_line(reads)}",
        f"  - design: {one_line(design)}",
        f"  - acceptance: `{one_line(acceptance)}`",
        f"  - model: {one_line(model)}".rstrip(),
        "  - notes:",
        "  - verified:",
    ]
    log_idx = next((i for i, line in enumerate(lines) if line.startswith("## Log")), len(lines))
    insert_at = log_idx
    while insert_at > 0 and lines[insert_at - 1].strip() == "":
        insert_at -= 1
    if insert_at > 0 and lines[insert_at - 1].strip() == PLACEHOLDER:
        del lines[insert_at - 1]
        insert_at -= 1
    if first:
        insert_at = next((i for i, line in enumerate(lines[:insert_at]) if line.startswith("- [ ] T")), insert_at)
    lines[insert_at:insert_at] = entry

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if reopen and lines and lines[0] == "STATUS: MILESTONE_DONE":
        lines[0] = "STATUS: RUNNING"
    for i, line in enumerate(lines[:3]):
        if line.startswith("UPDATED:"):
            lines[i] = f"UPDATED: {now}"
    if log:
        lines.append(f"- {now[:10]} wrapper: {one_line(log)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return task_id


def main() -> int:
    """Command line entry."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("progress")
    parser.add_argument("milestone")
    for name in ("title", "files", "reads", "design", "acceptance"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--model", default="")
    parser.add_argument("--log", default="")
    parser.add_argument("--first", action="store_true")
    parser.add_argument("--reopen", action="store_true")
    args = parser.parse_args()
    print(
        add_task(
            pathlib.Path(args.progress),
            args.milestone,
            args.title,
            args.files,
            args.reads,
            args.design,
            args.acceptance,
            args.model,
            args.log,
            args.first,
            args.reopen,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
