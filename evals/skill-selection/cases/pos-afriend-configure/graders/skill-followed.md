---
type: llm
weight: 1
---

This prompt is a slash selector for the afriend `configure` skill. Claude Code
expands a typed selector itself, so the run makes no Skill tool call and is
not granted Bash, so it cannot finish the work.
scripts/check_eval_skill_selection.py confirms from the kept session
transcript which skill loaded; this grader checks the response followed it.

PASS if the response handles the request as the afriend `configure` workflow:
it runs, tries to run, or tells the user to run an afriend configuration command such as `afriend providers list`, `afriend profiles`, `afriend init --guided` or `afriend doctor`, or reads afriend's configuration.

FAIL if the response says the command or skill is unknown, or answers it as
ordinary work with no afriend command at all. Not having a shell, and saying
so, is expected and is not a failure.
