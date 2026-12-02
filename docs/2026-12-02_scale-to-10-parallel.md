# Scaling from 3 to 10 parallel days

- Date: 2026-12-02
- Status: **executed 2026-12-02** (commit `0ef2359` for the code change;
  infra/company changes applied live against the existing company, no new
  company needed). Written after the first real production run of the 3-day
  fan-out (2017 days 19–25), based on live telemetry from that run, not
  projection. See "Execution notes" at the end for what actually happened and
  what remains unverified until the company resumes.
- Audience: whoever executes the scale-up, and the user approving it
- Related: `docs/2026-11-30_parallel-solver-plan.md` (the 3-day design this
  extends), `pulumi-paperclip/src/aoc_runtime.py`, `operators/parallel.py`

## 0. Executive summary

Keep the controller and the database exactly as they are. Scale only the
dedicated AoC runtime fleet, from 3 Fargate tasks to 10, each still bound
1:1 to a durable per-day admission slot the way the 3-day design already
works. No change to the company-package scheduler/admission code is needed —
the day cap is already a runtime parameter, not a hardcoded constant. The
only code change is generalizing one operator helper (`pool_environments()`)
that still assumes exactly 3 worker environments.

| Component | Today | After this plan | Change? |
|---|---|---|---|
| Controller (`paperclip-service`) | 8 vCPU / 16 GB, 1 task | 8 vCPU / 16 GB, 1 task | **No** |
| Database (`paperclip-db`) | `db.t4g.medium` | `db.t4g.medium` | **No** |
| AoC runtime (`paperclip-aoc-runtime`) | 3 tasks × 2 vCPU / 8 GB | 10 tasks × 2 vCPU / 8 GB | **Yes — count only** |
| Worker SSH environments | 3 (`AoC worker 0..2`) | 10 (`AoC worker 0..9`) | **Yes** |
| `AOC_PARALLEL_DAYS` | 3 | 10 | **Yes (config)** |

## 1. Evidence this is the right shape of change

Pulled from CloudWatch over the first ~8 hours of real 3-day parallel
operation (2026-12-01 20:00 UTC – 2026-12-02 04:30 UTC) plus a live process
inspection on a runtime task mid-build:

- **Controller**: CPU 5–8% average, peaks ~22%. Memory 13–14% of 16 GB
  (~2.2 GB used). At cap=3 this runs at most 3×3=9 concurrent CTO/Gatherer/
  Solver run slots plus 1 Submitter slot (`operators/parallel.py:configure()`
  sets `maxConcurrentRuns = cap` for every role except Submitter, which stays
  at 1). Paperclip's own scaling research
  (`paperclip/doc/plans/2026-11-13-thousand-concurrent-agents.md`) found 50
  concurrent agents run at 0.37–0.5 event-loop utilization and 200 at ~0.73 —
  we are nowhere near that ceiling even before counting any Phase-1
  improvements already merged upstream.
- **Database**: CPU 13–25% average, peaks ~33%. Freeable memory steady
  ~2.3 GB. Write IOPS peaks ~27/s against 3000 provisioned. Disk queue depth
  ~0. 17.9 GB free of 20 GB allocated. None of this is agent-count-sensitive
  in the way runtime CPU is — Paperclip's own scaling doc found DB CPU was
  never the bottleneck even at 200 concurrent agents (1–2 of 8 vCPU).
- **Runtime tasks**: CPU average 8–32% but **peaks of 95–98% every 30-minute
  window**, consistently. Confirmed by direct process inspection
  (`ps aux` on a live task): a single `sbt`/`java` process pinned at ~108%
  CPU (`-XX:ActiveProcessorCount=2`, i.e. saturating its full 2-vCPU
  allocation) during `scalafmtCheckAll; scalafixAll; testOnly ...; runMain`.
  This is expected Scala/sbt compile behavior, not a bug or a leak — the
  process list showed exactly one scoped sbt server and one `opencode`
  process per active run, nothing orphaned, memory climbing only while real
  work was in flight (2.8 GB of 15 GB visible even with a build and an LLM
  session running concurrently).

Conclusion: **the runtime fleet is the only resource under real pressure**,
and it's CPU-bound per-task during compiles, not capacity-bound across the
fleet. Controller and DB have enormous headroom and are not the limiting
factor going from 3 to 10 concurrent days. This matches the user's own
instinct going into this plan.

## 2. Why the runtime fleet must scale 1:1, not just "bigger tasks"

