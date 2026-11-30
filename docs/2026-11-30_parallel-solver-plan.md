# Parallel AoC solving with Paperclip — implementation plan (review draft)

- Date: 2026-11-30
- Status: **plan only — no runtime code, manifests, or infrastructure changed**
- Audience: a second model/harness asked to review this plan before implementation
- Intended destination: this file was requested for `docs/`; it is written there verbatim.
- Related evidence: `docs/2026-11-25_refactor-analysis.md`, `AGENTS.md`, `DESIGN.md`, `operators/OPERATIONS.md`

## 0. Executive summary

### Goal

Change the AoC solver company so that **days within one year can be solved in parallel**, with these hard rules:

1. Within a day, **part 1 is solved before part 2** (part 2's statement is locked until part 1 is accepted).
2. The **last day of a year waits** until every other day in that year is accepted. For 2015–2024 that is day 25; for 2025 that is day 12.
3. Initial parallelism is **at most 3 days in flight**, configurable.
4. The system must be **observable** (we can see what is running, what failed, and why) and **manageable** (we can reset state/agents and restart work safely).
5. The first field test is **2018 days 01–10**, after the current company finishes 2017; the test will likely be restarted several times.
6. Half of 2018 was already solved manually in the past, so the Submitter must retain the "already accepted on the site → look up the accepted answer and compare only, never POST again" behavior.

### Chosen direction

Follow **Alternative 1: Paperclip-native fan-out**, with:

- one CTO as the only scheduler/owner,
- a deterministic scheduler module enforcing the configurable cap,
- Paperclip `git_worktree` execution workspaces (not script-owned checkouts),
- per-day leases/fencing using the existing `FileLeaseStore`,
- a serialized Submitter and a serialized integrator/merge queue,
- new operator `status` and `reset-test` tooling,
- a fresh company generation (archive old; import new),
- larger controller/DB and 3 runtime Fargate tasks.

### Why this is a plan, not code

The current package is a single-authorization, single-lock, `main`-branch-only pipeline. Parallelism touches almost every invariant: selection, checkout, publication, progress writes, submission, site reconciliation, and deployment. The repository's own lessons (`AGENTS.md`) warn that incremental patches to this shape have repeatedly produced stale-workspace and generation-drift bugs. The user explicitly allowed archiving the company and deploying a new one, so this plan treats a clean generation boundary as the safer path.

---

## 1. How we arrived here: evidence and starting point

### 1.1 Repositories inspected

| Repository | Role |
|---|---|
| `pcc-aoc-solver-scala` | Company package: agents, routines, runtime scripts, operator tooling |
| `pulumi-paperclip` | AWS control plane: ECS Fargate controller, RDS, EFS, dedicated AoC SSH runtime |
| `scala3-aoc` | Solution repo (the user said `scala-aoc`, but the actual local/remote repo is `scala3-aoc`) |
| `paperclip` (adjacent local checkout) | Upstream application source; source of truth for concurrency/worktree behavior |
| Public Paperclip docs/issues/web | Operator patterns, known limitations, worktree experiences |

No files were modified during research.

### 1.2 Current solution-repo state

From `scala3-aoc`:

- `.aoc/progress.json` records accepted parts through **2017/10/2**.
- Latest relevant commit: `1505ede 2017 Day11: gather part 1`; `2017/problems/Day11Problem.txt` exists, but no `day11` source/test/input yet.
- 2015 and 2016 are complete; 2017 days 1–10 are complete; 2017 day 11+ and 2018+ are not.
- `.aoc/owner.json` binds the repo to a company generation:

```json
{
  "company": "<current company id>",
  "generation": "<current generation id>"
}
```

### 1.3 Current company state

From `pcc-aoc-solver-scala/.paperclip.yaml`:

- Four roles: `cto`, `problem-gatherer`, `problem-solver`, `problem-submitter`.
- All four use `runner: legacy`, `adapter.type: opencode_local`.
- All four have `heartbeat.enabled: false` and `maxConcurrentRuns: 1`.
- Routine `daily-selection`: `status: paused`, `concurrencyPolicy: coalesce_if_active`, `catchUpPolicy: skip_missed`, one disabled `schedule` trigger with cron `0 * * * *` UTC.
- Only CTO has `tasks:assign`.
- Solver model is `openrouter/deepseek/deepseek-v4-pro-0813` (from 2026-11-30); gatherer/submitter/CTO use DeepSeek Flash.

Historical docs still mention `0 6 * * *`; the checked-in manifest is hourly. Live state must be verified before any action.

### 1.4 Why the current pipeline is strictly serial

The serialization is enforced in code, not only by config:

| Constraint | Evidence |
|---|---|
| Only one active day authorization | `skills/aoc-runtime/scripts/workflow.py:50-69` raises `Blocked("Multiple active day authorizations; operator reconciliation required")` when more than one control task exists. |
| Only one next part selected | `skills/aoc-runtime/scripts/aoc_repair.py:25-86` `next_unsolved()` walks the whole calendar and returns the **first** unsolved part. |
| One runtime-wide mutation lock | `skills/aoc-runtime/scripts/common.py:138-153` `lock()` uses `flock` on `/workspaces/aoc/.mutation.lock`; `entry.py:62-68` holds it around every role's run. |
| One checkout shape only | `repository.py:16-28,34-60`: clone must be on `main`, must match live `origin/main`, and `commit()` pushes `HEAD:refs/heads/main`. |
| Progress writes go to `main` | `repository.py:165-167` `save_progress()` commits `.aoc/progress.json` to `main`. |
| Verification assumes clean `main` parity | `publication.py:96-115,144-164`: `verify()` requires `repo.clean()`, `repo.parity()`, `repo.assert_owner()`, then full-year `testOnly *; runMain`. |
| Leases exist but are unused | `aoc_state.py:104-139` `FileLeaseStore` was spike-tested but the live controller does not call it. |
| Finale has only partial handling | `common.py:131-132` `finale()` skips the Solver for day 25 part 2; there is no "wait for all other days in the year" gate. |

### 1.5 Existing safety mechanisms worth preserving

- Idempotent Paperclip issue creation via `digest(spec)` and `idempotencyKey` (`workflow.py:43-48`).
- Immutable stage result identity checks (`workflow.py:160-161`).
- Commit-bound receipts with owner generation (`publication.py`, `repository.py:97-105`).
- Site is the acceptance oracle; compare-only mode never re-POSTs (`stages.py:52-68,73-76`).
- Strict authenticated AoC parsing; transport-level POST is never blindly retried (`aoc_site.py`, `stages.py:97-118`).
- Operator recovery boundaries with explicit `planHash` approval (`operators/aoc.py`, `operators/OPERATIONS.md`).
- Quiesce/archive/activate lifecycle that disables triggers and waits for zero live runs (`operators/company.py`, `operators/lifecycle.py`).

---

## 2. Research findings

### 2.1 Paperclip concurrency model

Paperclip's concurrency is **per-agent**, not a global pool:

- `AGENT_DEFAULT_MAX_CONCURRENT_RUNS = 20` in `paperclip/packages/shared/src/constants.ts:86`.
- `server/src/services/heartbeat/timer-policy.ts:8-34`: value is clamped to `1–50`; forced to 1 for `paperclip_runner` providers `openai_dot`, `grok_bot`, `muse`.
- `server/src/services/heartbeat/run-slot-admission.ts:6-28`: counts `status=running` heartbeat runs for the same company+agent and throws `AgentRunSlotsFull` when the count reaches the limit.
- `server/src/services/heartbeat/queue.ts:2618-2647`: freed slots are filled by queued runs.
- `parseHeartbeatPolicy` also supports `maxDailyRuns` and `maxDailyCostCents`.
- Routines support `concurrencyPolicy` (`coalesce_if_active`, `skip_if_active`, `always_enqueue`) and `catchUpPolicy` (`skip_missed`, `enqueue_missed_with_cap`).
- Company/agent monthly budgets warn at 80% and hard-stop at 100%.

There is **no global agent-runner pool size** and no global concurrency key. Public issues #8804 and #14564 confirm this:

- #8804: `maxConcurrentRuns` "does not cap how many different agents can run simultaneously across the company"; proposed `companies.runtime.maxConcurrentAgents`, closed without shipped behavior.
- #14564: "Nothing above it aggregates"; operator workaround was `maxConcurrentRuns: 1` on all agents sharing a connection.
- Unmerged PR #5854 proposed `PAPERCLIP_MAX_GLOBAL_CONCURRENT_RUNS` with default 5.

Project-level `maxConcurrentTasks` exists in the DB schema (`packages/db/src/schema/execution_admissions.ts`) but the admission module explicitly says "nothing enforces the maximum" (`server/src/modules/execution-admission/index.ts:10-17`). Do not rely on it.

### 2.2 Scaling bottleneck

Local Paperclip doc `doc/plans/2026-11-13-thousand-concurrent-agents.md`:

- Phase 1 items 1a–1e and 1h merged; 1g done for run-log uploads; 1f and Phase 2 not started.
- Bottleneck is the **Node main thread**, not Postgres. Before Phase 1: 50 agents used 0.37–0.50 event-loop utilization; 150–200 saturated around 0.83–0.92. DB CPU was only 1–2 of ~8 vCPU.
- After Phase 1: 200 agents clean at 0.73 utilization; 400 unreliable at 0.99.
- Multiple server processes do not help yet: newest process starts all runs, per-agent start lock is in-process, live events are in-process, pools are per-process.
- Real hosted runs are lighter than synthetic stress: median 26 minutes, 0.69 events/s.

Conclusion: a bigger controller is the right first infrastructure move; a bigger DB is low-risk headroom but not the primary bottleneck.

### 2.3 Worktrees in Paperclip

Relevant code/docs:

- Issue fields: `executionWorkspaceId`, `executionWorkspacePreference`, `workspaceSelection`, `executionWorkspaceSettings` (`packages/shared/src/validators/issue.ts:856-864`).
- Preference values include `inherit`, `shared_workspace`, `isolated_workspace`, `operator_branch`, `reuse_existing`, `agent_default` (`issue.ts:159-166`).
- Strategy values: `project_primary`, `git_worktree`, `adapter_managed`, `cloud_sandbox` (`issue.ts:189-213`).
- Strategy fields: `baseRef`, `branchTemplate`, `existingBranch`, `worktreeParentDir`, `provisionCommand`, `runtimeProvisionCommand`, `teardownCommand` (`project.ts:12-41`).
- Instance flags: `enableIsolatedWorkspaces`, `remoteWorkspaceStorageEnabled`, `enableIsolatedWorkspacesByDefault` (`packages/shared/src/validators/instance.ts:46-48`).
- `enableWorktreeRunExecution` / `worktreeRunExecutionActivatedAt` is a **different feature**: running the Paperclip scheduler inside a preview worktree (`instance.ts:107-109`, `feature-catalog.ts:428-434`). Not needed here.
- Worktree realization happens before adapter execution in `server/src/services/heartbeat/workspace-preparation.ts:263,933,1003-1034`; there is no native-runner-only gate.
- `opencode_local` is remote-managed over SSH; commits made remotely are integrated back into the local worktree branch via `packages/adapter-utils/src/ssh.ts:1007-1125`.
- Paperclip does **not** auto-merge. Delivery assessment (`execution-workspaces.ts:429-438`) reports `merged_via_pr`, `merged_by_ancestry`, `unmerged`, `unknown`; unmerged/dirty worktrees are retained during cleanup.
- Default worktree path is `<repoRoot>/.paperclip/worktrees/<branchName>` or configured `worktreeParentDir` (`workspace-runtime.ts:3537-3541`).
- Worktrees share the same host filesystem/EFS; there is no per-run volume abstraction.

Public operator evidence:

- `paperclip.ing/solutions/coding-agents/`: "Turn on Isolated Workspaces and each task gets its own git worktree and branch"; "One owner per task, so two runs never take the same work"; "Nothing merges until a person approves it."
- `paperclip.ing/blog/claude-code-git-worktrees/`: one worktree per agent; common failures are port collisions, missing `.env`, disk growth; at five or more agents, tracking and cleanup become real problems.
- GitHub discussion #2556: worktrees created from random history points, unset project causing clobbering, `.paperclip/worktrees` polluting test discovery, 30 abandoned worktrees with no safe cleanup guidance.
- Orchestration guidance: "Parallel work only stays separate if the agents don't write to the same thing"; "Separate branches or worktrees move the collision to merge time, without removing it."

Implication: isolate files per day, pin the base ref, always set `projectId`, keep worktrees outside the repo root, and own merge/cleanup explicitly.

### 2.4 Known failure modes to design around

| Failure | Evidence | Mitigation in this plan |
|---|---|---|
| `coalesce_if_active` swallows triggers behind a stuck `in_progress`/`blocked` occurrence | #7926, #9348; our `AGENTS.md` records the same | Keep routine occurrences short; status tool detects stale occurrence; reset cancels it before retrigger |
| Heartbeat interval shorter than run duration causes queue storms | #6955 (130-minute heartbeat → 235 queued runs, 14× load) | Heartbeats stay disabled; specialist wakes are assignment/comment driven |
| Nested `paperclipai heartbeat run` can hang | #3722 | Agents must not invoke heartbeat from inside a run |
| Failed `git worktree add` leaves branch/directory residue | #18663 | Status reports partial worktrees; hard reset removes runtime-owned residue only |
| Stuck `pausing` on SSH agents | Our `AGENTS.md`, upstream #16346 | Quiesce waits for idle before pausing |
| Provider session reset may not actually reset the backend session | #14053 | Verify next run; hard reset may need to move provider session file aside |
| Agent self-cancel is board-only / 403 in some versions | #12411, #14361 | Operator tooling uses board credentials for cancel/clear-error |

### 2.5 Observability and manageability surfaces already available

Paperclip APIs/CLI:

- `GET /api/companies/{id}/live-runs`, `GET /api/companies/{id}/assigned-work-invariant`
- `GET /api/heartbeat-runs/{id}`, `/events`, `/log`, `/workspace-operations`
- `POST /api/heartbeat-runs/{id}/cancel`
- `POST /api/agents/{id}/clear-error`, `/runtime-state/reset-session`, `/wakeup`, `/pause`, `/resume`
- `POST /api/issues/{id}/retry`, plus recovery actions such as `recover-workspace`, `resume-workspace-finalization`, `confirm-run-stopped`, `reconstruct-workspace`
- `POST /api/heartbeat-runs/{id}/watchdog-decisions` with persisted `snooze` / `continue` / `dismissed_false_positive`
- CLI: `paperclipai run list|live|get|events|log|cancel`, `agent wake|pause|resume|clear-error|runtime-state:reset-session`
- Opt-in server metrics: `GET /api/instance/server-metrics`, enabled by `PAPERCLIP_SERVER_METRICS=true`; admin-only.

Our operator package already has:

- `operators/aoc.py` actions: `diagnose`, `package`, `deploy`, `replace`, `bind`, `tools`, `recover`, `bootstrap`, `own`, `install`, `credentials`, `environment`, `activate`, `archive`, `retire`, `probe`.
- `operators/company.py`: `inventory()`, `quiesce()`, `assert_quiet()`, `verify()`.
- `operators/lifecycle.py`: `archive()`, `activate()`, `credentials()`, `environment()`, `assert_previous_owner()`.
- `recover` scopes: `workspace`, `progress`, `runtime-efs`, `controller-efs`, `database`, `instance`.
- Destructive operations require an exact `planHash` approval.

Stdout visibility constraint from `AGENTS.md`: only

```json
{"type":"text","part":{"type":"text","text":"..."}}
```

becomes a posted Paperclip comment. Plain `print()` goes nowhere useful. Full JSON should go to the operator; short wrapped summaries can be posted to issues.

---

## 3. Questions asked, answers received, and decisions

| Question | User answer | Decision in this plan |
|---|---|---|
| Test isolation | "Option 2. Wait for current company to finish 2017, then pause/stop/archive it and deploy/import the new/next better aoc-solver." | Current company finishes 2017 serially; then quiesce/archive; new generation is deployed and used for the 2018 test. |
| Test restart | "Soft + hard reset (Recommended)" | Implement both `reset-test --scope soft` and `--scope hard`, with plan-hash approval for hard reset. |
| Cap config/enforcement | "Option 1 sounds good/right. But authority to enforce it might be daily-selection (not the CTO). Just wondering." | Keep one config value, enforced by deterministic CTO-invoked scheduler. Explain that `daily-selection` is a routine, not an agent; it only wakes the CTO. Rename to `parallel-selection` for clarity. |
| Submissions | "Option 1. Half of 2018 was already solved previously/manually and only needs back-filled. Submitter still needs already-submitted logic." | Keep Submitter at one global slot; preserve and exercise `mode: compare_only` / site lookup; never POST for already-accepted parts. |
| Worktree model | "Option 3. Also consider Paperclip projects per day; not sure if good or bad." | Use Paperclip `git_worktree` strategy. Recommend **per-year projects**, not per-day, because isolation is per issue and day-25 gating is per year. |
| Infra sizing | "Controller 8/16, DB t4g.small (Recommended)" | Controller Fargate 8 vCPU/16 GB; RDS `db.t4g.small`; runtime 2 vCPU/8 GB × 3 tasks; enable server metrics. |
| Verification | "Day suite + batch full-year (Recommended)" | Per-day tests on publish; one full-year `testOnly *` per merged batch. |

### 3.1 Clarification: "daily-selection" is not the authority

A Paperclip routine is a schedule/webhook/API trigger that creates an occurrence issue assigned to an agent. It has policies (`concurrencyPolicy`, `catchUpPolicy`) but no durable workflow state machine and no ability to inspect leases or site truth. The authority to enforce the cap must therefore be deterministic code running in the CTO's occurrence, which:

1. reads all eligible days from repo + site + progress,
2. checks active leases and active control issues,
3. authorizes at most `AOC_PARALLEL_DAYS` new day controls,
4. completes the occurrence immediately.

The routine remains the wake mechanism; the scheduler module is the authority. Renaming it to `parallel-selection` avoids confusion.

---

## 4. Alternatives considered

### Alternative 1 — Paperclip-native fan-out with worktrees (chosen)

Keep one company and four roles. The CTO scheduler creates multiple day-control issues; each day control runs gather → solve → submit sequentially for part 1 then part 2. Gatherer/Solver slots scale to 3; Submitter stays at 1. Worktrees are realized by Paperclip; a serialized integrator merges day branches into `main`.

**Pros**

- Uses Paperclip's native assignment wakeups, run logs, budgets, and issue state.
- One company identity; one CTO owner of selection.
- Existing scripts and receipts can be adapted incrementally.
- Fits the user's preference and allows clean operator tooling.

**Cons**

- CTO must fan out without waiting for all stage results; current `Controller.run()` blocks.
- Paperclip worktree execution is experimental and does not auto-merge.
- Our scripts currently bypass Paperclip workspaces, so `Repository.prepare()` needs real changes.
- Routine occurrence lifecycle must be changed to avoid coalescing traps.

### Alternative 2 — Deterministic external scheduler / worker pool

Move all concurrency policy into a small Python supervisor (inside a CTO task or a separate service): queue of days, N-slot semaphore, merge queue, leases, day-25 gate, submit pacing. Agents become dumb executors.

**Pros**

- All concurrency logic in one unit-testable module.
- Does not depend on multiple CTO control issues.

**Cons**

- Effectively a second scheduler, which the repository's lessons explicitly warn against.
- More crash/restart recovery code.
- Still needs Paperclip API credentials and still needs worktree management.

**Absorbed into chosen plan:** the deterministic scheduler module (`aoc_scheduler.py`) lives inside the CTO rather than as a competing service.

### Alternative 3 — Replace with worker companies / per-day agents

Archive the old company; deploy a planner/integrator company plus N worker companies, each with its own roles, secrets, and branch namespace.

**Pros**

- Clean failure isolation; scale by adding workers.
- No need to retrofit single-authorization controller.

**Cons**

- Much larger operational surface: many secrets, bindings, instructions, skills, environments, API keys.
- Cross-company coordination through repo/site state.
- More ECS/SSH targets and more generation flips.

**Decision:** rejected for the first test; retain as a future scaling path if 3 days proves insufficient.

### Sub-decisions

| Sub-decision | Alternatives | Decision | Rationale |
|---|---|---|---|
| Cap configuration | operator config + CTO enforcement / Paperclip-only / both independent | One config value (`AOC_PARALLEL_DAYS=3`), CTO-enforced; agent slots derived at deploy | Avoid two sources of truth; Paperclip has no global cap |
| Submitter concurrency | serialized / compare-only test / parallel | Serialized globally | AoC rate limits and duplicate-POST risk; compare-only remains a mode, not a separate policy |
| Worktree integration | pushed branches + serial merge / local cherry-pick / Paperclip `git_worktree` | Paperclip `git_worktree` | User choice; aligns with Paperclip-native fan-out |
| Project granularity | per day / per year / single repo project | Per year, starting with 2018 for the test | Isolation is per issue; day-25 gate is per year; avoids 262 projects |
| Verification | full-year per publish / day + batch full-year / full-year per branch | Day suite per publish + one full-year per batch | Avoids 3× sbt cost while retaining a full-year gate |

---

## 5. Target architecture

### 5.1 Components

| Component | Owner | Responsibility |
|---|---|---|
| `parallel-selection` routine | Paperclip | Periodic wake of CTO; short occurrence; no workflow state |
| `aoc_scheduler.py` | CTO-invoked deterministic module | Compute eligible days, enforce cap, create day-control issues, complete occurrence |
| Day-control issue | CTO | Own one day's part 1 → part 2 pipeline and stage continuations |
| Stage issues | Gatherer/Solver/Submitter | Mechanical work under one day control |
| Integrator | CTO, single slot | Merge finished day branches into `main`, write progress, trigger cleanup |
| `aoc_status.py` / operator `aoc status` | Operator | Read-only JSON snapshot |
| `aoc_reset.py` / operator `aoc reset-test` | Operator | Soft/hard reset with approval |
| `FileLeaseStore` + fence tokens | Runtime scripts | Prevent two workers owning the same part/day |
| Paperclip project + `git_worktree` | Paperclip | Realize isolated worktrees/branches per issue |

### 5.2 Configuration

Single source of truth in operator/Pulumi config:

```text
AOC_PARALLEL_DAYS = 3
AOC_TEST_YEARS = 2018
AOC_TEST_DAYS = 1..10
AOC_BASE_REF = <pinned commit after owner flip>
```

Derived during company deployment:

| Agent | `maxConcurrentRuns` | Reason |
|---|---:|---|
| CTO | 2 | One scheduler occurrence plus one day continuation; tunable |
| Problem Gatherer | 3 | One per in-flight day |
| Problem Solver | 3 | One per in-flight day |
| Problem Submitter | 1 | Global serialization/rate-limit guard |

Heartbeats remain disabled for all agents. No nested heartbeat invocation.

### 5.3 Day eligibility algorithm

For each candidate day in the configured window:

1. Load `.aoc/progress.json` from the pinned base ref / current `main`.
2. Query the authenticated AoC page for the day.
3. For each part:
   - If accepted receipt exists: mark `ACCEPTED`, skip.
   - Else if site says accepted:
     - if code exists and verifies: `RECONCILE`;
     - else: `BACKFILL_COMPARE_ONLY`.
   - Else: `SOLVE_AND_SUBMIT` (part 2 only if part 1 accepted).
4. Apply last-day gate: if `day == days(year)`, require every other day in that year to be accepted.
5. Apply lease check: skip days with a live, unexpired lease.
6. Apply cap: return at most `AOC_PARALLEL_DAYS` days.

State labels shown in status:

```text
QUEUED
LEASED
GATHERING
SOLVING
PUBLISHED
SUBMITTING
ACCEPTED
REJECTED
BLOCKED
COMPARE_ONLY
RECONCILE
```

### 5.4 One scheduler tick

1. Schedule trigger wakes CTO with `parallel-selection` issue.
2. CTO calls `aoc_scheduler.select()`.
3. Scheduler returns up to 3 day specs, each with:
   - year/day/part,
   - mode (`solve_submit`, `compare_only`, `reconcile`),
   - lease owner/fence,
   - branch name,
   - project ID,
   - base ref.
4. For each spec, CTO creates a day-control issue with `status: backlog`, `idempotencyKey: digest(spec)`, `projectId`, and isolated-workspace settings.
5. CTO writes a decision document and **finishes the occurrence immediately**.
6. Each day control continues independently when specialist result comments arrive.

### 5.5 One day-control lifecycle

```text
part1:
  gather → solve/publish → submit/compare → progress entry
part2:
  gather → solve/publish (skipped for finale) → submit/finale-or-compare → progress entry
integrate:
  branch verified → merge queue → main progress write → worktree cleanup
```

For finale days, the Solver is skipped as today (`workflow.py:153-154`), and the Submitter uses the site's hidden-only form (`stages.py:83-91`). The day-25 gate prevents starting the finale day early.

---

## 6. Concrete code changes

### 6.1 Company package (`pcc-aoc-solver-scala`)

| File | Change |
|---|---|
| `.paperclip.yaml` | Rename routine to `parallel-selection`; update description; add `AOC_PARALLEL_DAYS`, `AOC_TEST_YEARS`, `AOC_TEST_DAYS`, `AOC_BASE_REF`; set derived `maxConcurrentRuns`. |
| `COMPANY.md` | Update goal/description from "one day per selection" to bounded parallel days; retain no-Reviewer policy. |
| `tasks/parallel-selection/TASK.md` | New scheduler contract; archive/replace `daily-selection/TASK.md`. |
| `DESIGN.md`, `README.md`, `AGENTS.md` | Update authority model, concurrency, worktree, and operations notes; remove stale 06:00 statements. |
| `skills/aoc-runtime/scripts/aoc_scheduler.py` | New module: eligibility, cap, lease acquisition, issue specs. |
| `workflow.py` | Split scheduler occurrence from day continuation; allow multiple active day controls; add integrator path; keep result identity checks. |
| `aoc_repair.py` | Add `eligible_days()` / batch reconciliation; preserve `next_unsolved()` for compatibility/tests. |
| `common.py` | Remove global `.mutation.lock`; add per-run root helpers; per-run sbt/cache paths. |
| `entry.py` | Derive workspace root per task; use worktree path supplied by Paperclip; remove global lock; keep publish identity checks. |
| `repository.py` | Stop requiring `main` parity; operate on assigned worktree branch; `assert_owner()` from pinned base ref; push only to branch. |
| `publication.py` | Day-suite cache per worktree; batch full-year gate via integrator; preserve receipt shape. |
| `stages.py` | Preserve compare-only; add submit queue/fence enforcement; no blind POST retry. |
| `aoc_state.py` | Activate `FileLeaseStore` with fence tokens in scheduler and effect paths. |
| `api.py` | Helpers for issue workspace settings, run cancellation, error clearing, watchdog decisions, metrics. |
| `operators/aoc.py` | Add `status`, `explain`, `reset-test` actions. |
| `operators/company.py` | Extend `inventory()` with leases/worktrees/progress; keep `quiesce`/`assert_quiet`. |
| `operators/lifecycle.py` | New-generation rebind/qualification unchanged; add owner-flip verification. |
| `operators/reset.py` | New soft/hard reset implementation with `planHash`. |
| `operators/status.py` | New read-only snapshot builder. |
| `operators/skills/aoc-status/SKILL.md`, `aoc-reset-test/SKILL.md` | Operator runbooks. |
| `tests/` | New/updated unit tests for scheduler, leases, compare-only batch, worktree base, reset, status. |

### 6.2 Infrastructure (`pulumi-paperclip`)

| File | Change |
|---|---|
| `src/config.py` | Add configurable runtime CPU/memory; keep `aoc_runtime_desired_count`; read new sizes from stack config. |
| `src/compute.py` | Add `PAPERCLIP_SERVER_METRICS=true` to controller env. |
| `src/aoc_runtime.py` | Use configurable CPU/memory; keep 2/8 default; document 3-task test. |
| `Pulumi.paperclip.yaml.example` | Document new keys and sizes. |
| `README.md`, `AGENTS.md` | Update sizing/rollout notes; emphasize EFS persistence across replacements. |

### 6.3 Runtime image

- Per-run `SBT_GLOBAL_SERVER_DIR=/tmp/aoc-sbt-<task-id>`.
- Per-run Coursier/Ivy homes, or at least per-runtime-task isolation, to avoid shared-cache `AccessDeniedException` documented in `common.py:84-102`.
- No global `/workspaces/aoc/.mutation.lock`.

---

## 7. Paperclip project/worktree setup

### 7.1 Instance settings

```http
PATCH /api/instance/settings/experimental
{"enableIsolatedWorkspaces": true}
```

Do **not** enable `enableWorktreeRunExecution`; it controls running the scheduler itself inside a preview worktree.

### 7.2 Project policy

Create one project per year, starting with `2018`, using the repo `rolandtritsch/scala3-aoc`:

```jsonc
{
  "workspaceStrategy": {
    "type": "git_worktree",
    "baseRef": "<pinned commit>",
    "branchTemplate": "aoc/{generation}/{year}/day{day}",
    "worktreeParentDir": "/workspaces/aoc/paperclip-worktrees",
    "teardownCommand": "..."
  }
}
```

Exact field names from upstream validators: `baseRef`, `branchTemplate`, `existingBranch`, `worktreeParentDir`, `provisionCommand`, `runtimeProvisionCommand`, `teardownCommand` (`packages/shared/src/validators/project.ts:12-41`). Verify the placeholder syntax supported by the deployed Paperclip version before relying on the template.

### 7.3 Issue settings

Every day-control and stage issue must include:

```jsonc
{
  "projectId": "<year project id>",
  "executionWorkspacePreference": "isolated_workspace",
  "executionWorkspaceSettings": {
    "workspaceStrategy": {
      "type": "git_worktree",
      "baseRef": "<pinned commit>",
      "branchTemplate": "aoc/{generation}/{year}/day{day}"
    }
  }
}
```

Setting `projectId` is mandatory. Public issue #2556 shows agents clobbering each other when the project is unset.

### 7.4 Why per-year, not per-day projects

- Worktree isolation is per issue, not per project.
- Per-day projects would create 262 projects, duplicated policies, and noisy UI.
- The day-25 gate is naturally per year.
- A future 2018 test can be scoped by year project plus day range.

### 7.5 Merge/cleanup

Paperclip does not auto-merge. The integrator must:

1. fetch each completed day branch,
2. verify receipt identity and owner generation,
3. run the day suite and batch full-year gate,
4. merge sequentially into `main`,
5. write `.aoc/progress.json` once for the batch,
6. push `main`,
7. mark worktrees eligible for Paperclip cleanup.

Unmerged or dirty worktrees are retained by Paperclip; `aoc status` must list them, and hard reset may remove only runtime-owned branches after approval.

---

## 8. Observability design

### 8.1 `aoc status` output shape

```jsonc
{
  "schema": 1,
  "at": "...",
  "company": {"id": "...", "status": "active", "generation": "..."},
  "owner": {"company": "...", "generation": "...", "verified": true},
  "release": {"packageHash": "...", "imageDigest": "...", "rollout": "COMPLETED"},
  "config": {
    "parallelDays": 3,
    "activeDays": 2,
    "testYears": [2018],
    "testDays": [1,2,3,4,5,6,7,8,9,10],
    "baseRef": "..."
  },
  "trigger": {"status": "active", "enabled": true, "cron": "0 * * * *", "staleOccurrence": false},
  "agents": [
    {"name": "CTO", "status": "idle", "maxConcurrentRuns": 2, "liveRuns": 0},
    {"name": "Problem Solver", "status": "running", "maxConcurrentRuns": 3, "liveRuns": 2}
  ],
  "days": [
    {
      "year": 2018,
      "day": 3,
      "part": 1,
      "state": "SOLVING",
      "mode": "BACKFILL_COMPARE_ONLY",
      "lease": {"owner": "...", "fenceToken": 4, "expiresAt": "..."},
      "worktree": {"path": "...", "branch": "aoc/<gen>/2018/day03", "baseRef": "..."},
      "issues": {"control": "...", "solve": "..."},
      "runs": {"solve": "..."},
      "lastError": null,
      "siteObservedAt": "...",
      "receiptCommit": null
    }
  ],
  "submitQueue": {"depth": 1, "rateLimited": false},
  "anomalies": {
    "staleFences": [],
    "unmergedWorktrees": [],
    "stuckRuns": [],
    "stuckOccurrences": []
  },
  "serverMetrics": {"eventLoopUtilization": 0.42, "statementsPerSecond": 1800}
}
```

### 8.2 `aoc explain <day|issue|run>`

Returns:

- current state doc,
- lease/fence history,
- relevant Paperclip issue documents,
- last run status/events/log tail,
- site observation,
- receipt/commit identity,
- one-line probable cause.

### 8.3 Observability sources

- Paperclip: `/companies/{id}/live-runs`, `/issues/{id}`, `/issues/{id}/live-runs`, `/heartbeat-runs/{id}`, `/events`, `/log`, `/assigned-work-invariant`, `/instance/server-metrics`.
- Repo: `.aoc/progress.json`, `.aoc/owner.json`, worktree refs.
- Runtime: lease files, publication/submission journals.
- Site: authenticated page evidence with `observedAt`.

### 8.4 Visibility into Paperclip

Full JSON goes to the operator console. If a summary must appear in an issue, post only:

```json
{"type":"text","part":{"type":"text","text":"AoC status: 2/3 days in flight; no anomalies"}}
```

---

## 9. Manageability and reset design

### 9.1 `reset-test --scope soft`

Steps:

1. Disable the routine trigger and pause routine.
2. Detect stale occurrence issues; cancel them explicitly before any manual trigger.
3. Cancel live runs (`POST /api/heartbeat-runs/{id}/cancel`).
4. Cancel or retry open issues in the 2018 window with idempotency keys.
5. Clear agent errors (`POST /api/agents/{id}/clear-error`) only after diagnosis.
6. Reset sessions (`/runtime-state/reset-session`) and verify the next run actually uses a new provider session.
7. Release stale leases/fences.
8. Requeue eligible days.
9. Re-enable trigger only after `aoc status` shows expected state.

### 9.2 `reset-test --scope hard`

Includes soft steps, then:

1. Remove only runtime-owned 2018 day worktrees/branches.
2. Reset 2018 test branch/progress entries to the pinned base commit.
3. Quarantine (do not immediately delete) suspicious EFS run directories.
4. If the company generation is contaminated, archive it and import a fresh one; rebind all secrets.

Hard reset requires an explicit `planHash` approval using the existing operator pattern.

### 9.3 Safety rules

- Never pause a running SSH agent; wait for idle first (`operators/company.py:19-53`).
- Never hard-delete a company; archive it (`AGENTS.md`, upstream #7250).
- Never push from an ad-hoc ECS Exec session; it has no GitHub credentials.
- Never side-channel push to `main` while runs are active.
- Clearing an agent error does not fix the cause; diagnose first.
- Cancel is board-only in some versions; use operator credentials.
- Worktree cleanup only after verified merge or explicit hard-reset approval.

---

## 10. Infrastructure plan

| Setting | Current | Target |
|---|---|---|
| Controller task CPU/memory | 4 vCPU / 16 GB (live config) | 8 vCPU / 16 GB |
| RDS instance class | `db.t4g.micro` | `db.t4g.small` |
| Runtime task CPU/memory | 2 vCPU / 8 GB (hardcoded) | keep 2/8, make configurable |
| Runtime desired count | 1 | 3 |
| Server metrics | off | `PAPERCLIP_SERVER_METRICS=true` |
| Autoscaling | none | none initially; manual config |
| GPU | none | none needed |

Notes:

- Cloud Map service `runtime.aoc.paperclip.internal` uses `MULTIVALUE` DNS, so runs distribute across 3 tasks.
- EFS at `/workspaces` persists across task replacements; no local state may be assumed.
- Per-run roots under `/workspaces/aoc/runs/<task-id>`.
- No global sbt server directory; per-task/per-run cache isolation.
- Expect a few minutes for ECS rollout; poll `deployments[?status==PRIMARY].rolloutState` until `COMPLETED`.

---

## 11. 2018 test rollout

### Phase 0 — Finish and retire current company

1. Resume/activate the current company if needed.
2. Let it finish 2017 through day 25 part 2.
3. Verify `.aoc/progress.json` and authenticated site acceptance for all 2017 parts.
4. Disable routine trigger, wait for all agents idle, verify zero live runs.
5. Revoke standing keys and archive the company. Never delete.

### Phase 1 — Deploy the new generation

1. Update runtime image with scheduler/worktree/lease/status changes.
2. Publish immutable ECR digest; set `aoc_runtime_image`; run `pulumi up`; wait for rollout.
3. Apply infrastructure sizes and metrics.
4. Import the new company paused.
5. Rebind all company-scoped secrets, standing agent keys, environment, instructions, skills, routine, and `defaultEnvironmentId`.
6. Transfer repository ownership by updating `.aoc/owner.json` through a controlled operator run, not a side-channel push.
7. Qualify: probe, release hashes, template tests, Git push authorization, image digest, SSH host key, authenticated account.
8. Activate only after qualification readback passes.

### Phase 2 — Seed and run the test

1. Set `AOC_PARALLEL_DAYS=3`, year `2018`, days `1..10`.
2. Pin `AOC_BASE_REF` to the commit after the owner flip.
3. Verify status shows no more than 3 days in flight.
4. For each day:
   - normal days: solve and submit;
   - already-accepted days: backfill compare-only, no POST.
5. Record snapshots, merges, failures, and server metrics after each iteration.

### Phase 3 — Restart practice

1. Use soft reset for run/task-level failures.
2. Use hard reset with approved plan hash for contaminated code/progress.
3. Confirm `aoc status` and `aoc explain` identify the cause in each rehearsal.
4. Confirm zero live runs and clean worktree state before each restart.

### Success criteria

- 10 days accepted or backfilled in 2018.
- Never more than 3 days in flight.
- No duplicate POSTs; compare-only days verified against site answer.
- All Paperclip issues terminal; no stale routine occurrence.
- No unmerged worktrees left behind.
- `.aoc/progress.json` has valid receipts and owner generation.
- `aoc status` explains every anomaly; `aoc explain` identifies every failure.
- Server metrics show event-loop utilization below 0.6 under the test load.

---

## 12. Risks and mitigations

| Risk | Mitigation |
|---|---|
| CTO fan-out occurrence blocks and coalescing swallows later ticks | Occurrence finishes after creating controls; status detects stale occurrence; reset cancels it |
| Multiple CTO continuations race | Keep day controls independent; single scheduler; per-day leases; CTO slots at 2 initially |
| Paperclip worktree base drift (#2556) | Pin `baseRef`; set `projectId` on every issue; worktree parent outside repo |
| Worktree residue after failed add (#18663) | Status reports partial worktrees; hard reset removes runtime-owned residue |
| No auto-merge from Paperclip | Explicit integrator; cleanup only after merge |
| Our scripts bypass Paperclip workspaces | Rewrite `Repository.prepare()` to use realized worktree path |
| Direct pushes to `main` from parallel solvers | Push only to assigned day branch; integrator alone writes `main` |
| Progress write races | Integrator writes batch progress once under narrow merge lock |
| sbt/cache contention across 3 tasks | Per-run roots and per-task `SBT_GLOBAL_SERVER_DIR`/dependency homes |
| Compare-only POST duplication | Preserve `stages.py` compare-only logic and fence token |
| Site rate limiting | Serialized Submitter with backoff and no blind retry |
| Stuck SSH agent on pause | Quiesce waits for idle before pausing |
| Provider session reset ineffective | Verify next run; approved hard reset may move session aside |
| New generation secret rebind missed | Existing `credentials()`/`bind()`/`verify()` gates; qualification required |
| Cost growth | 3 runtime tasks, controller 8/16, DB small; monitor metrics; no autoscaling yet |

---

## 13. Implementation sequence

1. **P0 — Tests first**: extend unit tests to describe scheduler eligibility, cap, leases, compare-only backfill, and worktree branch ownership.
2. **P1 — Runtime scripts**: add `aoc_scheduler.py`; rework `workflow.py`, `aoc_repair.py`, `repository.py`, `entry.py`, `publication.py`, `stages.py`, `aoc_state.py`.
3. **P2 — Paperclip wiring**: project policy, instance settings, issue workspace settings, routine/task rename, agent slots/config.
4. **P3 — Operator tooling**: `status`, `explain`, `reset-test`, updated runbooks.
5. **P4 — Infrastructure**: Pulumi sizes, runtime desired count, metrics env, cache isolation.
6. **P5 — Package/deploy/qualify**: rebuild image, deploy digest, import new company paused, rebind, qualify, activate.
7. **P6 — 2018 test and restarts**: execute test, rehearse soft/hard reset, collect report.
8. **P7 — Review**: compare observed behavior against success criteria; adjust cap/config/tooling.

---

## 14. Definition of done

- Functional: 2018 days 1–10 accepted or compare-only backfilled; part ordering and last-day gate enforced.
- Concurrency: at most `AOC_PARALLEL_DAYS` in flight; Submitter global slot 1.
- Isolation: every solver works in its own Paperclip `git_worktree` from pinned base; no direct pushes to `main`.
- Durability: all receipts commit-bound with correct owner generation; progress written by integrator only.
- Observability: `aoc status` and `aoc explain` cover state, leases, worktrees, runs, errors, and metrics.
- Manageability: soft/hard reset tested; agents can be restarted without stuck `pausing`; routine occurrences can be cleared.
- Infrastructure: controller 8/16, DB `db.t4g.small`, 3 runtime tasks, metrics enabled, rollout completed.
- Safety: old company archived, never deleted; no side-channel pushes; no secrets in artifacts.

---

## 15. Open items for the reviewer

1. Is CTO `maxConcurrentRuns: 2` sufficient for 3 in-flight days, or should it be 3?
2. Is per-year project granularity preferred over a single repo project for our UI/ops?
3. Should `PAPERCLIP_SERVER_METRICS=true` be enabled permanently or only during the test?
4. What exact worktree-path variable does the deployed Paperclip build expose to legacy SSH runs? Verify against `workspace-preparation.ts` and the live API before coding.
5. Should the hard reset also rebind a fresh company generation by default, or only when generation drift is detected?
6. Should the batch full-year gate run before each merge or once after all 10 test days?

---

## 16. Source index

### Local files

- `pcc-aoc-solver-scala/.paperclip.yaml`
- `pcc-aoc-solver-scala/COMPANY.md`
- `pcc-aoc-solver-scala/AGENTS.md`
- `pcc-aoc-solver-scala/DESIGN.md`
- `pcc-aoc-solver-scala/tasks/daily-selection/TASK.md`
- `pcc-aoc-solver-scala/skills/aoc-runtime/scripts/{workflow.py,aoc_repair.py,common.py,entry.py,repository.py,publication.py,stages.py,aoc_state.py,api.py}`
- `pcc-aoc-solver-scala/operators/{aoc.py,company.py,lifecycle.py,OPERATIONS.md}`
- `pcc-aoc-solver-scala/docs/2026-11-25_refactor-analysis.md`
- `pulumi-paperclip/src/{config.py,compute.py,aoc_runtime.py}`
- `scala3-aoc/.aoc/{progress.json,owner.json}`, `scala3-aoc/AGENTS.md`, `scala3-aoc/.github/workflows/ci.yml`
- `paperclip/packages/shared/src/{constants.ts,validators/issue.ts,validators/project.ts,validators/instance.ts,feature-catalog.ts}`
- `paperclip/server/src/services/heartbeat/{timer-policy.ts,run-slot-admission.ts,queue.ts,queued-run-dispatch-order.ts}`
- `paperclip/server/src/services/{execution-workspace-policy.ts,workspace-runtime.ts,execution-workspaces.ts,budgets.ts,recovery/service.ts}`
- `paperclip/server/src/services/heartbeat/workspace-preparation.ts`
- `paperclip/packages/adapter-utils/src/ssh.ts`
- `paperclip/doc/plans/2026-11-13-thousand-concurrent-agents.md`
- `paperclip/doc/worktrees.md`, `paperclip/doc/experimental/issue-worktree-support.md`, `paperclip/doc/observability.md`, `paperclip/doc/RUNNER-INTEGRATION-PLAYBOOK.md`

### Public sources

- https://paperclip.ing/solutions/coding-agents/
- https://paperclip.ing/blog/claude-code-git-worktrees/
- https://paperclip.ing/blog/ai-agent-orchestration-patterns/
- https://github.com/paperclipai/paperclip/discussions/2556
- https://github.com/paperclipai/paperclip/issues/8804
- https://github.com/paperclipai/paperclip/issues/14564
- https://github.com/paperclipai/paperclip/issues/7926
- https://github.com/paperclipai/paperclip/issues/9348
- https://github.com/paperclipai/paperclip/issues/6955
- https://github.com/paperclipai/paperclip/issues/3722
- https://github.com/paperclipai/paperclip/issues/18663
- https://github.com/paperclipai/paperclip/pull/5854 (unmerged global-cap proposal)

---

## 17. Final note for the second model

This plan deliberately favors **one scheduler, bounded parallelism, explicit worktree ownership, explicit merge ownership, and operator-visible state** over maximum throughput. The most likely implementation traps are:

1. leaving the global mutation lock in place,
2. letting stage issues inherit the shared workspace instead of an isolated worktree,
3. allowing any solver to push to `main`,
4. keeping the routine occurrence open until all stages finish,
5. forgetting to rebind company-scoped secrets after the generation flip.

If those five are handled, the rest is mostly mechanical extension of the existing receipt/lease/status machinery.

---

## Appendix: Independent Verification Findings (2026-11-30 review)

- Date: 2026-11-30
- Status: review of the plan above; no runtime code, manifests, or infrastructure changed
- Method: three independent read-only agents fact-checked this plan's claims against the live sources it cites (`paperclip/`, this repo, `pulumi-paperclip/`); a fourth verified the cited public GitHub issue numbers against `github.com/paperclipai/paperclip`

### A.1 Verified — what this plan got right

- Paperclip concurrency claims (§2.1) are all confirmed against source: `AGENT_DEFAULT_MAX_CONCURRENT_RUNS = 20` (`constants.ts:86`), clamp/forced-to-1 logic (`timer-policy.ts`), `AgentRunSlotsFull` admission (`run-slot-admission.ts`), and the execution-admission module's own docstring confirming "nothing enforces the maximum" for project-level `maxConcurrentTasks`. There genuinely is no global cross-agent concurrency cap in Paperclip — this plan's choice to enforce the `AOC_PARALLEL_DAYS` cap in a CTO-owned deterministic module, rather than relying on Paperclip, is correct given that fact.
- `enableIsolatedWorkspaces` vs. `enableWorktreeRunExecution` (§2.3) are correctly distinguished as different features (`feature-catalog.ts`) — a subtle distinction that would be easy to get wrong and matters for §7.1.
- Paperclip does not auto-merge (`execution-workspaces.ts`: `merged_via_pr` / `merged_by_ancestry` / `unmerged` / `unknown`) — confirmed. The explicit integrator design (§5.1, §7.5) is necessary, not optional.
- Every claim about the *current* serial pcc-aoc-solver-scala code (§1.4) is confirmed exactly as stated, including: the single-control-task `Blocked` check (`workflow.py:56-57`), first-unsolved-only selection (`aoc_repair.py` `next_unsolved()`), the global host-wide `flock` (`common.py` `lock()`, `entry.py:68`), main-only checkout/push (`repository.py`), the dead/unused `FileLeaseStore` (`aoc_state.py`), compare-only submit logic (`stages.py`), no-blind-POST-retry (`aoc_site.py`), and the exact `.paperclip.yaml` state described (4 roles, models, paused routine, and the stale `0 6 * * *` docs vs. the live hourly cron — this plan's own observation about live-state drift is itself confirmed accurate).
- All infrastructure claims (§10) are confirmed: controller 4→8 vCPU is a small, localized config+wiring change (`Pulumi.paperclip.yaml`, `config.py`, `compute.py`); RDS micro→small likewise; runtime 2 vCPU/8 GB is genuinely **hardcoded** today (`aoc_runtime.py`), not config-driven; desired count 1→3 is a one-line config default change; `PAPERCLIP_SERVER_METRICS` is genuinely absent today; Cloud Map `MULTIVALUE` DNS is confirmed; EFS persistence across task replacement is confirmed and already documented in `pulumi-paperclip`'s own `AGENTS.md`.
- `docs/2026-11-25_refactor-analysis.md` is a consistent precursor to this plan; no contradictions found between the two.
- 11 of 12 cited public GitHub issue numbers are confirmed real and on-topic (see A.3).

### A.2 Gaps found — not currently in this plan

1. **CTO checkout collision.** `entry.py:66` derives a single `control-<generation>` workspace name for every CTO run, regardless of which day it is servicing. Once multiple day-control issues exist concurrently, every CTO continuation — the scheduler tick and every in-flight day continuation — shares one working directory/branch state. §6.1's file-change table does not mention this. It must be fixed (e.g., name the checkout per day/spec, not per generation) before fan-out can work at all; this belongs alongside the five traps already listed in §17.
2. **sbt-lock-safety argument depends on the lock this plan removes.** `common.py:84-102`'s orphan-sbt-server cleanup logic reasons explicitly from "the real mutation lock already serializes every sbt invocation host-wide." §6.1 removes that global lock but does not flag that this safety argument needs re-validation (or a replacement invariant) once 3 sbt processes can run concurrently on the same host/EFS.
3. **Existing tests assert today's serial invariants.** `test_workflow.py`, `test_aoc_repair.py`, `test_entry.py`, and `test_runtime.py` currently assert single-control-task behavior, first-match-only selection, and global-lock usage — all of which this plan makes false. §6.1's generic "`tests/`: New/updated unit tests" line doesn't call out that these four files need rewriting, not just additive new tests; otherwise CI can stay green on now-incorrect assumptions. **Flagged as a P0 prerequisite — not started as part of this review.**
4. **`existingBranch` is misattributed to `project.ts`.** §6.2/§7.1 imply it is a project-level workspace-strategy field; it is actually issue-level only (`issue.ts`, gated by `workspaceStrategy.type === "git_worktree"` and `isolated_workspace` mode). Minor, but would send an implementer looking in the wrong file.
5. **Workspace reuse policy is understated.** `workspace-preparation.ts` has real stateful freshness/reuse logic, not simply "realize a fresh worktree." The per-day leasing design (§5.1, §9) should explicitly account for Paperclip potentially reusing a stale prior worktree for the same branch/issue, not just fresh creation.
6. **The runtime shell/Docker layer is missing from the change table.** `runtime/entrypoint.sh` symlinks `.cache`/`.sbt`/`.ivy2` to **fixed, shared** EFS paths at container boot — identical for every task. §6.3's per-run cache isolation only lists Python script changes; the actual shared-path problem lives in `entrypoint.sh`/the Dockerfile, which §6.1/§6.2 don't list as files to change.
7. **SSH host-key generation race.** `entrypoint.sh` generates the SSH host key only if absent, with no lock. With `desired_count=3` and all tasks booting concurrently (first deploy or scale-out) against the same EFS, two tasks can race `ssh-keygen` on the same file.
8. **No per-task identity is wired in today.** The runtime container only receives `AOC_SSH_PUBLIC_KEY`; nothing injects an ECS task id. The per-task paths proposed in §6.2/§6.3 (`/tmp/aoc-sbt-<task-id>`, `/workspaces/aoc/runs/<task-id>`) have no actual identifier to key off yet — this needs either a new Pulumi-templated env var or a Fargate task-metadata-endpoint query, and isn't currently listed as an infra change.
9. **Cloud Map custom health check may be a no-op.** `health_check_custom_config` with `failure_threshold: 1` requires the task to actively report health via the Cloud Map API; nothing in `entrypoint.sh`/`launch.py` does this today. Worth confirming before relying on `MULTIVALUE` DNS to route around an unhealthy task among the 3.

### A.3 GitHub issue citation verification

Repo confirmed real: `github.com/paperclipai/paperclip` (public). 11 of 12 cited issue numbers check out; one is miscited.

| # | Status | Note |
|---|--------|------|
| #8804 | CONFIRMED | Proposes `companies.runtime.maxConcurrentAgents`; closed, no shipped behavior. |
| #14564 | CONFIRMED | "Nothing above it aggregates"; workaround `maxConcurrentRuns: 1` on shared-connection agents. |
| #5854 | CONFIRMED (partial) | PR real, closed, "add global concurrent Claude process cap" — concept confirmed; exact env var name/default=5 not independently verifiable from the fetched snippet. |
| #7926 | CONFIRMED | `coalesce_if_active` doesn't coalesce against a `blocked` open occurrence — matches claim. |
| #9348 | **MISMATCH** | Real issue, but about an agent stuck "running" after exit 0 — unrelated to the stuck-occurrence/coalesce topic it's cited for in §2.4. Wrong issue number attached to that claim. |
| #6955 | CONFIRMED | Exact figures match: 130-minute heartbeat → 235 queued runs → 14× load. |
| #3722 | CONFIRMED | Nested `paperclipai heartbeat run` hangs indefinitely. |
| #18663 | CONFIRMED | Failed `git worktree add` leaves partial state needing cleanup. |
| #16346 | CONFIRMED | SSH-environment agents stuck "pausing" indefinitely. |
| #14053 | CONFIRMED | Session reset doesn't reset ACP agents; next run resumes same provider session. |
| #12411 | CONFIRMED (loosely) | Real board-only-cancel auth bug, framed as an OpenAPI-doc mismatch rather than purely "self-cancel is board-only" — same bug class. |
| #14361 | CONFIRMED | "heartbeat-run cancel returns 403 to the run's own agent" — direct match. |

Blog/docs sources all confirmed verbatim: `paperclip.ing/solutions/coding-agents/`, `paperclip.ing/blog/claude-code-git-worktrees/`, and discussion #2556 ("Guidance for Git Worktrees?" — random history points, unset-project clobbering, test-discovery pollution, "30 of them now" cleanup problem).

**Action:** §2.4 should either find the correct issue number for the "stuck occurrence swallows triggers" claim (since #7926 alone may already fully cover it) or drop the second (#9348) citation, rather than leave a mismatched reference in a document other engineers will treat as evidence.

### A.4 The Ugly

This plan's own §17 lists five implementation traps; the verification passes above found *additional* traps of the same shape (CTO checkout collision, an invalidated lock-safety argument, shared `entrypoint.sh` caches, an SSH keygen race) — exactly the "incremental patches to this shape have repeatedly produced stale-workspace/generation-drift bugs" failure pattern this plan's own executive summary (§0) warns about. This suggests the "chosen direction" still underestimates how much of the **runtime image/shell layer**, not just the Python workflow package, needs rework before 3-way parallelism is safe. Separately, running a full-year `testOnly *; runMain` batch verification (`publication.py`) across 3 sbt processes against the same EFS-backed cache simultaneously is a contention risk this plan doesn't size — likely a performance problem rather than a correctness one, but untested.

### A.5 Three suggestions for improvement

1. **Add a "runtime image & shell script changes" row to §6.1/§6.3** — list `runtime/entrypoint.sh`, the Dockerfile, and `launch.py` changes needed for per-task cache isolation and lock-safe SSH host-key generation. These are prerequisites for 3-way parallelism and are currently invisible in this plan's own change table.
2. **Add a "mechanical collision survey" step before P1** (ahead of any scheduler/lease code): fix the CTO's per-day checkout naming in `entry.py`, re-validate (or redesign) the sbt-orphan-cleanup safety argument once the global lock is removed, and inventory which of the four existing test files need rewriting vs. net-new tests. (Flagged as a prerequisite only; not started as part of this review.)
3. **Add a "per-task identity" infra sub-task to Phase 1/§6.2**: inject an ECS task id (via a Fargate task-metadata-endpoint query in `entrypoint.sh`, or a Pulumi-templated env var), and make the cache/SSH-host-key bootstrap race-safe (flock around `ssh-keygen`, per-task-id cache dirs). Without this, "3 Fargate tasks" is infrastructure sizing without actual concurrency safety.
