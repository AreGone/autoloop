"""Settle a conflicted file when both sides only added lines at the same place.

Usage: merge_added.py <ours> <base> <theirs>

Merges the three versions like git does. A conflict in which the common version has no line, so that each side
only added, keeps both additions, theirs first (they are on the base branch already); the merged text goes to
stdout. A conflict in which a side changed or removed a line is nobody's guess: exit 1, no output.
Used by lib/pr.sh for DECISIONS.md and HISTORY.md, where two milestones add their rows at the same place.
"""

from __future__ import annotations

import subprocess
import sys

# Longer than any marker-like line a Markdown file would carry.
SIZE = 40


def settle(text: str) -> str | None:
    """The diff3-style merge with its added-on-both-sides conflicts settled; None when another kind is left."""
    out: list[str] = []
    ours: list[str] = []
    theirs: list[str] = []
    where = "both"
    for line in text.splitlines(keepends=True):
        mark = line[:SIZE]
        if where == "both" and mark == "<" * SIZE:
            where, ours, theirs = "ours", [], []
        elif where == "ours" and mark == "|" * SIZE:
            where = "base"
        elif where == "base" and mark == "=" * SIZE:
            where = "theirs"
        elif where == "theirs" and mark == ">" * SIZE:
            out += theirs + ours
            where = "both"
        elif where == "base":
            return None
        else:
            {"both": out, "ours": ours, "theirs": theirs}[where].append(line)
    return "".join(out)


def main() -> int:
    if len(sys.argv) != 4:
        print("usage: merge_added.py <ours> <base> <theirs>", file=sys.stderr)
        return 2
    merged = subprocess.run(
        ["git", "merge-file", "-p", "-q", "--diff3", f"--marker-size={SIZE}", *sys.argv[1:]],
        capture_output=True,
        text=True,
        check=False,
    )
    if merged.returncode < 0 or merged.returncode > 127:
        print(merged.stderr, file=sys.stderr)
        return 1
    text = settle(merged.stdout)
    if text is None:
        return 1
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
