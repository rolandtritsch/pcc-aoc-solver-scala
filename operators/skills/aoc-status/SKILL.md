---
name: aoc-status
description: Inspect parallel AoC company progress, live workers, durable reservations, and exact issue checkpoints without changing state.
---

Use the canonical operator in `pcc-aoc-solver-scala/operators/aoc.py`.
Run `status --company COMPANY --repository PATH` for API, Git, ECS/EFS and
server-metrics evidence; run `explain --company COMPANY --issue ISSUE_ID`
for the exact assignment and publication/submission checkpoints.

Read [operations][] for configuration and recovery. Distinguish an API run
ending from a remote process stopping, and accepted site facts from merged
repository completion. Keep credentials and raw process environments private.
Use AWS profile `roland`. This skill does not authorize mutations.

[operations]: ../../OPERATIONS.md