The admission design (`skills/aoc-runtime/scripts/admission.py`) binds each
**occupied day** to one specific environment, not a shared pool:

```python
# Admission.reserve()
used = {r.get('environmentId') for r in rows.values() if r['phase'] != 'released'}
available = [env for env in environments if env not in used]
if environments and not available:
    raise Blocked('No unoccupied runtime environment')
```

and `ParallelController.__init__` enforces it structurally:

```python
if self.environments and (len(set(self.environments)) != len(self.environments)
        or len(self.environments) < cap):
    raise Blocked('Distinct task environments must cover the day cap')
```

This exists so two days never share one host's sbt boot dir/cache/CPU mid-build
(a day already pegs its 2 vCPU alone, per §1). **Raising `AOC_PARALLEL_DAYS`
without also raising the number of distinct worker environments/tasks does
nothing** — the scheduler will refuse to admit more days than it has
environments for. Scaling to 10 parallel days means 10 ECS tasks and 10
bound SSH environments, not 3 bigger tasks.

Per-task **size** is a separate, optional knob — see §3.3.

## 3. What changes

### 3.1 Infrastructure (`pulumi-paperclip`)

- `aoc_runtime_desired_count`: `3` → `10` (`pulumi config set aoc_runtime_desired_count 10`).
  Already a plain Pulumi config value read in `src/config.py:60-61` and passed
  straight to `aws.ecs.Service(desired_count=...)` in `src/aoc_runtime.py` —
  no code change needed, just a config value and `pulumi up`.
- `aoc_runtime_cpu` / `aoc_runtime_memory`: **keep at `2048`/`8192`** (the
  evidence in §1 shows this size handles real AoC builds without failing;
  see §3.3 for the optional alternative).
- Capacity check (already confirmed, not projected): Fargate on-demand vCPU
  quota in `eu-west-1` is 384; current usage across the whole cluster is
  ~14 vCPU (controller 8 + 3×2 runtime). At 10×2 vCPU the runtime fleet alone
  is 20 vCPU, total ~28 vCPU — comfortably inside quota with no increase
  request needed. The VPC has 2 subnets across 2 AZs, which is enough for
  Fargate to place 10 tasks without AZ capacity issues.
- No change to `network.py`/`security.py`/the EFS filesystem — it's one
  shared filesystem regardless of task count, already sized for this.

### 3.2 Operator tooling (`pcc-aoc-solver-scala/operators/parallel.py`)

`pool_environments()` hardcodes 3 in two places and must be generalized to a
`size` parameter:

```python
# current (operators/parallel.py:44-71)
def pool_environments(api,infra,company,base_environment,previous=None):
    ...
    if len(details)!=3 or any(t.get('lastStatus')!='RUNNING' or t.get('healthStatus')!='HEALTHY' for t in details):
        raise Blocked('Three healthy runtime tasks required before pool binding')
    ...
    for slot in range(3):
        if slot not in selected:selected[slot]=remaining.pop(0)
```

Change both `3`s to a `size` parameter (default can stay 3 for backward
compatibility with the existing 3-day test), and update the error message
accordingly. `operators/aoc.py`'s CLI wrapper around this action needs a
`--pool-size` (or reuse `--parallel-days`) flag threaded through. This is the
**only company-package code change** this plan requires — everything else
(`aoc_scheduler.py`, `admission.py`, `parallel_controller.py`,
`parallel.configure()`) already takes `cap`/`AOC_PARALLEL_DAYS` as a runtime
value, not a constant (confirmed: no other hardcoded `3` in the scheduler
path). Add/extend a unit test for `pool_environments()` at the new size
before relying on it live, following this repo's existing practice of a
failing-then-passing test pair for every behavior change.

### 3.3 Optional: bigger runtime tasks

Not recommended as part of this scale-up, but worth recording as a distinct,
independently-reversible lever since the user asked about size as well as
count: `aoc_runtime_cpu=4096`/`aoc_runtime_memory=16384` (a valid Fargate
pairing) would roughly double single-build wall-clock speed on CPU-bound
compiles, at 2× the Fargate vCPU cost for the fleet (10×4=40 vCPU instead of
20). Nothing in §1's evidence shows today's 2 vCPU causing failures or
timeouts — only that it's fully used during a build, which is expected and
fine. Treat this as a future "builds feel slow" lever, not a prerequisite for
10-way parallelism.

### 3.4 Company configuration

