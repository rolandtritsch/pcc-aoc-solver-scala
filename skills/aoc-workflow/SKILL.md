---
name: aoc-workflow
description: Continue deterministic CTO-owned stages and recovery
---

Use the complete imported [aoc-runtime][] release. The launcher performs
mechanical stages; only Solver runs model reasoning. The CTO dispatches
`SITE_ACCEPTED_MISSING_CODE` as compare-only backfill: full gather/solve stages,
but a Submitter that compares instead of submitting again.


[aoc-runtime]: ../aoc-runtime/SKILL.md
