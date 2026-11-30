---
name: aoc-reset-test
description: Recover authorized parallel AoC test attempts with saved soft or hard reset plans while preserving published solutions and submission evidence.
---

Use the canonical `operators/aoc.py reset-test plan|apply|verify` workflow in
`pcc-aoc-solver-scala`; read [operations][]. Scope the saved plan to the requested
company and year. Honor existing user authorization and pass its concrete
`planHash` to apply; do not broaden a test retry into a storage reset.

Both modes drain roles, prove remote stop, preserve POST intents/cooldowns and
accepted Git/site facts, and advance fences. Soft reset reuses the known day
workspace. Hard reset retains the old workspace as quarantine and starts a fresh
branch from the last published predecessor; it never rewinds main or deletes
accepted code. Keep the generation. Resume only after readback and qualification.

An uncertain POST remains parked until authenticated reconciliation and an
explicit operator disposition. A missing stop proof blocks mutation. Use AWS
profile `roland`; keep credentials outside arguments, records, and task comments.

[operations]: ../../OPERATIONS.md
