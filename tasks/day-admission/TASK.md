---
name: Day admission
slug: day-admission
assignee: cto
recurring: true
---

Admit new days into free capacity only. Maintain three eligible days in
flight within the configured year/day window, with part 1 before part 2 and
the last day waiting for all earlier days. Never select 2019 while the
authorized window ends at 2018 day 25. Accepted historical work is
backfilled in compare-only mode; no accepted answer is supplied to the
Solver.

Create each missing day control together with its first child using stable
work identity, only when the admission registry shows a free slot against
the configured cap. Never touch an already-admitted day's state, retry it,
or decide its blocked/failed outcome -- that is Day reconciliation's job,
not this routine's.

Complete this occurrence after persisting its decision, including the no-op
case where no slot is free. Use the imported helpers.
