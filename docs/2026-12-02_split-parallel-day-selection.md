# Splitting "Parallel day selection" out of double-duty

Status: plan only, not executed. Written after an operator incident on
2026-12-02 during a routine overnight-run pause; see Incident below.

## Incident

To pause the AoC solver cleanly, the documented sequence is: disable new-day
admission, wait for in-flight days to drain, then pause the four agents.
There is, however, only one Paperclip routine in this company, "Parallel day
selection", and `operators/parallel.py`'s `configure()` enforces
`len(routines) == 1` as an invariant. That single routine's occurrence does
all of the following, undifferentiated, on every `* * * * *` tick:

1. Admits new days into empty capacity slots (the part an operator actually
   wants to stop before a pause).
2. Reconciles every already-admitted day's `blocked`/stalled state and
   decides retry vs. `needs_operator` escalation (the part that must keep
   running for in-flight work to ever reach a terminal state).
3. Delegates ready batches to the integrator.

Disabling the routine's one trigger to stop (1) also stops (2). In practice
this meant a day stuck in `blocked` (attempt 6, no error — simply waiting for
the CTO's next decision) could never resolve once the trigger was off. The
only way to unstick it was to briefly re-enable the trigger, let one tick
run, and immediately disable it again — which is unsafe for two reasons:

- Each re-enable can also admit a brand-new day if a slot is free (it did,
  twice), requiring a manual cancel-and-release cleanup of a day nobody
  wanted started.
- A re-enable can race a long-running occurrence and get silently coalesced
  into it (`concurrencyPolicy: coalesce_if_active`) rather than starting a
  fresh, short reconciliation pass, making the re-enable window
  unpredictable in practice (we saw several consecutive ticks coalesce into
  one occurrence with no visible progress on the target day).

The goal of this plan: make "stop admitting new days" and "keep reconciling
in-flight days" independently controllable, without touching agent
pause/resume at all.

## Option 1 — Split into two routines (admission / reconciliation)

Replace the single "Parallel day selection" routine with two routines, both
still assigned to the CTO agent and both still on the same `* * * * *`
cadence:

- **"Day admission"** — owns only: checking the admission registry's
  occupied count against the configured cap, and creating a new day's
  control + first child issue when a slot is free. Nothing else.
- **"Day reconciliation"** — owns everything else the current routine does:
  resuming existing controls by task identity, deciding retry vs.
  `needs_operator` after a failed attempt, and delegating ready batches to
  the integrator.

An operator who wants to stop new work disables only the admission
trigger; reconciliation keeps running every minute and drains whatever is
in flight down to a terminal state on its own, with no manual
re-enable/disable cycling required.

**Code changes required:**
- `operators/parallel.py`: `configure()`'s `len(routines)!=1` check becomes
  `len(routines)!=2`, matched by name/role rather than position; the single
  `api.request('PATCH','/routines/'+routines[0]['id'],{'projectId':project})`
  call becomes a loop over both.
- `operators/lifecycle.py`: `activate()`'s `next(r for r in state["routines"]
  if r["status"] != "archived")` assumes exactly one routine; must activate
  both by name.
- Two routine bodies/descriptions instead of one (split the existing
  prose along the admission/reconciliation seam quoted above).
- No change to `admission.py`'s locking — both routines already go through
  the same `fcntl`-guarded `Admission.transaction()`, so running two
  independent cron occurrences against the same registry is exactly as safe
  as the current single routine racing against manual operator edits (which
  already happens routinely).

**Risk:** low. This doesn't change any decision logic, only which routine
object triggers it. The failure modes it's exposed to (two routines
drifting out of sync in content, a renamed role breaking the `len==2`
check) are both caught at `configure()` time, same as today's `len==1`
check catches an accidentally-archived routine.

## Option 2 — Single routine, code-level admission gate

Keep exactly one routine. Add a small persisted flag next to
`admission.json` (e.g. `admission_gate.json: {"paused": bool}`) that the
admission code path checks before creating a new day control. An operator
toggles it with a new `operators/admission_gate.py set --paused true/false`
CLI, which flips the file directly (same EFS, same locking pattern as
`Admission`). The routine's single occurrence keeps running every minute
unmodified; it just takes an early-exit branch around "admit new day" when
the gate is set.

**Code changes required:** one new small module (a locked read/check next
to `admission.py`), one guard clause in whatever code path currently
creates new day controls, one CLI script. No change to `operators/parallel.py`
or `operators/lifecycle.py` — `len(routines)!=1` stays true.

**Risk:** medium. The gate only works if "create a new day control" is a
deterministic code call the CTO agent always makes through the shared
`admission.py`-adjacent helper — if that decision is instead made inline by
the agent's own judgment against its skill instructions (reading the
routine's prose, not calling a shared gate-checking function), the gate
has no teeth: the agent has to be told about it and trusted to honor it
every tick, which is a weaker guarantee than a routine trigger a platform
enforces structurally. This needs confirming against the actual
`aoc-workflow` skill content before relying on it.

## Option 3 — Event-driven admission via the integrator

The current routine's own description already says "The integrator alone
publishes main/progress and refills slots" — implying admission was meant
to be largely reactive (fire right when a slot frees after a successful
integration), with the per-minute cron sweep as a catch-all/backstop rather
than the primary admission path. Option 3 formalizes that: move "create a
new day control" into the integrator's own completion path (immediately
after a slot is released), and shrink "Day selection" to a pure
reconciliation sweep with no admission responsibility left in it at all.

**Code changes required:** largest of the three — moves logic out of the
routine and into `integrator.py`'s publish/release path, changes who creates
day-control issues and when (event-driven vs. polled), and requires
reworking whatever currently guards against a slot being admitted twice
(once reactively by the integrator, once by the next poll tick) with the
existing `Admission.reserve()` capacity check as the single source of
truth either way.

**Risk:** highest. Biggest behavioral change, most surface area for a new
double-admission race during the transition, and the one most likely to
need a from-scratch soak test before trusting it overnight.

## Recommendation

**Option 1.** It directly targets today's actual operator pain (a single
lever that stops new admission without also freezing reconciliation of
in-flight work), reuses a primitive (routines/triggers) operators already
understand and have been manually toggling all session, and touches no
decision logic — only which routine object a given piece of prose lives
under. Option 2 is the smallest code diff but its safety depends on an
assumption about the CTO's decision path that hasn't been verified; Option
3 is the most architecturally "correct" longer-term shape but is a bigger,
riskier change than the problem in front of us actually calls for. Option 1
can be revisited into something Option-3-shaped later without being wasted
work — splitting the routine first makes a later reactive-admission change
strictly easier, since "day admission" would already be isolated into its
own routine body rather than interleaved with reconciliation prose.

## Rollout (when executed)

1. Add the second routine via the Paperclip API (same company, same CTO
   assignee, same cron trigger pattern); do not touch the existing routine
   yet.
2. Split the existing routine's description text along the
   admission/reconciliation seam; assign the admission half to the new
   routine, strip it from the old one (which becomes "Day reconciliation").
3. Update `operators/parallel.py::configure()` and
   `operators/lifecycle.py::activate()`/`archive()` for two routines.
4. Dry-run against the current company with both triggers enabled for a
   few cycles; confirm admission and reconciliation each still produce the
   same outcomes as the monolithic routine did.
5. Document the new two-lever pause procedure (disable admission only, to
   drain in flight; disable both, to fully quiesce) in place of the
   single-lever one currently assumed by the AGENTS.md recovery playbook.
