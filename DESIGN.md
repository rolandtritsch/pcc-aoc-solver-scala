# Parallel AoC company

## Decisions and scope

Keep CTO, Gatherer, Solver and Submitter. The latest execution authorization
requires three eligible days in flight and completion through 2018 day 25.
Complete the remaining 2017 work with the same bounded pipeline, then configure
the 2018 project. Parts remain sequential; the final day waits for every earlier
day in its year. The calendar remains 2015–2025; the configured window bounds
actual authorization. Never infer permission for a later year from an empty queue.

The Solver derives solutions from official material and personal input. No
Reviewer, source audit or algorithm assessment is performed or claimed.
Operators retain company deployment, infrastructure and recovery authority.

## Authority and durable facts

| Concern | Authority |
| --- | --- |
| Published solutions and acceptance receipts | GitHub commits and `.aoc/progress.json` |
| Accepted answer and completion | Recognized, authenticated AoC page |
| In-flight capacity and execution ownership | Persistent EFS admission registry |
| Execution projections and wakeups | Paperclip issues, documents and runs |
| Execution files | Verified native day workspace and remote run directory |

Acceptance records bind account, part, candidate commit, file hashes, positive
verification and site evidence. Integration preserves the original candidate
commit and records the merge publication separately. A later progress commit
is not a reason to require obsolete HEAD equality. Missing or corrupt evidence
is reconciled explicitly, never fabricated from filenames or a stored cursor.

## Scheduling and stage handoff

The minute routine wakes a deterministic CTO occurrence. It reconciles existing
reservations and controls, reserves remaining capacity atomically, creates each
missing control and first child with stable identity, and finishes its decision.
Integration is a separate CTO issue so the occurrence never waits for a JVM build.

A day occupies a slot from reservation through verified integration. Queued,
blocked and integrating days count. Expiry alone cannot free capacity: a stopped
holder and its journals must be reconciled before a newer fence takes over.
Running stages renew independently of model output every 30 seconds, with a
180-second TTL. Fence counters survive release, reset and process replacement.
Each reservation selects one of three explicit task SSH environments.

Every continuation selects its waking control. Each day has one Paperclip
execution workspace/branch, inherited sequentially by distinct stage issues
and remote run directories. Verify the adapter's remote mapping, origin, branch,
base ancestry, expected predecessor commit, live owner and allowed dirty files.
No silent fallback clone or automatic destruction of unexplained work is allowed.
Wait for the predecessor's adapter restoration before starting its successor.

Gatherer, Solver and Submitter run in order for each part. Existing candidates
are mechanically verified before Solver dispatch; unverifiable code is preserved
as `RECONCILE_FAILED`. Historical acceptance with missing code uses first-principles
backfill and a compare-only Submitter. Accepted answers never enter Solver input.
Finale part 2 skips Solver and uses only the site's own recognized interaction.

## Verification, submission and integration

The guarded publisher formats approved paths, runs positive assigned-day tests,
checks the exact runner answer, commits/pushes the assigned day branch, verifies
remote parity and persists its commit-bound receipt. A model exit without that
receipt is incomplete. Day workers never publish main or progress.

Submitter has one slot plus an account-wide lock, journal and cooldown across
generations. Persist intent to both EFS and Paperclip before POST. Recheck owner,
fence, receipt, authenticated site state and account cooldown immediately before
sending. Compare-only never posts. A lost response or pending intent remains
uncertain through retry, reset and replacement; fencing cannot undo an HTTP POST.
Rejected answers remain recorded and cannot be reposted unchanged.

The integrator alone publishes main/progress. It snapshots a bounded ready batch,
validates immutable receipts, merges day branches sequentially in a disposable
candidate, reruns each day and the full-year suite, commits progress once, and
pushes only after all gates pass. Independent conventional runner registrations
may use an exact three-way block merge; competing edits to one day, shared code,
or unknown runner structure remain conflicts. No force push is allowed.

A batch journal records expected main, branch tips, candidate, verification and
publication state. After an ambiguous push or failed API projection, recover
from remote ancestry and receipts without merging twice. Release slots and finish
controls only after remote publication is verified. Refill immediately afterward.

## Runtime, releases and recovery

The tools image carries a pinned toolchain and small launcher; workflow Python
comes from the imported runtime skill. Qualify the immutable image digest and
package hash together. ECS metadata supplies a container-local task identity,
per-task caches and per-run sbt server/global directories. Shared SSH host-key
initialization is locked; the same pinned host key serves all three workers.
Cleanup may stop only the completed run's own sbt processes.

Import remains paused. Reconcile canonical instructions/routine, company-local
credentials, standing role keys, environment and current window. Prove actual
helper delivery, Git authorization, template execution, native SSH handoff,
cross-task EFS ownership, physical task identity and final infrastructure health
before activation. The controller runs at 8 vCPU/16 GB; preserve the verified live
RDS medium class. Three runtime tasks each retain 2 vCPU/8 GB.

Soft/hard test resets use saved plans and verified remote stop. Both preserve
accepted solutions/receipts, rejected-answer history, pending POST intents,
cooldowns and monotonic fences. Soft reset reuses the known workspace. Hard reset
retains that workspace as quarantine and forks from the last published predecessor.
Neither rewinds main, resets AoC acceptance nor flips generations. Storage recovery
is a separate operator boundary; database restoration requires its matching vault
key. Replacement drains old runs before owner transfer and retires old credentials.

The detailed [execution plan][plan], [operator procedures][operations] and versioned
release receipts distinguish local proof, live qualification and actual completion.
The legacy serial entry path remains for saved-release rollback during cutover.

[plan]: docs/2026-11-30_parallel-solver-plan.md
[operations]: operators/OPERATIONS.md
