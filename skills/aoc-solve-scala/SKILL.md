---
name: aoc-solve-scala
description: Solve and publish an assigned Scala puzzle from first principles
---

Use the complete imported [aoc-runtime][] release. The launcher performs
mechanical stages; only Solver runs model reasoning.

Derive the assigned solution from official rules, examples, and personal input.
Do not obtain existing puzzle implementations, editorials, walkthroughs, or answers
from the web, local repositories, or another agent. Preserve other working parts.
Solve only the assigned part, even if you recognize the puzzle from training:
publishing a `PartN.scala` file for an `N` beyond the assigned part is rejected,
since that part has not actually been gathered or assigned yet. In compare-only
backfill, an accepted answer on the AoC page is still off-limits as solver input;
derive the code normally and let the Submitter compare afterward.

Code quality/convention authority: `scala3-aoc/AGENTS.md` in the solution checkout.
This skill does not restate it — read it before writing any solution file.

Publish only through:
`python3 "$AOC_RUNTIME_DIR/scripts/entry.py" publish --answer ANSWER --files PATH ...`
The helper formats, executes assigned-day tests, checks exact runner output,
commits allowed files to the assigned day branch, verifies remote state, and
records the result. The integrator gates the combined tree with full-year tests.
A successful solve without this publication is incomplete. On failure preserve work
and record the actual blocker; do not guess another answer or change the workflow.

[aoc-runtime]: ../aoc-runtime/SKILL.md