Once the fleet and worker environments exist, the existing operator path
handles the rest — no new mechanism:

```bash
python3 operators/aoc.py configure-parallel apply --company <company> \
  --project <project> \
  --worker-environments <10 environment ids> \
  --year <current year> --end-day 25 --parallel-days 10
```

`parallel.configure()` already sets every role's `maxConcurrentRuns` to the
passed `cap` (Submitter stays at 1 — see §4), writes `AOC_PARALLEL_DAYS`/
`AOC_ENVIRONMENTS` into each agent's env, and verifies the readback. This is
the same action already used for the 3-day run; it just hasn't been
exercised at a different cap.

## 4. What does *not* scale with the fleet (call out, don't change here)

Two things in the current design are intentionally serialized regardless of
how many days run in parallel, and raising the runtime fleet to 10 does not
remove them as the real pacing limit:

- **Submitter stays at a single global slot** (rate-limit/duplicate-POST
  safety, `operators/parallel.py:configure()` always sets Submitter's
  `maxConcurrentRuns=1`, by design). At 10-way parallel, up to 10 days'
  submissions queue through one slot. For the backfill/compare-only days this
  session is actually running, each submission is fast (no real POST, just a
  site-answer comparison), so this is unlikely to bind in practice — but if
  real POST-and-wait submissions become common, this is the first thing to
  watch, not runtime fleet size.
- **Integration is a single global merge lock running a full-project
  rebuild** (`integrator.py`). As more days finish concurrently, larger
  batches queue for one integrator pass, and the full-suite rebuild
  (`testOnly *` across every already-merged day, §5 of
  `docs/2026-11-30_parallel-solver-plan.md`) gets slower as the repo grows
  regardless of fleet size, since it's a single serialized compile, not a
  parallel one.

Neither is an infrastructure sizing problem, so neither is in scope for this
plan — recorded here so a future "why isn't 10-way parallel actually 3.3×
faster" question isn't mistaken for an infra shortfall.

## 5. Rollout sequence

1. **Pulumi**: `pulumi config set aoc_runtime_desired_count 10`, `pulumi
   preview`, `pulumi up`. Wait for `ECS rolloutState == COMPLETED` (same
   pattern already used in this session for the 3-task rollout).
2. **Quiesce** the company first (pause all 4 agents, disable the routine
   trigger, wait for live runs to drain) — same safe sequence used for every
   redeploy this session (`operators/company.py:quiesce()`).
3. **Generalize and run** `pool_environments()` at size 10 against the 10
   new healthy tasks, producing 10 `AoC worker N` SSH environments pinned to
   each task's private IP (same mechanism as the existing 3).
4. **`configure-parallel apply --parallel-days 10 --worker-environments
   <10 ids>`** against the active project.
5. **Probe → qualify → activate**, the same proven recipe used after every
   change this session (pause CTO, probe, assemble qualification doc from
   the probe's output plus the current image digest/host-key evidence, pause
   CTO again, activate).
6. **Watch the first few ticks closely** — not because the scheduler logic
   changes, but because 10 freshly-created worker environments are new
   binding surface area (host/IP pinning, SSH probes) that hasn't been
   exercised at this size yet. Confirm: exactly 10 occupied admission slots
   max, each pinned to a distinct environment; no day ever waits on "No
   unoccupied runtime environment" while slots are actually free; CloudWatch
   per-task CPU/memory profile looks like §1's single-task numbers repeated
   10×, not something qualitatively different.

## 6. Rollback

Fully reversible, nothing destructive:

- `configure-parallel apply --parallel-days 3 --worker-environments <3 of
  the original ids>` to shrink the cap back down (in-flight days beyond the
  new cap simply keep their slots until they finish or get released, per
  the existing "blocked/integrating days retain their slots" rule).
- `pulumi config set aoc_runtime_desired_count 3`, `pulumi up` to scale the
  Fargate service back down.
- No database or controller changes were made, so there is nothing to revert
  there.

## 7. Verification checklist

- [x] `aws ecs describe-services` shows 10/10 tasks `RUNNING`/`HEALTHY` for
      `paperclip-aoc-runtime`.
- [x] 10 distinct `AoC worker N` environments exist, each probing
      successfully (`POST /environments/{id}/probe`) to a distinct task's
      private IP.
- [x] `configure-parallel apply` readback shows `parallelDays == 10` on every
      agent's metadata, `maxConcurrentRuns == 10` for CTO/Gatherer/Solver and
      `== 1` for Submitter (by design), and both selection routines bound to
      the active project.
