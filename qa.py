"""Questions: the judge's bookkeeping, then Telegram for what the judge passes to the owner.

Usage:
  qa.py list [--ids] [--unjudged] [--provisional]
                                   print the open questions (or only their ids; or only those without a Judge: line;
                                   or, with --provisional, the ones answered provisionally and not yet confirmed)
  qa.py send [--new]               send every unanswered question in QUESTIONS.md to the chat; with --new only
                                   the ones not sent before (their ids are kept in log/questions-sent)
  qa.py holds                      print the ids of the tasks the open questions hold (their "Holds:" lines);
                                   exit 1 when an open question holds everything: it has no Judge: line, no
                                   Holds: line, or "Holds: all"
  qa.py wait [--timeout S]         long-poll the chat until every open question has an answer; record each one
  qa.py wait --from-file F         same, but read answers from a text file (tests; one "Q1 answer" per line)
  qa.py provisional                go ahead on the proposal of every open question the judge marked
                                   "Judge: proceed as proposed: ..."; record it as a provisional answer, tell the owner
  qa.py poll [--from-file F]       read the chat once without waiting: answers to open questions, and the owner's
                                   confirmation or overruling of provisional answers
  qa.py carry                      print the sections of the provisional answers nobody confirmed (the next
                                   milestone's QUESTIONS.md keeps them)
  qa.py judged --before-open "1 2" --before-unjudged "1 2" --log F
                                   after a judge run: append what changed to the judge log, reconcile STATUS,
                                   print a summary; exit 1 when nothing changed
  qa.py judge-log [--since EPOCH] [--log F]
                                   print the judge log lines newer than EPOCH (the status report)

An answer is a Telegram message from the configured chat that starts with the question id:
"Q1 use the mirror at ..." (also "Q1:" or "Q1 -"). Multi-line messages are kept whole.
Recording an answer: the question's "Answer:" line in QUESTIONS.md, a row in DECISIONS.md section 2
(so the next run reads it where every run looks), and when no question is left open,
"STATUS: RUNNING" in PROGRESS.md; the three files are committed. Only messages from TELEGRAM_CHAT_ID count.
When two questions carry one id (a run reused a number), the answer goes to the one still open.
The judge run (prompts/judge.md) records its answers in the same two places itself, with "(judge, <date>)"
on the Answer: line, and marks a question it passes to the owner with a "Judge: cannot answer: ..." line.
Each question goes out with a button when it has a "Proposed:" line: "Accept proposed" answers it with one tap.

A provisional answer (ANSWER_MODE=provisional in autoloop.env) is the question's own proposal, taken while the
owner has not answered: "Answer: Proceed as proposed: ... (provisional, <date>)" and a DECISIONS.md row that ends
in "(provisional)". It counts as an answer, so the loop goes on. The owner confirms it ("Q1 ok", or the button)
or overrules it ("Q1 <another answer>"): the answer and the row are replaced, and a task is added to PROGRESS.md
that changes what was built on the proposal (add_task.py); a milestone that was done is reopened for it.

A held task (BLOCK_SCOPE=task in autoloop.env): the judge adds "Holds: T1.2 T1.3" under a question it passes to
the owner, naming the open tasks that need the answer, or "Holds: all". The loop then goes on with the other
tasks and comes back to the held ones when the answer is recorded.
Settings come from <project autoloop dir>/autoloop.env; without a token "send" prints and "wait" exits 2.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
AUTOLOOP_DIR = pathlib.Path(os.environ.get("AUTOLOOP_DIR") or HERE.parent)
REPO = pathlib.Path(
    os.environ.get("AUTOLOOP_REPO")
    or subprocess.run(
        ["git", "-C", str(AUTOLOOP_DIR), "rev-parse", "--show-toplevel"], check=True, capture_output=True, text=True
    ).stdout.strip()
)
QUESTIONS = REPO / "QUESTIONS.md"
DECISIONS = REPO / "DECISIONS.md"
PROGRESS = REPO / "PROGRESS.md"
LOG_DIR = AUTOLOOP_DIR / "log"
OFFSET_FILE = LOG_DIR / "telegram.offset"
JUDGE_LOG = LOG_DIR / "judge.log"
ANSWER_RE = re.compile(r"^\s*Q[-_ ]?(\d+)\s*[:\-]?\s*(.+)$", re.DOTALL | re.IGNORECASE)
# What counts as "no answer yet" on an Answer: line: empty, one bracketed placeholder such as "(human)"
# or "[owner]", dashes, or the words tbd / todo / pending / open. One bracket pair only, so an answer
# that starts with an option such as "(a)" and ends with "(judge, <date>)" is an answer; and a bracketed
# option letter or number alone, "(a)" or "(2)", is an answer too.
PLACEHOLDER_RE = re.compile(
    r"^(\((?![a-z0-9]\))[^()]*\)|\[(?![a-z0-9]\])[^\[\]]*\]|-+|tbd|todo|pending|open|\?+)?$", re.IGNORECASE
)
POLL_S = 30
# A reply that confirms a provisional answer; any other reply to it is the owner's own answer and overrules it.
CONFIRM_RE = re.compile(
    r"^(ok(ay)?|yes|accept(ed)?|agreed?|confirm(ed)?|go ahead|the proposed way is accept(ed|able))[\s.!]*$",
    re.IGNORECASE,
)
ACCEPT_TEXT = "the proposed way is accepted"
PROVISIONAL_MARK = "(provisional,"
FIELD_RE = re.compile(r"^(context|proposed|answer|judge|holds|options?|cost|impact)\s*:", re.IGNORECASE)
SENT_FILE = LOG_DIR / "questions-sent"


def load_env() -> dict[str, str]:
    """Read <project autoloop dir>/autoloop.env (KEY=value lines) on top of the process environment."""
    env = dict(os.environ)
    env_file = AUTOLOOP_DIR / "autoloop.env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return env


class Question:
    """One "## Q<id> ..." section of QUESTIONS.md."""

    def __init__(self, qid: str, heading: str, body_lines: list[str], start: int, end: int) -> None:
        """Keep the id, the heading line, the body and the line span in the file."""
        self.qid = qid
        self.heading = heading
        self.body_lines = body_lines
        self.start = start
        self.end = end

    @property
    def answered(self) -> bool:
        """True when the Answer: line has content."""
        return self.answer is not None

    @property
    def answer(self) -> str | None:
        """The content of the Answer: line, or None when it is empty or a placeholder."""
        for line in self.body_lines:
            if line.lower().startswith("answer:"):
                text = line.split(":", 1)[1].strip()
                return None if PLACEHOLDER_RE.match(text) else text
        return None

    @property
    def judge_line(self) -> str | None:
        """The content of the Judge: line (the judge passed the question to the owner), or None.

        An empty "Judge:" line (a run that copied the layout of a judged question above it) is not a
        judgement: the question still goes to the judge.
        """
        for line in self.body_lines:
            if line.lower().startswith("judge:"):
                text = line.split(":", 1)[1].strip()
                if text:
                    return text
        return None

    @property
    def holds(self) -> list[str] | None:
        """The task ids of the Holds: line; None when the question holds every task.

        It holds every task when the judge has not passed it, when it has no Holds: line, and when the
        line says "all" or names no task id.
        """
        if self.judge_line is None:
            return None
        for line in self.body_lines:
            if line.lower().startswith("holds:"):
                ids = re.findall(r"\bT\d+(?:\.\d+)*\b", line.split(":", 1)[1])
                if re.search(r"\ball\b", line.split(":", 1)[1], re.IGNORECASE) or not ids:
                    return None
                return ids
        return None

    @property
    def judged(self) -> bool:
        """True when the judge answered it or passed it to the owner."""
        return self.judge_line is not None or (self.answer is not None and "(judge" in self.answer)

    @property
    def proposed(self) -> str:
        """The Proposed: field in one line (its wrapped lines joined); empty when the question has none."""
        parts: list[str] = []
        for raw in self.body_lines:
            line = raw.strip()
            if parts and (not line or FIELD_RE.match(line)):
                break
            if parts:
                parts.append(line)
            elif line.lower().startswith("proposed:"):
                parts.append(line.split(":", 1)[1].strip())
        return " ".join(part for part in parts if part)

    @property
    def may_proceed(self) -> bool:
        """True when the judge passed it to the owner and said the loop may go ahead on the proposal meanwhile."""
        return (self.judge_line or "").lower().startswith("proceed as proposed")

    @property
    def provisional(self) -> bool:
        """True when its answer is the proposal, taken provisionally, and the owner has not confirmed it."""
        return PROVISIONAL_MARK in (self.answer or "")

    def text(self) -> str:
        """The question as sent to the chat: the heading, then one line per field or paragraph.

        QUESTIONS.md is hard-wrapped at about 76 columns; a line break inside a sentence misleads in a
        chat, so wrapped lines are joined and a break appears only before a field (Context:, Proposed:,
        Judge:, Answer:), a list item, or after a blank line.
        """
        paragraphs: list[str] = [self.heading.lstrip("# ").strip()]
        open_paragraph = False
        for raw in self.body_lines:
            line = raw.strip()
            if not line:
                open_paragraph = False
                continue
            starts_new = (
                bool(FIELD_RE.match(line)) or line.startswith(("- ", "* ")) or bool(re.match(r"^\d+[.)] ", line))
            )
            if open_paragraph and not starts_new:
                paragraphs[-1] += " " + line
            else:
                paragraphs.append(line)
                open_paragraph = True
        return "\n".join(paragraphs)


def parse_questions() -> list[Question]:
    """Return every Q section of QUESTIONS.md with its line span."""
    lines = QUESTIONS.read_text().splitlines()
    questions: list[Question] = []
    # Headings inside fenced code blocks (the format example in the file's header) are not questions.
    in_fence, starts = False, []
    for i, line in enumerate(lines):
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence and re.match(r"^## Q", line):
            starts.append(i)
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        # A section ends at the next question heading or at the next fence, so the example never leaks in.
        for k in range(start + 1, end):
            if lines[k].startswith("```"):
                end = k
                break
        match = re.match(r"^## Q[-_ ]?(\w+)", lines[start])
        qid = match.group(1) if match else str(n + 1)
        questions.append(Question(qid, lines[start], lines[start + 1 : end], start, end))
    return questions


def open_questions() -> list[Question]:
    """The unanswered ones."""
    return [q for q in parse_questions() if not q.answered]


def telegram(env: dict[str, str], method: str, **fields: str) -> dict:
    """Call one Bot API method; raise on HTTP or API failure."""
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(fields).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=60) as resp:  # noqa: S310
        payload = json.loads(resp.read().decode())
    if not payload.get("ok"):
        raise RuntimeError(f"telegram {method}: {payload}")
    return payload["result"]


def configured(env: dict[str, str]) -> bool:
    """Token and chat id present."""
    return bool(env.get("TELEGRAM_BOT_TOKEN")) and bool(env.get("TELEGRAM_CHAT_ID"))


def button(label: str, data: str) -> str:
    """The reply_markup of a message with one button; tapping it comes back as the callback data."""
    return json.dumps({"inline_keyboard": [[{"text": label, "callback_data": data}]]})


def tell(env: dict[str, str], text: str, markup: str = "") -> None:
    """Send one message to the owner, with a button when given; print it when Telegram is not configured."""
    if configured(env):
        fields = {"chat_id": env["TELEGRAM_CHAT_ID"], "text": text[:4000]}
        if markup:
            fields["reply_markup"] = markup
        telegram(env, "sendMessage", **fields)
    else:
        print(f"telegram (not configured):\n{text}\n")


def send(env: dict[str, str], only_new: bool = False) -> int:
    """Send every open question, each with its "Accept proposed" button when it has a proposal.

    With only_new the questions sent before are left out; the ids sent are kept in log/questions-sent.
    """
    opens = open_questions()
    if not opens:
        print("no open questions")
        return 0
    sent = set(SENT_FILE.read_text().split()) if SENT_FILE.exists() else set()
    if only_new:
        opens = [q for q in opens if q.qid not in sent]
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    SENT_FILE.write_text(" ".join(sorted(sent | {q.qid for q in opens})) + "\n")
    for q in opens:
        tap = ', or tap "Accept proposed"' if q.proposed else ""
        text = (
            f'autoloop question {q.qid} (reply with "Q{q.qid} <your answer>"{tap}; it is recorded in DECISIONS.md '
            f"and the loop resumes):\n\n{q.text()}"
        )
        tell(env, text, button("Accept proposed", f"Q{q.qid} accept") if q.proposed else "")
    return 0


def set_status(status: str) -> bool:
    """Set the STATUS line of PROGRESS.md; return True when it changed."""
    progress = PROGRESS.read_text().splitlines()
    if progress and progress[0].startswith("STATUS:") and progress[0] != f"STATUS: {status}":
        progress[0] = f"STATUS: {status}"
        PROGRESS.write_text("\n".join(progress) + "\n")
        return True
    return False


def set_answer(target: Question, answer_line: str) -> None:
    """Write the Answer: line of the question's section in QUESTIONS.md (added when the section has none)."""
    lines = QUESTIONS.read_text().splitlines()
    for i in range(target.start + 1, target.end):
        if lines[i].lower().startswith("answer:"):
            lines[i] = answer_line
            break
    else:
        lines.insert(target.end, answer_line)
    QUESTIONS.write_text("\n".join(lines) + "\n")


