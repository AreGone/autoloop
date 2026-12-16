"""The loop's indicators over the last hours, from its own log and the commits of the checked-out branch.

Usage:
  metrics.py line [--hours N]     one line for the status report (default: the last 24 hours)
  metrics.py json [--hours N]     the same figures as JSON

What is counted, all within the window:
  verified, reopened   the "Verified T<id>" and "Reopen T<id>: ..." commits; first_pass is the share of the
                       tasks verified in the window that were never reopened (a wrapper's own reopen counts)
  runs, timeouts       the "stage <name> (...)" lines of log/kickoff.log and the "hit the <n>s timeout" lines
  run_hours            the time between a "stage" line and the next line of the log, summed: what the runs took
                       (a "stage" line with no line for six hours after it is a wrapper that was stopped)
  owner_hours          the time after a "waiting for the owner's answers" line until the loop went on
  gate_red             the gates and checks that failed: the "CI red on" lines and the red gates during a milestone
  down_hours           the time after the wrapper's last line when it exited (the cap, a block nobody answered)
                       until its next line

The log's lines carry UTC stamps ("2026-11-01T00:00:00Z ..."); lines without one belong to the line before.
Nothing is written; a missing log or a repository without commits gives zeros.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
AUTOLOOP_DIR = pathlib.Path(os.environ.get("AUTOLOOP_DIR") or HERE.parent)
STAMP_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ) (.*)$")
TASK_RE = re.compile(r"^(Verified|Reopen) (T\d+(?:\.\d+)*)\b")
EXIT_RE = re.compile(
    r"^(iteration cap \d+ reached|blocked with no answer path|held with no answer path|staging left up|staging stopped)"
)
RED_RE = re.compile(r"^(CI red on|local gate red on \S+ after)")
# How long a wait or a run may look in the log before the wrapper is taken to have been down instead.
START_GAP_S = 300
# A "stage" line followed by nothing for longer than this was not a run: the wrapper was stopped during it.
RUN_MAX_S = 6 * 3600


def log_events(path: pathlib.Path) -> list[tuple[dt.datetime, str]]:
    """The stamped lines of the wrapper's log, in order."""
    events: list[tuple[dt.datetime, str]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return events
    for line in text.splitlines():
        match = STAMP_RE.match(line)
        if match:
            when = dt.datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
            events.append((when, match.group(2)))
    return events


def commits(repo: pathlib.Path) -> list[tuple[dt.datetime, str]]:
    """The commits of the branch: when, and the subject."""
    out = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%ct %s"], capture_output=True, text=True, check=False
    ).stdout
    found = []
    for line in out.splitlines():
        stamp, _, subject = line.partition(" ")
        if stamp.isdigit():
            found.append((dt.datetime.fromtimestamp(int(stamp), dt.timezone.utc), subject))
    return found


def measure(repo: pathlib.Path, log_path: pathlib.Path, hours: float, now: dt.datetime | None = None) -> dict:
    """The figures of the window that ends now."""
    now = now or dt.datetime.now(dt.timezone.utc)
    since = now - dt.timedelta(hours=hours)
    history = commits(repo)
    ever_reopened = {m.group(2) for _, s in history if (m := TASK_RE.match(s)) and m.group(1) == "Reopen"}
    verified = {
        m.group(2) for when, s in history if when >= since and (m := TASK_RE.match(s)) and m.group(1) == "Verified"
    }
    reopened = sum(1 for when, s in history if when >= since and (m := TASK_RE.match(s)) and m.group(1) == "Reopen")
    events = log_events(log_path)
    figures = {
        "hours": hours,
        "verified": len(verified),
        "reopened": reopened,
        "first_pass": round(100 * len(verified - ever_reopened) / len(verified)) if verified else None,
        "runs": 0,
        "timeouts": 0,
        "gate_red": 0,
        "run_hours": 0.0,
        "owner_hours": 0.0,
        "down_hours": 0.0,
    }
    waiting_since: dt.datetime | None = None
    for index, (when, text) in enumerate(events):
        nxt = events[index + 1][0] if index + 1 < len(events) else now
        if waiting_since is not None and (text.startswith("stage ") or "resuming" in text or EXIT_RE.match(text)):
            figures["owner_hours"] += overlap(waiting_since, when, since, now)
            waiting_since = None
        if text.startswith("waiting for the owner's answers") or text.startswith("every task left is held"):
            waiting_since = waiting_since or when
        if when < since:
            if text.startswith("stage "):
                figures["run_hours"] += run_seconds(when, nxt, since, now)
            elif EXIT_RE.match(text) and (nxt - when).total_seconds() > START_GAP_S:
                figures["down_hours"] += overlap(when, nxt, since, now)
            continue
        if text.startswith("stage ") and "timeout" not in text:
            figures["runs"] += 1
            figures["run_hours"] += run_seconds(when, nxt, since, now)
        elif re.search(r"hit the \d+s timeout", text):
            figures["timeouts"] += 1
        elif RED_RE.match(text):
            figures["gate_red"] += 1
        elif EXIT_RE.match(text) and (nxt - when).total_seconds() > START_GAP_S:
            figures["down_hours"] += overlap(when, nxt, since, now)
    if waiting_since is not None:
        figures["owner_hours"] += overlap(waiting_since, now, since, now)
    for name in ("run_hours", "owner_hours", "down_hours"):
        figures[name] = round(figures[name] / 3600, 1)
    return figures


def run_seconds(start: dt.datetime, end: dt.datetime, since: dt.datetime, now: dt.datetime) -> float:
    """The seconds of a run that lie in the window; none for a span too long to be a run."""
    return 0.0 if (end - start).total_seconds() > RUN_MAX_S else overlap(start, end, since, now)


def overlap(start: dt.datetime, end: dt.datetime, since: dt.datetime, now: dt.datetime) -> float:
    """The seconds of [start, end] that lie in the window."""
    return max(0.0, (min(end, now) - max(start, since)).total_seconds())


def line(figures: dict) -> str:
    """The figures as one line of the status report."""
    first = "" if figures["first_pass"] is None else f", {figures['first_pass']}% first time"
    parts = [
        f"{figures['verified']} tasks verified{first}",
        f"{figures['reopened']} reopened",
        f"{figures['runs']} runs in {figures['run_hours']} h"
        + (f" ({figures['timeouts']} timed out)" if figures["timeouts"] else ""),
    ]
    if figures["gate_red"]:
        parts.append(f"{figures['gate_red']} red gate or check")
    if figures["owner_hours"]:
        parts.append(f"{figures['owner_hours']} h waiting for your answers")
    if figures["down_hours"]:
        parts.append(f"{figures['down_hours']} h down")
    return f"last {figures['hours']:g} h: " + ", ".join(parts)


def main() -> int:
    """Command line entry."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["line", "json"])
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--log", default=str(AUTOLOOP_DIR / "log" / "kickoff.log"))
    parser.add_argument("--repo", default=os.environ.get("AUTOLOOP_REPO") or str(AUTOLOOP_DIR))
    args = parser.parse_args()
    figures = measure(pathlib.Path(args.repo), pathlib.Path(args.log), args.hours)
    print(json.dumps(figures) if args.command == "json" else line(figures))
    return 0


if __name__ == "__main__":
    sys.exit(main())
