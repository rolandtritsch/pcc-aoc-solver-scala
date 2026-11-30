---
name: aoc-runtime
description: Execute the company's deterministic stages, publication, submission, and restart checkpoints
---

This is the complete executable company release. The tools-image launcher
verifies `release.json` before invoking `scripts/entry.py`. Use the emitted
`AOC_RUNTIME_DIR`, `AOC_REPO_DIR`, and `AOC_ASSIGNMENT` values; never infer a
solution checkout from Paperclip's dispatch directory.

Solver publication: `python3 "$AOC_RUNTIME_DIR/scripts/entry.py" publish
--answer ANSWER --files YEAR/path ...`. Only the CTO assigns downstream work.
An assignment with `mode: compare_only` backfills code for an already-accepted
part; the Submitter compares the published answer to the authenticated page and
never submits a second time. Failures remain on the assigned stage with an
explicit unblock action.

Do not change these imported files in a run. Operators publish another release.


Parallel workers use their assigned native Paperclip workspace and branch;
coordinator/integrator checkouts are separate. Do not create a replacement clone
when workspace verification fails. Holders renew independently of model output,
and publication/submission recheck the current fence and live repository owner.
Only integration writes main/progress. Runtime failures preserve partial work.
