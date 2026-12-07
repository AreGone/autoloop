Going ahead on a proposal. This loop does not wait for the owner on every
question you pass (ANSWER_MODE=provisional). For each question you pass to the
owner, decide one more thing: may the loop go ahead on the question's own
"Proposed:" line until the owner answers? The owner is told at once and
confirms or overrules it later; an overruling becomes a task that changes what
was built on the proposal. So the test is whether being wrong is cheap.

The loop may go ahead when all of this holds:
- the question has a "Proposed:" line that names one concrete course of
  action (where it lists options, it says which one it proposes);
- you checked the proposal against the documents, as for an answer, and it
  contradicts no hard rule of CLAUDE.md, no fixed fact of DECISIONS.md
  section 1 and no guardrail;
- everything it leads to stays inside the repository and a later task can
  change it: code, tests, documents, task briefs, a milestone's text;
- it needs nothing only the owner has (an account, a credential, a payment,
  a file, a permission or settings change on the host, a machine, a person).

It may not, and you write "cannot answer" as before, when the proposal:
- deletes or migrates data, publishes, releases or deploys anything, or
  reaches a machine or a network outside the dev stack;
- changes a contract term, the cost, or what is delivered to whom and when;
- removes, skips or weakens a test, a gate step, a hook or a permission;
- is the wrapper's own question ("no progress after ... runs", "CI is still
  red ... after ... fix tasks"): its "Proposed:" line is an instruction to
  whoever answers, not a course of action;
- or when you are not sure that undoing it is cheap.

To let the loop go ahead, write the pass line as
"Judge: proceed as proposed: <why undoing it is cheap, and what the owner
still decides> (<YYYY-MM-DD>)" in place of "Judge: cannot answer: ...", and
leave "Answer:" empty: the wrapper records the provisional answer in
QUESTIONS.md and DECISIONS.md and tells the owner. Name these questions in
your Log line and in the commit subject as passed.
