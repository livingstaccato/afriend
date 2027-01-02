# Reading a finished review

What to check before you hand a report to the user.

## Reading the results like a reviewer, not a stenographer

The report is input to your judgment, not output to relay. Three things
deserve your attention before you hand anything to the user:

**Failed friends are not silent.** The friend table in `report.md` shows
status per friend. A run where two of three friends failed is not a clean bill
of health, and saying "no issues found" would be wrong. Say what did not run.

**Exit status lies.** Several CLIs exit 0 while producing nothing usable —
answering a different prompt, writing output to a file instead of stdout,
returning prose where JSON was asked for. The runner already treats these as
failures (see `troubleshooting.md`); your job is to notice when
the *pattern* suggests a misconfigured adapter rather than a quiet artifact.

**A friend that stops being dispatched has been ruled broken, not skipped.**
A downgrade saying a friend "will not be dispatched again this run" means it
failed identically twice; the runner stopped spending calls on it. Report
what it was doing wrong rather than treating the run as complete.

**A refused friend is a security refusal, not a bug.** A friend reported as
`refused: ... no OS sandbox ... available to confine it` was never started.
Its CLI does not restrain itself -- either it has no read-only mode, or its
flags were measured and none of them restricted anything -- so nothing
constrains what it reads, and an artifact under review is untrusted text that
could tell it to read anything the user can. Prefer making `sandbox-exec`
(macOS) or `bwrap` (Linux) available; Windows has neither, so there only
`--allow-unsandboxed-friend` runs such a friend. A verified read-only mode is not a
substitute: it controls writes, not filesystem reads, and does not replace OS
read confinement. An adapter may declare one and still require OS confinement
-- agy declares `readonly = true` and is refused by this path, because the
sandbox is what provides its write protection. `--allow-unsandboxed-friend` is explicit risk acceptance, not a
normal fix. It lets every friend in the run that needs the sandbox go without:
each gets same-user filesystem read access and can connect to any address and
port, including local services and cloud metadata. It never weakens the provider to do so: a
flag justified only by the outer policy is dropped rather than passed, and
where the sandbox WAS the write protection the run records
`write_protected: false` and names the friend in a downgrade.

**Duplicates are under-merged on purpose.** The default merge only combines
claims with identical text and location, so two friends describing one defect
in different words appear twice. Merge them in your presentation — that is
judgment the runner deliberately declines to make.

## Reading a cross-examination

`--mode crossexam` adds a state per claim. The states are not a ranking, and
flattening them into one would throw away the thing the mode exists to
produce.

**`deadlocked` is a result, not an error.** Judges looked and disagreed. The
report quotes both sides verbatim because the runner is not entitled to pick
one — and neither are you, by default. Present the disagreement: what each
side actually argued, and what would settle it. A deadlock on a load-bearing
claim is usually the single most valuable line in the report.

**`settled-refuted` means the judges disagreed with the author, not that the
claim was noise.** It is worth one line in your summary, not silence — a
finding that two independent models rejected is still information about where
the document reads as alarming.

**`unproven` and `discarded` describe an evidence result from working
judges.** Often that is a claim citing a path or line that does not exist.
Check the claim's `evidence` field before treating it as a real defect that
nobody could confirm. A raw sandbox access failure is different: the affected
claim is **not assessed — judge access failure**, remains `incomplete`, and
does not speak to the claim's merit.

**A claim with no judges is not a passed claim.** If every friend co-authored
it, nobody independent was left to judge, and it lands `unproven`. The
downgrade list in `run.json` says when this happened.

**`budget-exhausted` invalidates the summary, not just the last round.** The
run stopped early; claims still `contested` were mid-argument, not settled.
Say the run was truncated before reporting anything as resolved.