def set_decision(target: Question, value: str) -> None:
    """Write the question's row at the end of DECISIONS.md section 2; a row it already has there is replaced."""
    decisions = DECISIONS.read_text()
    marker = "\n## 3. Process"
    if marker not in decisions:
        raise RuntimeError("DECISIONS.md has no section 3 marker")
    head, tail = decisions.split(marker, 1)
    title = target.heading.lstrip("# ").strip()
    row = f"| {title} | {value} |"  # DECISIONS.md carries no history; QUESTIONS.md does
    kept = head.rstrip("\n").split("\n")
    if any(line.startswith(f"| {title} |") for line in kept):
        kept = [row if line.startswith(f"| {title} |") else line for line in kept]
    else:
        kept.append(row)
    DECISIONS.write_text("\n".join(kept) + "\n" + marker + tail)


def commit(paths: list[pathlib.Path], subject: str) -> None:
    """Commit the files given, by name."""
    subprocess.run(["git", "add", *[str(p.relative_to(REPO)) for p in paths]], cwd=REPO, check=True)
    subprocess.run(["git", "commit", "-q", "-m", subject], cwd=REPO, check=True)


def record(qid: str, answer: str, source: str) -> None:
    """Write the answer into QUESTIONS.md and DECISIONS.md; set RUNNING when nothing stays open; commit.

    With the source "provisional" the answer is the question's proposal taken while the owner has not
    answered: the DECISIONS.md row says so, and the owner's later reply replaces both (confirm, overrule).
    """
    # A run may reuse a number already in the file; the reply then belongs to the question still open.
    same_id = [q for q in parse_questions() if q.qid == qid]
    target = next((q for q in same_id if not q.answered), same_id[0] if same_id else None)
    if target is None:
        raise KeyError(qid)
    answer_one_line = " ".join(answer.split())
    set_answer(target, f"Answer: {answer_one_line} ({source}, {dt.date.today().isoformat()})")
    set_decision(target, answer_one_line + (" (provisional)" if source == "provisional" else ""))
    changed = [QUESTIONS, DECISIONS]
    if not open_questions() and set_status("RUNNING"):
        changed.append(PROGRESS)
    commit(changed, f"Answer Q{qid} ({source}): {answer_one_line[:60]}")