- [ ] A full day cycle (gather → solve → submit → integrate) completes
      successfully at cap=10 before declaring this done — not just that 10
      days get admitted. **Not yet done**: the company is still paused by
      design (see Execution notes step 8). The one blocker that would have
      prevented this on resume — the Solver's missing `OPENROUTER_API_KEY`
      binding — is now fixed and confirmed via a passing `aoc.py bind
      verify`; this item just needs an actual resume to exercise.
- [ ] CloudWatch: controller stays comfortably under the thresholds in §1
      (no reason to expect otherwise, but confirm); runtime per-task profile
      matches §1, not worse; DB stays flat. **Not yet meaningful** — nothing
      is running against the scaled fleet yet; all 10 tasks are idle.
- [x] `pool_environments()` has a passing unit test at a non-default size
      before being relied on live.

## 8. Execution notes

Executed against the existing company (`356ad4ca-5214-442b-979a-449276dccd13`)
rather than a fresh one — nothing about this plan required a new company, and
the company was already paused/quiesced from an earlier incident, which made
this the safest possible window (identical reasoning to the routine-split
deploy earlier the same day).

1. `operators/parallel.py::pool_environments()` generalized to a `size`
   parameter (default 3, unchanged); wired a new `pool` CLI action in
   `operators/aoc.py` (`--pool-size`, reusing `--environment` as the base SSH
   config to clone). Added `tests/test_pool_environments.py` (6 cases). Full
   suite green (207 tests) before touching any live infrastructure. Commit
   `0ef2359`.
2. `pulumi config set aoc_runtime_desired_count 10` against
   `rolandtritsch/paperclip/paperclip`; `pulumi preview` showed exactly one
   scoped diff (`~desiredCount` on the ECS service, 47 resources unchanged);
   `pulumi up` applied cleanly in under 10s.
3. Waited for the ECS rollout: 10/10 tasks `RUNNING`, then 10/10 `HEALTHY`
   (health checks took about a minute longer than the rollout itself to
   settle on the 7 new tasks).
4. Ran `aoc.py pool apply --pool-size 10` against one of the original three
   worker environments as the config template. It correctly retained the
   original 3 slots bound to their original tasks/environments (idempotent
   preservation, confirmed by the `previous` mapping derived from existing
   `aocWorker` environment metadata) and created 7 new `AoC worker N`
   environments for the 7 new tasks, each probing successfully.
5. Ran `aoc.py configure-parallel apply --parallel-days 10` with all 10
   worker environment ids. Readback confirmed: CTO/Gatherer/Solver at
   `maxConcurrentRuns=10`, Submitter unchanged at `1`, both "Day admission"
   and "Day reconciliation" routines (from the same day's earlier split)
   bound to the active project.
6. **Found and fixed**: the Problem Solver agent (replaced earlier the same
   day via `operators/replace_agent.py` to recover from a stuck `pausing`
   state) was missing its `OPENROUTER_API_KEY` secret binding.
   `operators/lifecycle.py::credentials()` only binds `AOC_PAPERCLIP_API_KEY`
   per agent; the other declared secrets (`GH_TOKEN`, `AOC_SESSION`,
   `OPENROUTER_API_KEY`) are normally only populated through the import
   flow's `--secrets-file` path, which neither `replace_agent.py` nor the
   routine-split deploy passed. The underlying `OPENROUTER_API_KEY` secret
   object still existed company-wide from the original import (just no
   longer referenced by the Solver's post-replacement env), so the fix was a
   direct, narrow live PATCH re-adding that existing `secret_ref` to the
   Solver's `adapterConfig.env` — no new secret material needed, no secrets
   file touched.
7. Re-running `aoc.py bind verify` to confirm the fix surfaced a second,
   unrelated regression: `operators/company.py::verify()` still hardcoded
   "exactly one routine" and a title check tied to the old single-routine
   names, missed when the routine split (this same day, commit `503e22a`)
   generalized every *other* routine-count check in the codebase. Fixed
   (commit `e605814`) to accept either the legacy single routine or the new
   admission/reconciliation pair; added `tests/test_sync_routine.py` cases
   for the two-routine `verify()` path (4 new tests, 211 total passing).
   `bind verify` now passes end-to-end against the live company.
8. Left the company paused and both routines' triggers disabled, matching
   how it was found — this plan changes capacity, worker binding, and
   credential wiring, not the decision to resume.
