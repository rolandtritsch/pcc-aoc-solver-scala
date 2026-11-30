# Parallel AoC solving with Paperclip — implementation plan

- Date: 2026-11-30 (revision 5 — implementation and runtime qualification)
- Status: **ready for P0 implementation; fan-out/deployment blocked on the proof gates below — no runtime code, manifests, or infrastructure changed**
- Audience: the implementer(s) who will execute P0–P7
- Review record: appendix A retains the independent verification; A.6 records the revision 2 dispositions; A.7 records this readiness review and its remaining proof gates.
- Execution authorization: the user authorized implementation and autonomous operation on 2026-11-30, extended completion through 2018 day 25, requested three concurrent eligible days, and requested no questions. Local/runtime proof results are recorded in `releases/2026-11-30_parallel-p0.json`; deployment and completion still require verified readback.
- Related evidence: `docs/2026-11-25_refactor-analysis.md`, `AGENTS.md`, `DESIGN.md`, `operators/OPERATIONS.md`

## 0. Executive summary

### Goal

Change the AoC solver company so that **days within one year can be solved in parallel**, with these hard rules:

1. Within a day, **part 1 is solved before part 2** (part 2's statement is locked until part 1 is accepted).
2. The **last day of a year waits** until every other day in that year is accepted. For 2015–2024 that is day 25; for 2025 that is day 12.
3. Maintain **3 days in flight whenever 3 are eligible**, configurable; fewer are permitted during the final-day barrier or when the remaining eligible work is smaller. Blocked/integrating days retain their slots until safely repaired or completed.
4. The system must be **observable** (we can see what is running, what failed, and why) and **manageable** (we can reset state/agents and restart work safely).
5. The initial field test is **2018 days 01–10**, followed by completion through **2018 day 25**, after settling the current published part and draining the old company; the test will likely be restarted several times.
6. Half of 2018 was already solved manually in the past, so the Submitter must retain the "already accepted on the site → look up the accepted answer and compare only, never POST again" behavior.

### Chosen direction

Follow **Alternative 1: Paperclip-native fan-out**, with:

- one CTO as the only scheduler/owner,
- a deterministic scheduler module enforcing the configurable cap,
- Paperclip `git_worktree` execution workspaces (not script-owned checkouts),
- durable per-day admission and fencing, replacing the process-local state in the existing `FileLeaseStore`,
- a serialized Submitter and a serialized integrator/merge queue,
- new operator `status` and `reset-test` tooling,
- a fresh company generation (archive old; import new),
- larger controller/DB and 3 runtime Fargate tasks.

### Why this is a plan, not code

The current package is a single-authorization, single-lock, `main`-branch-only pipeline. Parallelism touches almost every invariant: selection, checkout, publication, progress writes, submission, site reconciliation, and deployment. The repository's own lessons (`AGENTS.md`) warn that incremental patches to this shape have repeatedly produced stale-workspace and generation-drift bugs. The user explicitly allowed archiving the company and deploying a new one, so this plan treats a clean generation boundary as the safer path.

### Execution prerequisites (P0, not optional)

The independent review (appendix A) found that fan-out cannot be made safe by adding a scheduler and leases alone. These are the first implementation tasks, not work already completed. P0 produces the contracts and isolated proofs; P1 integrates them. Keep the existing serial runtime in place until the replacement passes the fan-out gates. §13 puts these tasks in P0, and §14 makes them part of "done":

1. **Dispatch by waking task, not `controls[0]`.** Today the controller refuses more than one active control and otherwise advances `controls[0]` (`workflow.py:52-60`). Fan-out cannot simply delete that guard: the first control may not be the one that woke the run. The continuation must select the control identified by `PAPERCLIP_TASK_ID`.
2. **One checkout per control issue, not per generation.** Every CTO run currently uses `checkouts/control-<generation>` (`entry.py:66`, `repository.py:20`). Under fan-out, concurrent CTO continuations share one working tree.
3. **A control that starts work.** Creating an issue in `backlog` does not wake its assignee (`issue-assignment-wakeup.ts:51`). A backlog day-control must be paired, in the same scheduler tick, with its first stage child; otherwise no day starts.
4. **One progress writer.** Day branches must not commit `.aoc/progress.json`; the integrator alone writes `main` progress once per batch. Otherwise three branches produce an unmergeable progress file (current `workflow.py:188-193` writes progress per part).
5. **Runtime shell isolation.** `runtime/entrypoint.sh` currently shares `.cache`/`.sbt`/`.ivy2` across every task and races `ssh-keygen` on first concurrent boot. Per-task identity, per-task caches, and a locked host-key bootstrap are prerequisites, not follow-ups.
6. **Retire the lock-dependent sbt cleanup.** `common.py:92-96` justifies `sbt shutdownall` by the global mutation lock. Once that lock is removed, cleanup must be scoped to the run's own `SBT_GLOBAL_SERVER_DIR`, or it can kill a concurrent build.
7. **Rewrite the tests that encode serial behavior** (`test_runtime.py` lock tests, `test_entry.py` lock-contention tests, `test_workflow.py` lock-release test) and add coverage for dispatch, backlog wake, single progress writer, workspace reuse, and the runtime bootstrap.
8. **Durable admission, not only file exclusion.** `FileLeaseStore` stores `_lease` in memory and holds `flock` for the process lifetime. New instances reset the fence to 1; `renew()` permits renewal after expiry. It cannot transfer scheduler ownership to a specialist after the scheduler exits. Replace this behavior with the persistent contract in §5.6.
9. **Prove the SSH workspace handoff before wiring fan-out.** An API workspace `cwd` is not proof of the remote SSH path. Each stage has a distinct issue/remote run directory but must consume the preceding stage's published branch tip. §7.3 defines the transport probe and fail-closed behavior.
10. **Protect irreversible effects and recovery.** Define the account-wide submission journal/cooldown (§5.7), integration crash recovery (§7.5), and non-destructive resets (§9) before enabling parallel work.

Until these ten are true, the plan's "3 days in flight" would be infrastructure sizing without concurrency safety.

---

## 1. How we arrived here: evidence and starting point

This section records the earlier research snapshot. Refresh it at the cutover gate (§15); local file inspection is not live company/cloud verification.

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
| Only one active day authorization | `skills/aoc-runtime/scripts/workflow.py:50-69` raises `Blocked("Multiple active day authorizations; operator reconciliation required")` when more than one control task exists, then advances `controls[0]`. |
| CTO checkout is per generation, not per control | `entry.py:66` names every CTO checkout `control-<generation>`; concurrent continuations would share one tree. |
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
- Issue strategy fields: `baseRef`, `branchTemplate`, `existingBranch`, `worktreeParentDir`, `provisionCommand`, `runtimeProvisionCommand`, `teardownCommand` (`issue.ts:189-213`). The project-level strategy schema exposes the same names **except** `existingBranch` (`project.ts:12-41`).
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

Implication: isolate files per day, pin the base ref, always set `projectId`, keep worktrees outside the repo root, and own merge/cleanup explicitly. **Workspace reuse is stateful, not always fresh.** `workspace-preparation.ts` implements reuse/freshness policies (`reuse_issue_workspace`, `reusableExistingExecutionWorkspace`, restore paths), and Paperclip sets `reuse_existing` on some retries. A retry can therefore land in a worktree that already contains the previous attempt's branch state. Every stage must verify the realized workspace against its assignment (branch, base commit, owner, clean/expected dirty state) and preserve unexplained work while blocking a mismatched stage; never assume "new issue = new worktree."

### 2.4 Known failure modes to design around

| Failure | Evidence | Mitigation in this plan |
|---|---|---|
| `coalesce_if_active` can both swallow triggers behind a stuck `in_progress` occurrence and create duplicate fires when a prior occurrence is `blocked` | Our `AGENTS.md` (swallow), #7926 (duplicates) | Keep routine occurrences short; status tool detects stale occurrence; reset cancels it before retrigger. Do not cite #9348 here: it is a stuck-`running`/`skip_if_active` issue, not coalescing. |
| Creating an issue in `backlog` never wakes its assignee | `issue-assignment-wakeup.ts:51` | Create the day control in `backlog` **and** its first stage child in the same scheduler tick; never rely on the backlog control itself to start work |
| CTO continuation assumes `controls[0]` is the waking control | `workflow.py:52-60` | Select the control by `PAPERCLIP_TASK_ID`; test two concurrent controls. Deleting the multiple-control guard without this fix is unsafe. |
| Heartbeat interval shorter than run duration causes queue storms | #6955 (130-minute heartbeat → 235 queued runs, 14× load) | Heartbeats stay disabled; specialist wakes are assignment/comment driven |
| Nested `paperclipai heartbeat run` can hang | #3722 | Agents must not invoke heartbeat from inside a run |
| Failed `git worktree add` leaves branch/directory residue | #18663 | Status reports partial worktrees; hard reset removes runtime-owned residue only |
| Stuck `pausing` on SSH agents | Our `AGENTS.md`, upstream #16346 | Quiesce waits for idle before pausing |
| Provider session reset may not actually reset the backend session | #14053 | Verify next run; hard reset may need to move provider session file aside |
| Agent self-cancel is board-only / 403 in some versions | #12411, #14361 | Operator tooling uses board credentials for cancel/clear-error |
| Shared `.cache`/`.sbt`/`.ivy2` across runtime tasks | `runtime/entrypoint.sh:4-11`; `common.py:84-102` | Per-task cache roots; per-run `SBT_GLOBAL_SERVER_DIR`; scoped sbt cleanup |
| Concurrent first boot races `ssh-keygen` on shared EFS | `runtime/entrypoint.sh:12-14` | `flock` around key generation; share the resulting host key |
| Global `sbt shutdownall` kills a concurrent build | `common.py:92-102` | Scope shutdown to the run's own server directory, or remove it and rely on per-run roots |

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
| Test isolation | "Option 2. Wait for current company to finish 2017, then pause/stop/archive it and deploy/import the new/next better aoc-solver." | Superseded by the latest execution request to maintain three eligible days: settle the current published part, quiesce/archive, then let the new generation complete remaining 2017 days in parallel before configuring 2018. |
| Test restart | "Soft + hard reset (Recommended)" | Implement both `reset-test --scope soft` and `--scope hard`, with plan-hash approval for hard reset. |
| Cap config/enforcement | "Option 1 sounds good/right. But authority to enforce it might be daily-selection (not the CTO). Just wondering." | Keep one config value, enforced by deterministic CTO-invoked scheduler. Explain that `daily-selection` is a routine, not an agent; it only wakes the CTO. Rename to `parallel-selection` for clarity. |
| Submissions | "Option 1. Half of 2018 was already solved previously/manually and only needs back-filled. Submitter still needs already-submitted logic." | Keep Submitter at one global slot; preserve and exercise `mode: compare_only` / site lookup; never POST for already-accepted parts. |
| Worktree model | "Option 3. Also consider Paperclip projects per day; not sure if good or bad." | Use Paperclip `git_worktree` strategy. Recommend **per-year projects**, not per-day, because isolation is per issue and day-25 gating is per year. |
| Infra sizing | "Controller 8/16, DB t4g.small (Recommended)" | Controller Fargate 8 vCPU/16 GB; preserve the verified live RDS `db.t4g.medium`; runtime 2 vCPU/8 GB × 3 tasks; enable server metrics. |
| Verification | "Day suite + batch full-year (Recommended)" | Per-day tests on publish; one full-year `testOnly *` per merged batch. |
| CTO dispatch identity (review A.2.1) | waking-task dispatch / `controls[0]` | **Key every continuation by `PAPERCLIP_TASK_ID`.** Remove the multiple-control `Blocked`; each control advances only itself. This is P0. |
| CTO checkout identity (review A.2.1) | per-generation / per-control | **One checkout per control issue**, named from the control task id, not `control-<generation>`. The CTO's scheduler occurrence may use a separate short-lived checkout. |
| Progress writer (new finding) | per-part writer / single writer | **Integrator only.** Day branches never commit `.aoc/progress.json`; the integrator writes and pushes it once per merged batch under the merge lock. |
| Day-control start (new finding) | create control in `todo` / create first child | **Create the control in `backlog` and its first stage child in the same tick.** A bare backlog control wakes nobody. |
| Runtime bootstrap (review A.2.6–A.2.8) | shell-only / shell + Pulumi / metadata | **Shell plus ECS metadata.** Derive `AOC_TASK_ID` from `ECS_CONTAINER_METADATA_URI_V4`; use it for cache roots; use `PAPERCLIP_RUN_ID` for the per-run sbt server dir. No new Pulumi env var is required. |
| Worktree path contract (open item #4) | env var / API / fallback | **API metadata plus verified SSH mapping.** Resolve the controller workspace binding and prove the remote run path separately (§7.3). No silent script-owned fallback in the fan-out test; missing or inconsistent binding blocks the stage. |
| CTO concurrency (open item #1) | 2 / 3 | **3**: one scheduler occurrence plus up to two day continuations. Integration is serialized by the merge lock. Raise to 4 only if integration starves continuations. |
| Integration ownership | CTO slot / separate agent | **Deterministic integrator module invoked by the CTO under a merge lock.** Not a fifth agent for the first test. |
| Reconcile failure (new finding) | compare-only / explicit failure | **Explicit `RECONCILE_FAILED` state.** If the site says accepted but existing code does not verify, do not silently backfill or overwrite; surface it for operator/repair and preserve the old code. |
| Full-year gate (open item #6) | per merge / once per batch | **Day suite on each merge result (the publication receipt already proves the pre-merge day suite); one full-year batch gate after all merged day branches.** |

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
| `aoc_scheduler.py` | CTO-invoked deterministic module | Compute eligible days, enforce cap, acquire leases, create day controls **and each control's first stage child**, complete occurrence |
| Day-control issue | CTO | Own one day's part 1 → part 2 pipeline. Every continuation dispatches by `PAPERCLIP_TASK_ID`; it must never advance another control. |
| Stage issues | Gatherer/Solver/Submitter | Mechanical work under one day control; report the exact assignment identity and result |
| Integrator | Deterministic module invoked by CTO under a merge lock | Merge finished day branches into `main`, write `.aoc/progress.json` once, run the batch full-year gate, trigger cleanup. Single writer; not a fifth agent. |
| Workspace resolver | Runtime scripts | Resolve the Paperclip binding and remote transport mapping; verify branch/base/owner/expected input tip; preserve unexplained work and block on mismatch |
| `aoc_status.py` / operator `aoc status` | Operator | Read-only JSON snapshot |
| `aoc_reset.py` / operator `aoc reset-test` | Operator | Soft/hard reset with approval |
| Durable admission store + fence tokens | Runtime scripts | Persistent day reservations and monotonic fencing across runs/tasks; atomic cap enforcement, renewal, takeover, and effect checks (§5.6) |
| Runtime bootstrap (`entrypoint.sh`) | Runtime image | Derive per-task identity from ECS metadata, create per-task cache roots, lock SSH host-key generation, prepare authorized keys |
| Paperclip project + `git_worktree` | Paperclip | Realize isolated worktrees/branches per issue; runtime must verify the result |

### 5.2 Configuration

Single source of truth in operator/Pulumi config:

```text
AOC_PARALLEL_DAYS = 3
AOC_TEST_YEARS = 2018
AOC_TEST_DAYS = 1..10
AOC_BASE_REF = <immutable test baseline after year bootstrap and owner flip>
```

Derived during company deployment:

| Agent | `maxConcurrentRuns` | Reason |
|---|---:|---|
| CTO | 3 | One scheduler occurrence plus up to two day continuations; integration is serialized by the merge lock. Raise to 4 only if integration starves continuations. |
| Problem Gatherer | 3 | One per in-flight day |
| Problem Solver | 3 | One per in-flight day |
| Problem Submitter | 1 | Global serialization/rate-limit guard |

Heartbeats remain disabled for all agents. No nested heartbeat invocation.

Runtime-derived identity (not deployment config): `AOC_TASK_ID` comes from the ECS task metadata endpoint, and `PAPERCLIP_RUN_ID` scopes the per-run sbt server directory. `AOC_WORKSPACE_SOURCE=paperclip` is recorded with controller and remote paths, task id, and input/output commit ids. Missing transport evidence is a blocked stage, not a fallback.

### 5.3 Day eligibility algorithm

For each candidate day in the configured window, in stable `(year, day, part)` order:

1. Fetch current `origin/main` and load progress from that exact commit. `AOC_BASE_REF` is a recovery baseline, not a frozen progress snapshot. Before admitting the first day in a year, bootstrap the year and CI matrix once through the serialized integrator; day workers never race to initialize shared year files. Each new day pins a separate `dayBaseCommit` from current `main`.
2. If a valid accepted receipt exists, mark `ACCEPTED` and skip the site query for that part. Validate account, identity, commit ancestry and relevant file hashes; a changed shared build/source invalidates cached verification. Acceptance and repository completeness remain separate facts.
3. Otherwise query the authenticated AoC page once for the day (cache within the tick; respect rate limits).
4. For each part:
   - If accepted receipt exists: `ACCEPTED`, skip.
   - Else if site says accepted and code exists and verifies: `RECONCILE` (compare-only submit path; never POST).
   - Else if site says accepted and code is missing: `BACKFILL_COMPARE_ONLY` (solve from first principles, compare only, never POST).
   - Else if site says accepted and code exists but **does not verify**: `RECONCILE_FAILED`. Preserve the existing code, surface the mismatch in status/`explain`, and require an explicit repair decision. Do not silently overwrite or downgrade to compare-only.
   - Else: `SOLVE_AND_SUBMIT` (part 2 only if part 1 accepted).
5. Apply last-day gate: if `day == days(year)`, require every other day in that year to be accepted.
6. Reconcile durable reservations with controls, queued/running stages, submission intents, and the integration queue (§5.6). An expired lease alone never makes a still-running day available. Authentication/parse uncertainty blocks admission; it is not evidence of an unsolved part.
7. Atomically reserve at most `max(0, AOC_PARALLEL_DAYS - occupiedDays)` new days, in stable order. Count distinct days through verified merge, including queued, blocked, and integrating work. Do not select three additional days on every tick.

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
RATE_LIMITED
UNCERTAIN
BLOCKED
INTEGRATE_BLOCKED
COMPARE_ONLY
RECONCILE
RECONCILE_FAILED
INTEGRATING
MERGED
```

### 5.4 One scheduler tick

1. Schedule trigger wakes CTO with `parallel-selection` issue.
2. CTO calls `aoc_scheduler.select()`.
3. Scheduler returns up to `AOC_PARALLEL_DAYS` day specs, each with:
   - year/day/part,
   - mode (`solve_submit`, `compare_only`, `reconcile`, `reconcile_failed`),
   - lease owner/fence,
   - branch name,
   - project ID,
   - pinned base ref,
   - expected workspace mode/source.
4. For each spec, CTO creates a day-control issue with `status: backlog`, `idempotencyKey: digest(stable work identity)`, `projectId`, and isolated-workspace settings.
5. **In the same tick**, using the persisted reservation/attempt identity, CTO creates the control's first stage child (normally the Gatherer for the spec's part) in `todo` with the assignment identity. This is mandatory: a backlog issue does not wake its assignee (`issue-assignment-wakeup.ts:51`), so a control with no child is inert.
6. CTO writes a decision document and **finishes the occurrence immediately**.
7. Each day control continues independently when specialist result comments arrive; its continuation selects itself by `PAPERCLIP_TASK_ID`, never `controls[0]`.
8. Every tick reconciles reserved-but-unprojected days and childless backlog controls, creating only missing issues/children. Identity excludes lease expiry, run id, and other mutable fields (§5.6), so retries after an ambiguous API response do not create another control.

### 5.5 One day-control lifecycle

```text
part1:
  gather → solve/publish → submit/compare → result on day branch
part2:
  gather → solve/publish (skipped for finale) → submit/finale-or-compare → result on day branch
integrate:
  branch verified → merge queue (single writer) → main progress write → batch full-year gate → worktree cleanup
```

Day branches carry code and a branch-local result/receipt only. They **never** commit `.aoc/progress.json`; the current per-part progress write (`workflow.py:188-193`) is removed from the day path and moved to the integrator. The integrator merges one branch at a time under a merge lock, reruns the day suite on the merge result, aborts and returns the branch to its owner on conflict, and pushes `main` only after the batch progress commit is ready.

For finale days, the Solver is skipped as today (`workflow.py:153-154`), and the Submitter uses the site's hidden-only form (`stages.py:83-91`). The last-day gate prevents starting the finale day early.

### 5.6 Durable admission and fencing contract (P0)

The current `FileLeaseStore` is a process-exclusion spike, not a durable lease service. A local probe on 2026-11-30 acquired/released with one instance, acquired with a new instance, and obtained fence **1 both times**; renewal at time 40 succeeded for a lease that expired at 30. Existing race tests cover simultaneous processes holding one lock, not scheduler exit, new-instance recovery, or separate ECS tasks.

Implement a persistent EFS-backed admission registry with this contract:

- Namespace by repository/account and generation; key ownership by **day**, spanning both parts through integration. Persist `{controlId, attemptId, fenceToken, holderRunId, expiresAt, phase}` and retain a monotonically increasing counter after release/reset. Do not unlink the lock inode or reset counters.
- Under a short registry lock, read state, reconcile occupied slots, and atomically reserve available days. Use stable lock files plus atomic state replacement; validate corruption and fail closed. No registry lock is held during an LLM/build/network wait. Prove locking and visibility across **two ECS tasks sharing EFS**, not only local fork tests. If the EFS proof fails, stop and revise the storage choice before fan-out.
- A day reservation outlives the scheduler process. Its current execution holder is explicit; queued work retains its slot without pretending a scheduler process is alive. Running stages renew from a supervisor independent of model output: initial TTL 180 seconds, renewal every 30 seconds; loss of renewal stops further effects and terminates the owned process. Expired holders cannot renew. Transfers/takeovers bump the persisted fence.
- Expiry triggers reconciliation, not immediate replacement. Require evidence that the prior SSH process and Paperclip run stopped, then inspect journals and branch tips before replacing its holder. A blocked or uncertain day occupies its slot until repaired or explicitly canceled after stop verification. The scheduler reports reduced capacity rather than silently exceeding the cap.
- Serialize each control's state transition with a short per-control lock/revision check. Replayed comments cannot create a second active stage. Work identity is `{generation, year, day, part, stage, attemptId}`; the reservation persists `attemptId` before API creation. Fence/expiry/run changes do not change the issue's idempotency key.
- Gate publication, handoff, integration, and POST against the current owner on **live `origin/main`**, plus the persisted attempt/fence. Pinned-base ownership alone cannot revoke an old generation. Serialize a final check with the protected effect; do not mistake `submit_effect()` returning a payload for an atomic external write. Git uses expected remote tips and normal non-force pushes; external POST safety uses §5.7.
- Record reservations before issue creation and journal every cross-store boundary. Recover reservation → control → first child using the same stable keys; release capacity only after main publication/readback and issue projection, or an explicit verified cancellation.

P0 tests must cover new-process fence monotonicity, expired renewal rejection, competing ticks at cap 3 with two slots occupied, duplicate wakes, API timeout after issue creation, scheduler death before first child, worker death during renewal, stale-holder publication rejection, and reset without counter reuse. The later EFS qualification repeats exclusion/takeover from separate tasks.

### 5.7 Submission effect contract (P0)

`maxConcurrentRuns: 1` is an admission setting, not proof that a canceled SSH process stopped or that another generation cannot submit. Use one account-wide submission lock and durable journal, shared across generations, keyed by `{account, year, day, part, candidateCommit, answerHash}`. Preserve the existing intent-before-POST rule in both the journal and Paperclip document; never expose accepted answers to the Solver.

Immediately before POST, verify live repository ownership, the current fence, the exact candidate receipt, authenticated site state, and account-wide `nextAllowedAt`. A confirmed rate-limit response updates that deadline durably for **all** days, not only the current run. Sleep/retry must revalidate ownership and fence. Compare-only never enters a POST path.

A pending intent, timeout, lost response, or death after POST becomes `UNCERTAIN`. Fence expiry, issue retry, reset, and generation replacement never clear that state or authorize a repeat POST. Reconcile with authenticated site evidence; if it is still unsolved or ambiguous, require an explicit operator disposition. A stale sender may already have reached AoC: fencing cannot undo an HTTP request, so do not claim exactly-once delivery. Confirm old processes stopped before allowing replacement senders. Test cancellation immediately before/after POST and rate-limit handoff between two different days.

---

## 6. Concrete code changes

### 6.1 Company package (`pcc-aoc-solver-scala`)

| File | Change |
|---|---|
| `.paperclip.yaml` | Rename routine to `parallel-selection`; update description; add `AOC_PARALLEL_DAYS`, `AOC_TEST_YEARS`, `AOC_TEST_DAYS`, `AOC_BASE_REF`; set CTO `maxConcurrentRuns: 3`, Gatherer/Solver `3`, Submitter `1`. |
| `COMPANY.md` | Update goal/description from "one day per selection" to bounded parallel days; retain no-Reviewer policy. |
| `tasks/parallel-selection/TASK.md` | New scheduler contract; archive/replace `daily-selection/TASK.md`. State explicitly that the scheduler creates each control's first child. |
| `DESIGN.md`, `README.md`, `AGENTS.md` | Update authority model, concurrency, worktree, progress-writer, and operations notes; remove stale 06:00 statements. |
| `skills/aoc-runtime/scripts/aoc_scheduler.py` | New module: eligibility, cap, lease acquisition, issue specs, and the control-plus-first-child creation contract. |
| `workflow.py` | Split scheduler occurrence from day continuation; **dispatch by `PAPERCLIP_TASK_ID`, remove the `controls[0]` advance and the multiple-control `Blocked`** (`workflow.py:52-60`); add integrator path; remove per-part progress writes from the day path (`workflow.py:188-193`); keep result identity checks. |
| `aoc_repair.py` | Add `eligible_days()` / batch reconciliation; preserve `next_unsolved()` for compatibility/tests. |
| `common.py` | Remove global `.mutation.lock`; add per-run root helpers; per-run sbt server dir; replace `sbt shutdownall` (`common.py:92-102`) with scoped cleanup of the run's own server dir. |
| `entry.py` | Derive one checkout **per control issue**, keyed by the control task id rather than `control-<generation>` (`entry.py:66`); resolve the workspace binding and verified remote mapping, verify branch/base/owner/input tip, preserve unexplained dirty state and block mismatches; remove global lock; keep publish identity checks. |
| `repository.py` | Stop requiring `main` parity; operate on the assigned worktree branch; `assert_owner()` against live `origin/main` before effects; push only to branch; expose `write_progress()` for the integrator only. |
| `publication.py` | Day-suite cache per worktree; batch full-year gate invoked by the integrator; preserve receipt shape. |
| `stages.py` | Preserve compare-only; add submit queue/fence enforcement; no blind POST retry; preserve `RECONCILE_FAILED` as a non-destructive outcome. |
| `aoc_state.py` | Replace process-local lease state with the durable admission/fencing contract (§5.6); add restart and expiry tests in `tests/test_aoc_state.py`. |
| `api.py` | Helpers for issue workspace settings, execution-workspace lookup, run cancellation, error clearing, watchdog decisions, metrics. |
| `operators/aoc.py` | Add `status`, `explain`, `reset-test` actions. |
| `operators/company.py` | Extend `inventory()` with leases/worktrees/progress; keep `quiesce`/`assert_quiet`. |
| `operators/lifecycle.py` | New-generation rebind/qualification unchanged; add owner-flip verification. |
| `operators/reset.py` | New soft/hard reset implementation with `planHash`; hard reset keeps the generation by default and flips only with an explicit `--new-generation` contamination flag. |
| `operators/status.py` | New read-only snapshot builder. |
| `operators/skills/aoc-status/SKILL.md`, `aoc-reset-test/SKILL.md` | Operator runbooks. |
| `tests/test_workflow.py` | Replace the lock-release assertions; add two concurrent controls proving dispatch by waking task, and a test that no day path writes progress. |
| `tests/test_entry.py` | Replace lock-contention tests with per-control checkout and workspace-resolution tests (API binding, remote mapping, missing-binding refusal, dirty-state preservation). |
| `tests/test_runtime.py` | Replace global-lock tests with per-run root, scoped cleanup, cache-root, and `shutdownall`-avoidance tests. |
| New `tests/test_aoc_scheduler.py`, `test_workspace.py`, `test_integrator.py` | Scheduler cap/eligibility/lease, workspace verification, backlog-child creation, single progress writer, merge-conflict return, `RECONCILE_FAILED`. Keep `test_aoc_repair.py` unchanged: `next_unsolved()` is preserved. |

### 6.2 Infrastructure (`pulumi-paperclip`)

| File | Change |
|---|---|
| `src/config.py` | Add configurable runtime CPU/memory; keep `aoc_runtime_desired_count`; read new sizes from stack config. |
| `src/compute.py` | Add `PAPERCLIP_SERVER_METRICS=true` to controller env; keep it through the test generation and stabilization, then review overhead. |
| `src/aoc_runtime.py` | Use configurable CPU/memory; keep 2/8 default; pin the tested `platform_version`; qualify metadata and ECS/Cloud Map container-health propagation before changing discovery configuration. Inspect the deployed registration/health path; absence of an application reporter alone does not establish that ECS-managed custom health is inert. Choose the supported configuration from that evidence and record it in the Pulumi preview. |
| `src/aoc_runtime.py` | Document the 3-task test and the shared host key/EFS behavior. No per-task env var: task identity comes from ECS metadata at boot. |
| `Pulumi.paperclip.yaml.example` | Document new keys, sizes, and the metrics choice. |
| `README.md`, `AGENTS.md` | Update sizing/rollout notes; emphasize EFS persistence across replacements and the metadata-based identity. |

### 6.3 Runtime image and shell

The review found that the runtime shell is part of the concurrency design, not an implementation detail. These changes are P0 because every stage depends on them.

| File | Change |
|---|---|
| `runtime/entrypoint.sh` | Derive `AOC_TASK_ID` from `ECS_CONTAINER_METADATA_URI_V4` (read `/task` and extract the task id) and write it to a **container-local** file (`/run/aoc/task-id`, not EFS, readable by the `paperclip` user). Create per-task cache roots (`/workspaces/.cache/tasks/$AOC_TASK_ID/{coursier,ivy2,sbt}` or equivalent), repoint the `~/.cache`/`~/.sbt`/`~/.ivy2` symlinks at those roots, and set `COURSIER_CACHE`/`IVY_HOME`/sbt boot/global dirs accordingly. Wrap SSH host-key generation in `flock` so concurrent first boots produce one key; write `authorized_keys` idempotently from the configured key. Fail closed with a clear message if metadata is unavailable. Do not rely on exporting the task id into the SSH session: sshd does not reliably propagate arbitrary container env. |
| `runtime/Dockerfile` | Ensure `curl`/`jq` (or `python3`) are present for metadata parsing; keep the pinned toolchain; document the cache-root paths. Do not bake task-specific state into the image. |
| `runtime/launch.py` | Resolve `AOC_TASK_ID` from `/run/aoc/task-id` first, then from `ECS_CONTAINER_METADATA_URI_V4` if present; fail closed if neither. Preserve and validate the adapter-provided `PAPERCLIP_RUN_ID`; add/export the per-run `SBT_GLOBAL_SERVER_DIR=/tmp/aoc-sbt-$PAPERCLIP_RUN_ID`; pass `AOC_TASK_ID` through to the agent process. |
| `skills/aoc-runtime/scripts/common.py` | Keep the cache-path constants in one place so tests and the shell agree; remove the global `/workspaces/aoc/.mutation.lock`; make `sbt` cleanup run-scoped. |

No global `/workspaces/aoc/.mutation.lock`; no shared mutable `.cache`/`.sbt`/`.ivy2`; no unlocked `ssh-keygen` on the shared EFS.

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

Exact project-level field names from upstream validators: `baseRef`, `branchTemplate`, `worktreeParentDir`, `provisionCommand`, `runtimeProvisionCommand`, `teardownCommand` (`packages/shared/src/validators/project.ts:12-41`). **Do not set `existingBranch` on the project policy**: the upstream project schema does not expose it; it is an issue-level field (`packages/shared/src/validators/issue.ts`) and is gated. Verify the placeholder syntax supported by the deployed Paperclip version before relying on the template.

### 7.3 Issue settings

Every day-control and stage issue must include:

```jsonc
{
  "projectId": "<year project id>",
  "executionWorkspacePreference": "isolated_workspace",
  "executionWorkspaceSettings": {
    "mode": "isolated_workspace",
    "workspaceStrategy": {
      "type": "git_worktree",
      "baseRef": "<pinned commit>",
      "branchTemplate": "aoc/{generation}/{year}/day{day}"
    }
  }
}
```

Setting `projectId` is mandatory. Public issue #2556 shows agents clobbering each other when the project is unset.

**Stage handoff and branch ownership.** The JSON above is a policy sketch, not a ready API payload: substitute a concrete day branch and the deployed validator's supported fields. Use one durable branch per day, with one Paperclip execution workspace per day, reused by distinct stage issues and remote run directories sequentially. The first stage creates it from `dayBaseCommit`; later stages use the issue-level `existingBranch`/verified binding contract and the preceding stage's published output commit. A stage must not start from the original base and lose gathered files or part 1. Reuse the predecessor workspace with `executionWorkspaceId`, `inheritExecutionWorkspaceFromIssueId`, `reuse_existing`, and issue-level `existingBranch`. This exact API contract passed the deployed scratch proof. Never execute two stages concurrently in that same day workspace. If the deployed API cannot support this handoff, stop at P0 and revise the design rather than invent a script checkout.

**Workspace resolution and reuse.** Record controller `executionWorkspaceId`, controller `cwd`, remote SSH path, ECS task id, branch, expected input commit, and output commit separately:

1. Read the issue binding and `GET /api/execution-workspaces/{id}` plus run workspace operations. These describe the controller side; they do not prove a path exists on the runtime host. Local upstream `packages/adapter-utils/src/ssh.ts` explicitly accepts separate `localDir` and `remoteDir` in preparation/restoration.
2. Before fan-out implementation depends on this API, run a scratch Gatherer → Solver → Submitter handoff through the **deployed adapter and image**. Prove remote cwd and Git branch/tip, stage-to-stage visibility, retry reuse, remote-to-controller restoration, and task replacement. Repeat with two simultaneous day branches and verify neither restoration changes the other branch. Use scratch markers/commits; make no AoC POSTs.
3. Resolve the actual remote workspace from the observed adapter transport contract. Do not execute against the API's controller path merely because a same-named EFS directory exists. Missing/inconsistent binding blocks the stage; no per-run fallback checkout is allowed for the native-worktree test.
4. Verify expected origin, exact input commit, branch, base ancestry, live owner, and allowed dirty files. Preserve recognized interrupted work for that attempt. Quarantine unexplained state only through approved recovery; never automatically recreate from the original pinned base and discard previous stages or unpublished work.
5. Retry from the persisted expected branch tip. Record transport/restoration completion before advancing the next stage. A result comment alone is insufficient if the next stage cannot fetch the output commit.

Paperclip's reuse/freshness policies remain relevant; neither a new issue nor an API path proves a fresh or correctly restored remote checkout. P0 establishes this contract; P2 configures only the proven behavior.

### 7.4 Why per-year, not per-day projects

- Worktree isolation is per issue, not per project.
- Per-day projects would create 262 projects, duplicated policies, and noisy UI.
- The day-25 gate is naturally per year.
- A future 2018 test can be scoped by year project plus day range.

### 7.5 Merge/cleanup

Paperclip does not auto-merge. The integrator is a deterministic module invoked by the CTO and is the **only writer of `main` and `.aoc/progress.json`**. It works in a dedicated short-lived integration checkout (never a day worktree) and must:

1. acquire the merge lock (fence token) before touching `main`;
2. fetch each completed day branch;
3. verify receipt identity, owner generation, branch base, that each part receipt binds its exact candidate commit and file hashes, and the final day verification binds the branch tip (the part 1 commit may be an ancestor), and that the branch did not write progress;
4. merge sequentially into `main` (fast-forward or merge commit; never force);
5. run the day suite once on the merge result;
6. write `.aoc/progress.json` once for the batch and commit it;
7. run the batch full-year gate;
8. push `main` only if every step passed;
9. verify local/tracking/live remote equality; persist the integration receipt and finish the control; only then release its slot and mark worktrees eligible for Paperclip cleanup.

**Conflict policy.** Independent day registrations in the conventional `Main.scala` runner may be composed mechanically using an exact three-way block merge: unchanged header/footer, unique day blocks, and no competing changes to the same day. `runner_merge.py` rejects other shapes; all composed output passes the normal day/full-year gates. Any other merge conflict, a failed post-merge suite, or a stale base is not auto-resolved on `main`. The integrator aborts that branch's merge, records `INTEGRATE_BLOCKED`, returns the branch to its day control for repair/rebase, and continues with the next non-conflicting branch. It never overwrites another day's code to make progress merge. The merge lock is released on every exit path.

**Batch and crash recovery.** A batch is the bounded set of ready branches snapshotted at integrator start (up to the cap), not all ten test days. Process it in stable day order; leave later arrivals for the next invocation. Integrate in a disposable candidate checkout based on the recorded remote `main` tip. Journal `{batchId, expectedMain, branchTips, candidateCommit, verification, pushState}` before publication. A failing full-year gate publishes neither code nor progress; retain branches/evidence and report `INTEGRATE_BLOCKED`. Do not wait for the other test days to finish before releasing a successful batch's slots.

A remote `main` change rejects the push; fetch and rebuild/retest the candidate rather than force. After an ambiguous push or a crash before issue completion, query remote `main` for the candidate commit and receipts, finish the missing projection idempotently if published, and never merge the same batch again. Keep the original part candidate commit and site evidence in progress, plus the integration commit; do not rewrite acceptance as if the merged tree had been submitted. Rebase or shared-file changes require fresh relevant verification before integration. Hold merge exclusion across the protected publication and confirm prior integrator termination before takeover.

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
    {"name": "CTO", "status": "idle", "maxConcurrentRuns": 3, "liveRuns": 0},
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
      "worktree": {
        "path": "...",
        "branch": "aoc/<gen>/2018/day03",
        "baseRef": "...",
        "workspaceSource": "paperclip",
        "verified": true
      },
      "issues": {"control": "...", "solve": "..."},
      "runs": {"solve": "...", "taskId": "...", "runId": "..."},
      "lastError": null,
      "siteObservedAt": "...",
      "receiptCommit": null
    }
  ],
  "submitQueue": {"depth": 1, "rateLimited": false},
  "integration": {"lockOwner": null, "queueDepth": 0, "lastMerged": "..."},
  "anomalies": {
    "staleFences": [],
    "unmergedWorktrees": [],
    "stuckRuns": [],
    "stuckOccurrences": [],
    "reconcileFailed": [],
    "progressDivergence": [],
    "backlogControlsWithoutChild": [],
    "workspaceSourceFallback": []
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
3. Cancel live runs (`POST /api/heartbeat-runs/{id}/cancel`) and queued wakeups/retries in scope; verify zero matching remote processes and completed workspace restoration. API cancellation alone is not a stop receipt. Stop on timeout; do not release leases, reset sessions, or remove files while workers may still execute.
4. Cancel or retry open issues in the 2018 window with idempotency keys.
5. Clear agent errors (`POST /api/agents/{id}/clear-error`) only after diagnosis.
6. Reset sessions (`/runtime-state/reset-session`) and verify the next run actually uses a new provider session.
7. Reconcile submission/publication journals and branch tips, then invalidate stopped holders with a new persisted fence. Preserve acceptance receipts, unresolved POST intents, rejected-answer history, cooldown deadlines, and monotonic fence counters.
8. Requeue eligible days.
9. Re-enable trigger only after `aoc status` shows expected state.

### 9.2 `reset-test --scope hard`

Includes soft steps, then:

1. Remove only runtime-owned 2018 day worktrees/branches.
2. Reset only unpublished scratch/test artifacts to the baseline. Preserve accepted code and receipts already on `main`; never rewind shared `main` or erase acceptance progress to replay the experiment. Repeat accepted days in compare-only mode, using a distinct scratch namespace if code replay is needed. AoC acceptance cannot be reset.
3. Quarantine (do not immediately delete) suspicious EFS run directories and per-task cache roots.
4. **Keep the current generation by default.** Flip to a fresh generation only with the explicit `--new-generation` flag, used when owner/generation drift or credential contamination is proven; then archive the old company and rebind all secrets.

Hard reset requires an explicit `planHash` approval using the existing operator pattern.

### 9.3 Safety rules

- Never pause a running SSH agent; wait for idle first (`operators/company.py:19-53`).
- Never hard-delete a company; archive it (`AGENTS.md`, upstream #7250).
- Never push from an ad-hoc ECS Exec session; it has no GitHub credentials.
- Never side-channel push to `main` while runs are active.
- Clearing an agent error does not fix the cause; diagnose first.
- Cancel is board-only in some versions; use operator credentials.
- Worktree cleanup only after verified merge or explicit hard-reset approval.
- Hard reset does not flip generations unless `--new-generation` is explicit; a flip is a contamination decision, not a routine retry.

---

## 10. Infrastructure plan

| Setting | Current | Target |
|---|---|---|
| Controller task CPU/memory | 4 vCPU / 16 GB (live config) | 8 vCPU / 16 GB |
| RDS instance class | `db.t4g.medium` (verified live on execution) | preserve `db.t4g.medium` |
| Runtime task CPU/memory | 2 vCPU / 8 GB (hardcoded) | keep 2/8, make configurable |
| Runtime desired count | 1 | 3 |
| Server metrics | off | `PAPERCLIP_SERVER_METRICS=true` |
| Autoscaling | none | none initially; manual config |
| GPU | none | none needed |

Notes:

- Cloud Map service `runtime.aoc.paperclip.internal` uses `MULTIVALUE` DNS. Day admission reserves one of three explicit task SSH environments (`AOC_ENVIRONMENTS`) so two days cannot select the same worker. Keep the DNS environment for control/probe operations; verify actual task identities and concurrent build headroom. Reconcile a replaced task before updating its worker environment and retrying an old holder.
- ECS task identity is derived at boot from `ECS_CONTAINER_METADATA_URI_V4` and written to container-local `/run/aoc/task-id`; the agent bootstrap reads that file, so the id survives the SSH boundary. No new Pulumi env var is required. Pin `platform_version` so the endpoint is present.
- EFS at `/workspaces` persists across task replacements; no local state may be assumed.
- Per-run roots under `/workspaces/aoc/runs/<run-id>`; per-task cache roots under `/workspaces/.cache/tasks/<task-id>`; sbt server dir under `/tmp/aoc-sbt-<run-id>`.
- No global sbt server directory and no global `sbt shutdownall`; cleanup is scoped to the run's own directory.
- Concurrent first boot must not race SSH host-key generation. `entrypoint.sh` uses `flock` and writes the same host key for all tasks behind the DNS name.
- Cloud Map health: P4 inspects ECS-managed registration and health propagation, tests an unhealthy/replaced task, and records the supported configuration before applying any discovery change. Do not remove `health_check_custom_config` based only on the absence of an application reporter.
- Task replacement creates a new task id and a new cache root; old roots are pruned by the operator after the rollout is stable (never by a running task).
- Expect a few minutes for ECS rollout; poll `deployments[?status==PRIMARY].rolloutState` until `COMPLETED`.

---

## 11. 2018 test rollout

### Phase 0 — Settle and retire the serial generation

1. Resume only the roles needed to settle the current already-published part.
2. Verify that publication and its authenticated acceptance, without authorizing another serial Solver.
3. Record remaining 2017 work; the new parallel generation completes it before moving to 2018.
4. Disable routine trigger, wait for all agents idle, verify zero live runs.
5. Capture the old generation's bindings, package/image pair, journals, and repository refs for recovery. Keep it quiesced until the replacement qualifies; archive/revoke keys during the controlled cutover below. Never delete it.

### Phase 1 — Deploy the new generation

1. Build the runtime image for shell/toolchain/bootstrap changes and package the workflow scripts as a separate imported skill release. Record both immutable image digest and package hash; require the compatible pair in qualification.
2. Publish immutable ECR digest; set `aoc_runtime_image`; run `pulumi up`; wait for rollout.
3. Apply infrastructure sizes and metrics.
4. Import the new company paused.
5. Rebind all company-scoped secrets, standing agent keys, environment, instructions, skills, routine, and `defaultEnvironmentId`.
6. After paused replacement qualification, transfer repository ownership through the existing controlled operator procedure; verify `.aoc/owner.json` on live `main`. Bootstrap 2018 and its CI matrix once through the serialized integrator, then pin `AOC_BASE_REF` before the smoke test. Archive the drained old company and revoke its keys; verify zero old runs/processes before activation.
7. Qualify before ownership transfer with the dedicated read-only probe, then repeat owner-dependent checks afterward: release hashes, template tests, Git push authorization, image digest, SSH host key, authenticated account, ECS metadata read, per-task cache roots, workspace resolution, cross-task lease behavior, and capacity under concurrent builds. Save readback evidence, including the 140-test local baseline from this review; that baseline does not prove new concurrency behavior.
8. Activate only after qualification readback passes.

### Phase 2 — Three-day fan-out smoke test

1. Start with `AOC_PARALLEL_DAYS=3`, year `2017`, remaining days through 25, to complete the prerequisite year under the new three-day requirement. Keep the final-day barrier. After 2017 completes, configure the separate 2018 project for days `1..3` and repeat the three-day smoke in compare-only mode where the site is already accepted.
2. Confirm all three day controls start (each has a first child), their continuations dispatch to themselves, and no control advances another.
3. Confirm workspace paths differ, each is verified against its assignment, and `workspaceSource` is recorded.
4. Confirm only the integrator writes `.aoc/progress.json`, the day suite runs on each merge result, and the merge lock serializes integration.
5. Confirm the per-run sbt dir prevents cross-run cleanup and the shared host key is stable after a task restart.
6. Soft-reset and repeat once; do not proceed until the second pass is clean.

### Phase 3 — Seed and run the 10-day test

1. Set `AOC_PARALLEL_DAYS=3`, year `2018`, days `1..10`.
2. Retain the immutable `AOC_BASE_REF` established before the smoke test; derive each new day base from current `main`. Do not repin over completed smoke-test work to hide it from recovery.
3. Verify status shows no more than 3 days in flight.
4. For each day:
   - normal days: solve and submit;
   - already-accepted days: backfill compare-only, no POST.
5. Record snapshots, merges, failures, and server metrics after each iteration.

### Phase 4 — Restart practice

1. Use soft reset for run/task-level failures.
2. Use hard reset with approved plan hash for contaminated code/progress; add `--new-generation` only for proven generation/credential contamination.
3. Confirm `aoc status` and `aoc explain` identify the cause in each rehearsal.
4. Confirm zero live runs and clean worktree state before each restart.

### Phase 5 — Complete the authorized window

After the first 10 days and recovery rehearsals pass, expand the window to `2018/01..25`. Keep three eligible days occupied, refill immediately after integration, and preserve sequential parts. Day 25 remains ineligible until days 1–24 are accepted. Completion requires authenticated site confirmation and matching repository evidence for every part in 2015–2018, no unresolved submission intent, clean main parity, and terminal test-company issues. Do not select 2019 work.

### Success criteria

- 10 days accepted or backfilled in 2018.
- Never more than 3 days in flight.
- No duplicate POSTs; compare-only days verified against site answer.
- All test-generation/window issues terminal; no stale routine occurrence.
- No unmerged worktrees left behind.
- `.aoc/progress.json` has valid receipts and owner generation.
- `aoc status` explains every anomaly; `aoc explain` identifies every failure.
- Server metrics show event-loop utilization below 0.6 under the test load.
- The three-day smoke test passes twice, including a restart, before the 10-day run.

---

## 12. Risks and mitigations

| Risk | Mitigation |
|---|---|
| CTO fan-out occurrence blocks and coalescing swallows later ticks | Occurrence finishes after creating controls; status detects stale occurrence; reset cancels it |
| Multiple CTO continuations race | Per-control dispatch by `PAPERCLIP_TASK_ID`; single scheduler; per-day leases; CTO slots at 3 with a serialized integrator |
| CTO advance the wrong control (`controls[0]`) | P0 fix: select by waking task id; two-control unit test; status shows control/task mapping |
| Backlog control starts no work | Create control plus its first stage child in the same scheduler tick; anomaly check for childless controls |
| Paperclip worktree base drift (#2556) | Pin `baseRef`; set `projectId` on every issue; worktree parent outside repo |
| Retry reuses a stale/dirty workspace | Verify controller/remote mapping and expected predecessor commit; preserve dirty attempts; block unexplained mismatches; no silent fallback |
| Worktree residue after failed add (#18663) | Status reports partial worktrees; hard reset removes runtime-owned residue |
| No auto-merge from Paperclip | Explicit deterministic integrator under a merge lock; cleanup only after merge |
| Our scripts bypass Paperclip workspaces | Rewrite `Repository.prepare()` to resolve and verify the realized worktree path |
| Direct pushes to `main` from parallel solvers | Push only to assigned day branch; integrator alone writes `main` |
| Progress write races | Remove per-part progress writes; integrator writes batch progress once under the merge lock |
| Merge conflict auto-resolved on `main` | Abort the branch merge, record `INTEGRATE_BLOCKED`, return it to the day control, continue non-conflicting branches |
| Site accepted but existing code fails | `RECONCILE_FAILED` state, preserve code, require explicit repair; never silently overwrite or compare-only |
| sbt/cache contention across 3 tasks | Per-task cache roots; per-run `SBT_GLOBAL_SERVER_DIR`; no global `shutdownall` |
| Concurrent SSH host-key generation | `flock` in `entrypoint.sh`; one shared host key per DNS name |
| Missing per-task identity | Derive `AOC_TASK_ID` from `ECS_CONTAINER_METADATA_URI_V4`; fail closed if unavailable |
| Cloud Map health behavior is unverified | Prove ECS-managed registration/health before altering custom health config; do not infer a no-op from missing application code |
| Compare-only POST duplication | Preserve `stages.py` compare-only logic and fence token |
| Site rate limiting | Serialized Submitter with backoff and no blind retry |
| Stuck SSH agent on pause | Quiesce waits for idle before pausing |
| Provider session reset ineffective | Verify next run; approved hard reset may move session aside |
| New generation secret rebind missed | Existing `credentials()`/`bind()`/`verify()` gates; qualification required |
| Integrator starves day continuations at CTO cap 3 | Merge lock keeps integration short; raise CTO cap to 4 only if status shows sustained starvation |
| Cost growth | 3 runtime tasks, controller 8/16, DB small; monitor metrics; no autoscaling yet |

---

## 13. Implementation sequence

1. **P0 — Contracts, collision fixes, and isolated proofs (blocking)**
   - Pin source revisions and capture a clean baseline test run; preserve the live serial generation while developing.
   - Prove native-worktree SSH handoff (§7.3) with scratch stages before building on that transport. No silent fallback.
   - Implement persistent admission/fencing (§5.6), account-wide submission journal/cooldown (§5.7), and integration recovery contracts (§7.5). Exercise crash boundaries locally before enabling fan-out.
   - Fix CTO dispatch: select the control by `PAPERCLIP_TASK_ID`; remove the `controls[0]` advance and the multiple-control `Blocked` path.
   - Fix CTO checkout identity: one checkout per control issue, keyed by task id, not `control-<generation>`.
   - Remove per-part `.aoc/progress.json` writes from the day path; define the integrator as the sole writer.
   - Change the scheduler contract: create the backlog control and its first stage child in the same tick.
   - Runtime shell: derive `AOC_TASK_ID` from ECS metadata, create per-task caches, `flock` SSH host-key generation, per-run sbt server dir, scoped cleanup.
   - Rewrite the lock-dependent tests; add dispatch, backlog-child, single-writer, workspace-reuse, and bootstrap tests.
   - Survey and remove any remaining code that assumes exactly one active control; run the discovered existing suite plus the new tests; record actual counts rather than assuming the historical count of 140. P0 fixes land together with their replacement callers/tests; do not deploy an intermediate runtime with its global lock removed and no admission gates.
2. **P1 — Scheduler and runtime scripts**: add `aoc_scheduler.py`; rework `workflow.py`, `aoc_repair.py`, `repository.py`, `entry.py`, `publication.py`, `stages.py`, `aoc_state.py`. Add `RECONCILE_FAILED`, workspace verification, and the merge-lock/integrator path.
3. **P2 — Paperclip wiring**: project policy, instance settings, issue workspace settings, routine/task rename, agent slots/config. Repeat the P0 transport proof against the configured project and deployed version before relying on isolation.
4. **P3 — Operator tooling**: `status`, `explain`, `reset-test`, updated runbooks, anomaly checks for childless controls and progress divergence.
5. **P4 — Infrastructure**: Pulumi sizes, runtime desired count, metrics env, ECS platform version, cache isolation, Cloud Map health decision.
6. **P5 — Package/deploy/qualify**: rebuild image, deploy digest, import new company paused, rebind, qualify (including metadata read and workspace resolution), activate.
7. **P6 — Three-day smoke, then 10-day test and restarts**: run the three-day fan-out smoke twice including a restart, execute the 10-day test, rehearse soft/hard reset, then extend through 2018 day 25 and collect the completion report.
8. **P7 — Review**: compare observed behavior against success criteria; adjust cap/config/tooling.

---

## 14. Definition of done

- Functional: every part through 2018 day 25 accepted or compare-only backfilled, with 200 validated completion records across 2015–2018; part ordering and last-day gate enforced.
- Dispatch: every CTO continuation acts on the control identified by `PAPERCLIP_TASK_ID`; no code path advances `controls[0]`; two concurrent controls pass the test.
- Start: every backlog day control has a first stage child created in the same tick; no childless controls remain.
- Concurrency: at most `AOC_PARALLEL_DAYS` in flight; Submitter global slot 1; CTO cap 3 with serialized integration.
- Isolation: stages consume the verified predecessor commit in a per-day Paperclip workspace and distinct per-run SSH directories with proven mapping; unexplained dirty state is preserved; only the integrator pushes `main`.
- Durability: all receipts commit-bound with correct owner generation; `.aoc/progress.json` is written only by the integrator, once per batch, and merges cleanly.
- Reconciliation: site-accepted with unverifiable code surfaces as `RECONCILE_FAILED` and is not silently overwritten.
- Runtime safety: per-task caches, per-run sbt server dir, no global `shutdownall`, locked host-key generation, and a successful concurrent-boot test.
- Observability: `aoc status` and `aoc explain` cover state, leases, worktrees, workspace source, task/run identity, runs, errors, metrics, and anomalies.
- Manageability: soft/hard reset tested; hard reset keeps the generation by default and flips only with `--new-generation`; agents can be restarted without stuck `pausing`; routine occurrences can be cleared.
- Infrastructure: controller 8/16, DB `db.t4g.medium`, 3 runtime tasks, metrics enabled, rollout completed, Cloud Map health behavior documented.
- Recovery proofs: competing scheduler ticks cannot exceed the occupied-day cap; fence counters survive processes/tasks/resets; expired renewal is rejected; stale workers cannot publish; uncertain POSTs remain parked; ambiguous merge pushes recover without duplicate integration.
- Reset: cancellation includes remote stop/restoration evidence; accepted code/receipts and submission journals survive both reset scopes; no shared-main rewind.
- Safety: old company archived, never deleted; no side-channel pushes; no secrets in artifacts; the rollback procedure is exercised before the 10-day run.

---

## 15. Resolved decisions and remaining verification

The review's open questions are resolved as follows; the proof gates below remain before their dependent implementation or deployment steps.

| Item | Decision |
|---|---|
| CTO `maxConcurrentRuns` | **3** (scheduler + up to two day continuations); integration is serialized by the merge lock. Raise to 4 only if integration starves continuations. |
| Project granularity | **Per year**, not per day. |
| Server metrics | **Enabled** through the test generation and stabilization; revisit only if overhead is measurable. |
| Worktree path contract | **API metadata plus proven SSH transport mapping**, with no silent fallback. P0 scratch handoff proof, repeated in P2. |
| Hard reset generation | **No generation flip by default**; `--new-generation` only for proven contamination. |
| Full-year gate | **Once after all merged day branches**; the publication receipt proves the pre-merge day suite, and the integrator reruns it on each merge result. |

Remaining verification tasks (do these before the dependent step, not as open-ended questions):

1. P0/P2 transport gate: prove the deployed controller-to-SSH workspace mapping and sequential stage branch handoff (§7.3). If unsupported, stop and revise the design; an upstream API/adapter change is separate scope.
2. P4 preflight: verify ECS/Cloud Map registration and unhealthy-task behavior before selecting a health configuration. Measure SSH task distribution and same-task build contention.
3. P0 preflight: run a concurrent-boot test on a scratch EFS path to prove the `flock` host-key bootstrap and per-task cache roots before touching the live runtime.
4. P0/P2 validator gate: confirm the exact `executionWorkspaceSettings.mode`, branch-template placeholders, issue-level `existingBranch`, and stage reuse settings accepted by the deployed version. The JSON sketches must fail closed if rejected.
5. Before P5: refresh solution `main`, 2017 completion, manifests, live routines/runs, owner, image digest, package hash, and infra config. §1 is a historical research snapshot, not current live evidence. Record revisions for all four repositories and concrete Pulumi/package previews. The user's three-day execution requirement supersedes waiting for all of 2017 serially: finish the published part, drain and transfer ownership, then configure the new generation for the remaining 2017 days before switching to 2018.
6. Cutover/rollback gate: snapshot repository refs, company bindings, runtime configuration, and recoverable database/encryption-key backup references. If qualification fails, keep triggers disabled. Restore the known image/package pair and resume a serial generation only after zero old/new remote processes, owner/key rebind, journal reconciliation, and qualification. Do not revert accepted solutions/site facts or enable two generations. Database resizing rollback is a separate reviewed infrastructure operation.

---

## 16. Source index

### Local files

- `pcc-aoc-solver-scala/.paperclip.yaml`
- `pcc-aoc-solver-scala/COMPANY.md`
- `pcc-aoc-solver-scala/AGENTS.md`
- `pcc-aoc-solver-scala/DESIGN.md`
- `pcc-aoc-solver-scala/tasks/daily-selection/TASK.md`
- `pcc-aoc-solver-scala/skills/aoc-runtime/scripts/{workflow.py,aoc_repair.py,common.py,entry.py,repository.py,publication.py,stages.py,aoc_state.py,api.py}`
- `pcc-aoc-solver-scala/runtime/{entrypoint.sh,Dockerfile,launch.py,agent.sh}`
- `pcc-aoc-solver-scala/operators/{aoc.py,company.py,lifecycle.py,OPERATIONS.md}`
- `pcc-aoc-solver-scala/docs/2026-11-25_refactor-analysis.md`
- `pulumi-paperclip/src/{config.py,compute.py,aoc_runtime.py}`
- `scala3-aoc/.aoc/{progress.json,owner.json}`, `scala3-aoc/AGENTS.md`, `scala3-aoc/.github/workflows/ci.yml`
- `paperclip/packages/shared/src/{constants.ts,validators/issue.ts,validators/project.ts,validators/instance.ts,feature-catalog.ts}`
- `paperclip/server/src/services/heartbeat/{timer-policy.ts,run-slot-admission.ts,queue.ts,queued-run-dispatch-order.ts}`
- `paperclip/server/src/services/{issue-assignment-wakeup.ts,execution-workspace-policy.ts,workspace-runtime.ts,execution-workspaces.ts,budgets.ts,recovery/service.ts}`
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
- https://github.com/paperclipai/paperclip/issues/6955
- https://github.com/paperclipai/paperclip/issues/3722
- https://github.com/paperclipai/paperclip/issues/18663
- https://github.com/paperclipai/paperclip/pull/5854 (unmerged global-cap proposal)

---

## 17. Final note for the implementer

This plan deliberately favors **one scheduler, bounded parallelism, explicit worktree ownership, explicit merge ownership, and operator-visible state** over maximum throughput. The most likely implementation traps are:

1. leaving the global mutation lock in place,
2. letting stage issues inherit the shared workspace instead of an isolated worktree,
3. allowing any solver to push to `main`,
4. keeping the routine occurrence open until all stages finish,
5. forgetting to rebind company-scoped secrets after the generation flip,
6. dispatching a CTO continuation by `controls[0]` instead of the waking `PAPERCLIP_TASK_ID`,
7. creating a backlog day control without its first stage child, so nobody ever starts,
8. writing `.aoc/progress.json` from day branches instead of the single integrator,
9. sharing `.cache`/`.sbt`/`.ivy2` or racing `ssh-keygen` across runtime tasks,
10. assuming Paperclip always supplies a fresh worktree instead of verifying the input commit and preserving a reused attempt,
11. sharing one CTO checkout across concurrent control continuations.

The remaining work includes persistent admission, SSH handoff, irreversible submission safety, and crash recovery; the existing helpers are starting points, not proof that these contracts already hold. Gate fan-out on their tests and deployed qualification.

---

## Appendix: Independent Verification Findings (2026-11-30 review)

- Date: 2026-11-30
- Status: historical review record. The plan body was revised to revision 2 (execution-ready) in response; A.6 maps every finding to its revision 2 disposition; A.7 and the revision 3 body supersede those dispositions where stated. Statements below such as "not currently in this plan" describe the draft that was reviewed, not the current text.
- Method: three independent read-only agents fact-checked this plan's claims against the live sources it cites (`paperclip/`, this repo, `pulumi-paperclip/`); a fourth verified the cited public GitHub issue numbers against `github.com/paperclipai/paperclip`

### A.1 Verified — what this plan got right

- Paperclip concurrency claims (§2.1) are all confirmed against source: `AGENT_DEFAULT_MAX_CONCURRENT_RUNS = 20` (`constants.ts:86`), clamp/forced-to-1 logic (`timer-policy.ts`), `AgentRunSlotsFull` admission (`run-slot-admission.ts`), and the execution-admission module's own docstring confirming "nothing enforces the maximum" for project-level `maxConcurrentTasks`. There genuinely is no global cross-agent concurrency cap in Paperclip — this plan's choice to enforce the `AOC_PARALLEL_DAYS` cap in a CTO-owned deterministic module, rather than relying on Paperclip, is correct given that fact.
- `enableIsolatedWorkspaces` vs. `enableWorktreeRunExecution` (§2.3) are correctly distinguished as different features (`feature-catalog.ts`) — a subtle distinction that would be easy to get wrong and matters for §7.1.
- Paperclip does not auto-merge (`execution-workspaces.ts`: `merged_via_pr` / `merged_by_ancestry` / `unmerged` / `unknown`) — confirmed. The explicit integrator design (§5.1, §7.5) is necessary, not optional.
- Every claim about the *current* serial pcc-aoc-solver-scala code (§1.4) is confirmed exactly as stated, including: the single-control-task `Blocked` check (`workflow.py:56-57`), first-unsolved-only selection (`aoc_repair.py` `next_unsolved()`), the global host-wide `flock` (`common.py` `lock()`, `entry.py:68`), main-only checkout/push (`repository.py`), the dead/unused `FileLeaseStore` (`aoc_state.py`), compare-only submit logic (`stages.py`), no-blind-POST-retry (`aoc_site.py`), and the exact `.paperclip.yaml` state described (4 roles, models, paused routine, and the stale `0 6 * * *` docs vs. the live hourly cron — this plan's own observation about live-state drift is itself confirmed accurate).
- All infrastructure claims (§10) are confirmed: controller 4→8 vCPU is a small, localized config+wiring change (`Pulumi.paperclip.yaml`, `config.py`, `compute.py`); RDS micro→small likewise; runtime 2 vCPU/8 GB is genuinely **hardcoded** today (`aoc_runtime.py`), not config-driven; desired count 1→3 is a one-line config default change; `PAPERCLIP_SERVER_METRICS` is genuinely absent today; Cloud Map `MULTIVALUE` DNS is confirmed; EFS persistence across task replacement is confirmed and already documented in `pulumi-paperclip`'s own `AGENTS.md`.
- `docs/2026-11-25_refactor-analysis.md` is a consistent precursor to this plan; no contradictions found between the two.
- 11 of 12 cited public GitHub issue numbers are confirmed real and on-topic (see A.3).

### A.2 Gaps found — all now addressed in the plan body (see A.6)

1. **CTO checkout collision.** `entry.py:66` derives a single `control-<generation>` workspace name for every CTO run, regardless of which day it is servicing. Once multiple day-control issues exist concurrently, every CTO continuation — the scheduler tick and every in-flight day continuation — shares one working directory/branch state. The reviewed draft's §6.1 file-change table did not mention this. It must be fixed (e.g., name the checkout per day/spec, not per generation) before fan-out can work at all; revision 2 adds it as P0 and trap 11.
2. **sbt-lock-safety argument depends on the lock this plan removes.** `common.py:84-102`'s orphan-sbt-server cleanup logic reasons explicitly from "the real mutation lock already serializes every sbt invocation host-wide." §6.1 removes that global lock but does not flag that this safety argument needs re-validation (or a replacement invariant) once 3 sbt processes can run concurrently on the same host/EFS.
3. **Existing tests assert today's serial invariants.** `test_workflow.py`, `test_aoc_repair.py`, `test_entry.py`, and `test_runtime.py` currently assert single-control-task behavior, first-match-only selection, and global-lock usage — all of which this plan makes false. §6.1's generic "`tests/`: New/updated unit tests" line doesn't call out that these four files need rewriting, not just additive new tests; otherwise CI can stay green on now-incorrect assumptions. **Flagged as a P0 prerequisite — not started as part of this review.** Follow-up verification: `test_aoc_repair.py` remains valid because revision 2 preserves `next_unsolved()`; the other three are rewritten, and new tests cover dispatch, backlog wake, and the single progress writer.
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

### A.6 Disposition of review findings in revision 2

| Finding | Disposition |
|---|---|
| A.2.1 CTO checkout collision | §0 prerequisite 2, §3 decision row, §5.1, §6.1 `entry.py`, §13 P0, §17 trap 11 |
| A.2.1 (additional) CTO `controls[0]` dispatch | §0 prerequisite 1, §2.4 row, §3 decision row, §5.4 step 7, §6.1 `workflow.py`, §13 P0, §14, §17 trap 6 |
| A.2.2 sbt lock-safety dependency | §0 prerequisite 6, §2.4 row, §6.1 `common.py`, §6.3, §10 notes, §14 |
| A.2.3 Existing tests assert serial invariants | §0 prerequisite 7, §6.1 test rows, §13 P0. `test_aoc_repair.py` is retained because `next_unsolved()` is preserved; the other three are rewritten. |
| A.2.4 `existingBranch` misattribution | §7.2 corrected; removed from project-level list and identified as issue-level/gated |
| A.2.5 Workspace reuse understated | §2.3 note, §3 decision row, §7.3 verification/recreation steps, §12 risk, §14 |
| A.2.6 Runtime shell/Docker missing from change table | §0 prerequisite 5, §5.1, new §6.3 table, §10 notes, §13 P0 |
| A.2.7 SSH host-key race | §2.4 row, §0 prerequisite 5, §6.3, §10 notes, §12 risk, §14 |
| A.2.8 Missing per-task identity | §0 prerequisite 5, §3 decision row, §5.2 note, §6.2/§6.3, §10 notes, §15 verification |
| A.2.9 Cloud Map custom health may be a no-op | §6.2, §10 notes, §12 risk, §15 verification |
| A.3 #9348 miscitation | §2.4 row reworded and citation removed; §16 source index removes #9348 |
| A.4/Batch full-year sbt contention | §3 decision row, §7.5, §12 risk, §15 decision |
| A.5.1 Runtime/shell change rows | new §6.3 table |
| A.5.2 Mechanical collision survey before P1 | §13 P0, including the survey and test inventory |
| A.5.3 Per-task identity | §6.2/§6.3 and §13 P0 |
| New finding: backlog assignments do not wake | §0 prerequisite 3, §2.4 row, §3 decision row, §5.4 steps 5 and 8, §13 P0, §14, §17 trap 7 |
| New finding: progress writer unspecified | §0 prerequisite 4, §3 decision row, §5.5, §6.1, §7.5, §9, §13 P0, §14, §17 trap 8 |
| New finding: reconcile-failure handling | §3 decision row, §5.3 `RECONCILE_FAILED`, §6.1 `stages.py`, §12 risk, §14 |
| New finding: CTO overload | §3 decision row, §5.2 (cap 3), §12 risk, §15 decision |
| New finding: merge queue underspecified | §5.5, §7.5 conflict policy, §12 risk, §14 |


### A.7 Revision 3: execution-readiness review

Reviewed the existing revision 2 working-tree edits on 2026-11-30 and preserved them. This review used local code and an isolated lease probe; it did **not** run live/cloud probes, alter infrastructure, or execute the parallel plan.

| Finding | Evidence and disposition |
|---|---|
| Fence state does not survive instances; expired renewal succeeds | `aoc_state.py` `LeaseStore`/`FileLeaseStore`; isolated probe returned fences `1, 1` and accepted renewal after expiry. §5.6 replaces the activation-only assumption with persistent admission and cross-task proof. |
| Cap can admit N new days while N are already occupied | §5.3 now computes remaining capacity atomically and counts blocked/queued/integrating reservations through merge. |
| Issue identity can change when lease data changes | §5.6 separates stable work/attempt identity from holder/fence/expiry; scheduler crash and duplicate-wake tests are mandatory. |
| API workspace path is not a remote SSH path | Local `paperclip/packages/adapter-utils/src/ssh.ts` preparation/restoration accept separate local/remote directories; execution-workspace route returns controller metadata. §7.3 requires an actual deployed transport/stage handoff proof and forbids silent fallback. Local Paperclip revision inspected: `03cdb6a6c39f2c3a2cd52f62566dcbeecbe9b2f7`; deployed revision remains to be verified. |
| Later stage can lose gathered files/part 1; automatic recreation can discard work | §7.3 defines predecessor commits and sequential day-branch handoff, preserving unexplained dirty work. |
| Pinned owner check cannot revoke retired generation | `repository.py` currently checks live `origin/main`; §5.6 retains that check before effects rather than weakening it to pinned-base ownership. |
| Three DNS endpoints do not guarantee balanced builds | §10 requires measured task distribution/headroom before the 10-day run. No live distribution measurement performed here. |
| Removing custom health solely for missing app reporter is unsupported | §6.2/§10/§15 require ECS-managed health verification before changing discovery configuration. |
| Missing year bootstrap, bounded batch, ambiguous-push recovery | §5.3 initializes shared year files once; §7.5 defines batch boundaries, part-commit ancestry and publication recovery. |
| Reset can erase evidence or race a canceled remote process | §9 preserves accepted main/history and submission journals, requires remote stop/restoration evidence, and never reuses fences. |
| Claiming execution-ready hides unproven transport/storage contracts | Header, P0 and §15 now distinguish readiness to implement from permission/readiness to deploy or submit. |