def provisional_questions() -> list[Question]:
    """The questions answered provisionally that the owner has neither confirmed nor overruled."""
    return [q for q in parse_questions() if q.provisional]


def provisional_text(q: Question) -> str:
    """A provisional answer without its "(provisional, <date>)" mark."""
    return re.sub(r"\s*\(provisional, [^)]*\)\s*$", "", q.answer or "")


def confirm(q: Question, source: str) -> None:
    """The owner agrees with a provisional answer: it stays, without the provisional mark."""
    text = provisional_text(q)
    set_answer(q, f"Answer: {text} (confirmed, {source}, {dt.date.today().isoformat()})")
    set_decision(q, text)
    commit([QUESTIONS, DECISIONS], f"Confirm Q{q.qid} ({source}): the provisional answer stands")


def overrule(q: Question, answer: str, source: str, env: dict[str, str]) -> str:
    """The owner answers otherwise: the answer and its row are replaced and a task follows it; return the task id.

    The task (add_task.py) is placed before the first open task, on the planning model since nobody wrote it
    a brief: it reads the commits since the provisional answer and changes what follows the proposal. A
    milestone that was MILESTONE_DONE is RUNNING again.
    """
    answer_one_line = " ".join(answer.split())
    proposal = provisional_text(q)
    since = subprocess.run(
        ["git", "log", "-1", "--format=%h", "-F", f"--grep=Answer Q{q.qid} (provisional)"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    set_answer(
        q,
        f"Answer: {answer_one_line} ({source}, {dt.date.today().isoformat()}; overrules the provisional answer)",
    )
    set_decision(q, answer_one_line)
    # Nothing is written into the core's checkout at run time, a __pycache__ directory included.
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("add_task", HERE / "add_task.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    milestone = next(
        (line.split(":", 1)[1].strip() for line in PROGRESS.read_text().splitlines() if line.startswith("MILESTONE:")),
        "M0",
    )
    commits = f"`git log {since}..HEAD`" if since else "the commits since the provisional answer to it"
    task_id = module.add_task(
        PROGRESS,
        milestone,
        title=f"Follow the owner's answer to Q{q.qid}, which overrules the proposal the loop went ahead on",
        files="what the commits since the provisional answer built on the proposal: code, tests, documents, "
        "and the briefs of tasks not yet done",
        reads=f"QUESTIONS.md Q{q.qid}; its row in DECISIONS.md section 2; {commits}",
        design=f"The loop went ahead on the proposal of Q{q.qid} while the owner had not answered "
        f'("{proposal[:400]}"). The owner\'s answer is: "{answer_one_line[:600]}". Read {commits}, find everything '
        "that follows the proposal where the answer differs, and change it to follow the answer: code, tests, "
        "documents, and the design lines of tasks that are not done. Where nothing was built on the proposal yet, "
        "say so in notes and change nothing. Do not change the answer or its DECISIONS.md row; when the answer "
        "cannot be followed as written, write a question to QUESTIONS.md and block.",
        acceptance=env.get("CI_FIX_ACCEPTANCE", "tools/lint/lint.sh"),
        model=env.get("PLAN_MODEL", "opus"),
        log=f"the owner overruled the provisional answer to Q{q.qid}; {{task}} follows the owner's answer.",
        first=True,
        reopen=True,
    )
    progress = PROGRESS.read_text().replace(
        "{task} follows the owner's answer.", f"{task_id} follows the owner's answer."
    )
    PROGRESS.write_text(progress)
    commit([QUESTIONS, DECISIONS, PROGRESS], f"Overrule Q{q.qid} ({source}): {answer_one_line[:60]}")
    return task_id


def handle_reply(qid: str, answer: str, source: str, env: dict[str, str]) -> tuple[str, str]:
    """Act on one reply: an answer to an open question, or the confirmation or overruling of a provisional one.

    Returns what happened as a word for the wrapper's log (recorded, confirmed, "overruled <task>", closed)
    and the sentence the owner is told.
    """
    if any(q.qid == qid for q in open_questions()):
        record(qid, ACCEPT_TEXT if answer == "accept" else answer, source)
        return "recorded", f"Recorded Q{qid}. Thank you."
    q = next((q for q in provisional_questions() if q.qid == qid), None)
    if q is None:
        return "closed", f"Q{qid} is not open."
    if answer == "accept" or CONFIRM_RE.match(answer):
        confirm(q, source)
        return "confirmed", f"Q{qid} confirmed: the loop stays on the proposal."
    task_id = overrule(q, answer, source, env)
    return f"overruled {task_id}", f"Q{qid} overruled. {task_id} changes what the loop built on the proposal."


def provisional(env: dict[str, str]) -> int:
    """Go ahead on the proposal of every open question the judge marked "proceed as proposed"; tell the owner.

    Prints "provisional Q<id>" per question. A question the judge marked so that has no Proposed: line stays open.
    """
    for q in open_questions():
        if not (q.may_proceed and q.proposed):
            continue
        record(q.qid, f"Proceed as proposed: {q.proposed}", "provisional")
        print(f"provisional Q{q.qid}")
        text = (
            f"autoloop went ahead on its own proposal for question {q.qid} and did not wait. The judge: "
            f'{q.judge_line}\n\n{q.text()}\n\nTap "OK as proceeded" or reply "Q{q.qid} ok" to confirm. Reply '
            f'"Q{q.qid} <your answer>" to overrule: the loop then adds a task that changes what it built on it.'
        )
        try:
            tell(env, text, button("OK as proceeded", f"Q{q.qid} accept"))
        except (OSError, RuntimeError) as exc:
            print(f"telegram error (the answer is recorded): {exc}", file=sys.stderr)
    return 0


def carry() -> int:
    """Print the sections of the unconfirmed provisional answers, as they stand in QUESTIONS.md."""
    lines = QUESTIONS.read_text().splitlines()
    for q in provisional_questions():
        section = lines[q.start : q.end]
        while section and not section[-1].strip():
            section.pop()
        print("\n".join(section) + "\n")
    return 0


def answers_from_file(path: str) -> list[tuple[str, str]]:
    """Parse "Q1 answer" lines from a file (tests)."""
    out = []
    for line in pathlib.Path(path).read_text().splitlines():
        m = ANSWER_RE.match(line)
        if m:
            out.append((m.group(1), m.group(2).strip()))
    return out


def poll_once(env: dict[str, str], timeout: str = "20") -> list[tuple[str, str]]:
    """One getUpdates call; return (qid, answer) pairs from the configured chat; advance the offset.

    A tapped button comes as a callback query whose data is "Q<id> accept"; it is acknowledged, so the
    chat stops showing it as loading.
    """
    offset = int(OFFSET_FILE.read_text().strip() or 0) if OFFSET_FILE.exists() else 0
    updates = telegram(env, "getUpdates", offset=str(offset), timeout=timeout)
    found = []
    for update in updates:
        offset = max(offset, update["update_id"] + 1)
        callback = update.get("callback_query") or {}
        message = update.get("message") or update.get("edited_message") or callback.get("message") or {}
        if str(message.get("chat", {}).get("id")) != str(env["TELEGRAM_CHAT_ID"]):
            continue
        if callback:
            try:
                telegram(env, "answerCallbackQuery", callback_query_id=str(callback.get("id", "")))
            except (OSError, RuntimeError):
                pass
        m = ANSWER_RE.match(callback.get("data", "") if callback else message.get("text", ""))
        if m:
            found.append((m.group(1), m.group(2).strip()))
    OFFSET_FILE.parent.mkdir(parents=True, exist_ok=True)
    OFFSET_FILE.write_text(str(offset))
    return found


def poll(env: dict[str, str], from_file: str | None) -> int:
    """Read the chat once without waiting and act on every reply; print "<what happened> Q<id>" per reply."""
    if from_file:
        replies = answers_from_file(from_file)
    elif configured(env):
        try:
            replies = poll_once(env, timeout="0")
        except (OSError, RuntimeError) as exc:
            print(f"telegram error: {exc}", file=sys.stderr)
            return 0
    else:
        return 0
    for qid, answer in replies:
        what, told = handle_reply(qid, answer, "file" if from_file else "telegram", env)
        if not from_file:
            try:
                telegram(env, "sendMessage", chat_id=env["TELEGRAM_CHAT_ID"], text=told)
            except (OSError, RuntimeError) as exc:
                print(f"telegram error: {exc}", file=sys.stderr)
        if what != "closed":
            print(f"{what} Q{qid}")
    return 0


def wait(env: dict[str, str], timeout_s: int, from_file: str | None) -> int:
    """Block until every open question is answered (or the timeout); record each answer as it arrives."""
    if not open_questions():
        print("no open question in QUESTIONS.md, yet the loop is blocked: nothing to wait for", file=sys.stderr)
        return 3
    if from_file:
        for qid, answer in answers_from_file(from_file):
            what, _ = handle_reply(qid, answer, "file", env)
            if what != "closed":
                print(f"{what} Q{qid}")
        return 0 if not open_questions() else 3
    if not configured(env):
        print("telegram not configured: answer in QUESTIONS.md and DECISIONS.md by hand, set STATUS: RUNNING")
        return 2
    deadline = time.monotonic() + timeout_s
    while open_questions():
        if time.monotonic() > deadline:
            print("timeout waiting for answers")
            return 3
        try:
            for qid, answer in poll_once(env):
                what, told = handle_reply(qid, answer, "telegram", env)
                telegram(env, "sendMessage", chat_id=env["TELEGRAM_CHAT_ID"], text=told)
                if what != "closed":
                    print(f"{what} Q{qid}")
        except (OSError, RuntimeError) as exc:
            print(f"telegram error, retrying: {exc}", file=sys.stderr)
        if open_questions():
            time.sleep(POLL_S)
    print("every question answered; STATUS: RUNNING")
    return 0


def judged(before_open: str, before_unjudged: str, log_path: pathlib.Path) -> int:
    """Bookkeeping after a judge run.

    Compares the questions that were open and unjudged before the run with QUESTIONS.md now: a question
    answered since is logged as "answered" with its answer, one that gained a Judge: line as "passed"
    with the judge's reason. STATUS is reconciled with the file (RUNNING only when nothing stays open;
    BLOCKED otherwise) and PROGRESS.md committed when that changed it. Prints one summary line per
    change; exit 1 when nothing changed, so the wrapper asks the owner instead of judging again.
    """
    was_open = set(before_open.split())
    was_unjudged = set(before_unjudged.split())
    now = {q.qid: q for q in parse_questions()}
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines: list[str] = []
    for qid in sorted(was_open, key=lambda s: (len(s), s)):
        q = now.get(qid)
        if q is None:
            continue
        if q.answered:
            lines.append(f"{stamp} Q{qid} answered: {' '.join(q.answer.split())}")
        elif qid in was_unjudged and q.judge_line is not None:
            lines.append(f"{stamp} Q{qid} passed to the owner: {' '.join(q.judge_line.split())}")
    still_open = open_questions()
    wanted = "BLOCKED" if still_open else "RUNNING"
    if set_status(wanted):
        subprocess.run(["git", "add", "PROGRESS.md"], cwd=REPO, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", f"autoloop: STATUS {wanted} after the judge run"], cwd=REPO, check=True
        )
        lines.append(f"{stamp} STATUS set to {wanted} by the wrapper")
    if not lines:
        return 1
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as handle:
        handle.write("\n".join(lines) + "\n")
    for line in lines:
        print(line.split(" ", 1)[1][:600])
    return 0


def judge_log(since_epoch: int, log_path: pathlib.Path) -> int:
    """Print the judge log lines whose timestamp is after the epoch given."""
    if not log_path.exists():
        return 0
    since = dt.datetime.fromtimestamp(since_epoch, dt.timezone.utc)
    for line in log_path.read_text().splitlines():
        stamp, _, rest = line.partition(" ")
        try:
            when = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
        if when > since:
            print(f"{stamp[11:16]} {rest}")
    return 0


def main() -> int:
    """Command line entry."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "command", choices=["send", "wait", "list", "judged", "judge-log", "provisional", "poll", "carry", "holds"]
    )
    parser.add_argument("--new", action="store_true", help="send: only the questions not sent before")
    parser.add_argument("--timeout", type=int, default=7 * 24 * 3600)
    parser.add_argument("--from-file")
    parser.add_argument("--ids", action="store_true", help="list: ids only, space separated")
    parser.add_argument("--unjudged", action="store_true", help="list: only questions without a judge verdict")
    parser.add_argument("--provisional", action="store_true", help="list: the unconfirmed provisional answers")
    parser.add_argument("--before-open", default="", help="judged: the open ids before the judge run")
    parser.add_argument("--before-unjudged", default="", help="judged: the unjudged ids before the judge run")
    parser.add_argument("--log", default=str(JUDGE_LOG), help="judged, judge-log: the judge log file")
    parser.add_argument("--since", type=int, default=0, help="judge-log: epoch seconds")
    args = parser.parse_args()
    env = load_env()
    if args.command == "list":
        opens = [q for q in open_questions() if not (args.unjudged and q.judged)]
        if args.provisional:
            opens = provisional_questions()
        if args.ids:
            print(" ".join(q.qid for q in opens))
        else:
            for q in opens:
                print(q.text(), "\n")
        return 0
    if args.command == "send":
        return send(env, args.new)
    if args.command == "holds":
        held = [q.holds for q in open_questions()]
        print(" ".join(dict.fromkeys(task for ids in held if ids for task in ids)))
        return 1 if any(ids is None for ids in held) else 0
    if args.command == "provisional":
        return provisional(env)
    if args.command == "poll":
        return poll(env, args.from_file)
    if args.command == "carry":
        return carry()
    if args.command == "judged":
        return judged(args.before_open, args.before_unjudged, pathlib.Path(args.log))
    if args.command == "judge-log":
        return judge_log(args.since, pathlib.Path(args.log))
    return wait(env, args.timeout, args.from_file)


if __name__ == "__main__":
    sys.exit(main())
