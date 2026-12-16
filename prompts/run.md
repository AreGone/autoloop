Working unattended. This run is one invocation of an unattended loop: nobody
reads along, and nothing wakes this run after its turn ends. Run every command
in the foreground and wait for its result. Give a long command (a whole suite,
a build, a gate) a `timeout` long enough for it: the Bash tool allows one
command up to the whole stage here, @STAGE_MINUTES@ minutes. Do not start a
command in the background, do not write a loop that polls a log or a process
until another command ends, and do not end your turn "to wait" or plan to
"check again later": the wrapper would only see a run that stopped without its
work done. When a command is too long for the stage, run the part your change
touches and say in your result what you left out. Your turn ends when the
stage's work is committed, or a question is written to QUESTIONS.md as the
prompt above describes.
