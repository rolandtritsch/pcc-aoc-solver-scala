# Hibernating the AoC Solver effort

- Date: 2026-12-04
- Status: **executed 2026-12-04**. This is a shutdown record, not a plan —
  everything described here already happened.
- Audience: whoever restarts this project, whenever that is.
- Related: `README.md`, `DESIGN.md`, `operators/OPERATIONS.md`,
  [deploy-aoc-company skill][], `pulumi-paperclip/README.md`

## 1. Why

Two separate problems converged on the same day:

1. **Problem Solver's OpenRouter credits ran out.** The user added more
   credits, but the agent kept failing with the identical
   `Insufficient credits` error on retry — the top-up did not fix it (or
   hadn't propagated yet; never conclusively diagnosed before problem 2
   below made the question moot).
2. **A serious, unresolved AWS-side instability**, discovered while
   investigating (1): the CTO agent got stuck in a continuous
   reconnect-and-fail loop — every live run went to
   `execution.phase: "reconnecting"`, never progressed, eventually got
   abandoned, and a fresh attempt queued up, repeating indefinitely. This
   coincided with `aws ecs execute-command` sessions truncating their output
   unpredictably across most of the 10 runtime tasks (confirmed via a direct
   per-task diagnostic sweep: 7 of 10 tasks failed, each at a different,
   non-reproducible byte offset, getting worse over the course of ~20
   minutes). This looks like infrastructure/network-level SSM degradation,
   not an application bug — but it was never root-caused, because the user
   decided to hibernate rather than keep chasing it.

With no time to keep babysitting this for the next couple of weeks, the
decision was to stop paying for and operating broken infrastructure, clean
up what's salvageable, and leave an honest record — rather than leave a
half-working company running unattended or spend more time diagnosing an
AWS incident with no clear end in sight.

**For whoever resumes this**: do not assume the CTO reconnect-loop/SSM
degradation has "just gone away" because time has passed. Re-verify runtime
health (a simple `aws ecs execute-command` diagnostic sweep across all
runtime tasks, like the one described above) before trusting the platform
again, on a fresh deploy or otherwise.

## 2. Status snapshot at hibernation

### AoC puzzle progress (`scala3-aoc` repo, `.aoc/progress.json`)

| Year | Status |
| --- | --- |
| 2015 | 25/25 days, both parts, **accepted** |
| 2016 | 25/25 days, both parts, **accepted** |
| 2017 | 25/25 days, both parts, **accepted** |
| 2018 | Days 01–03 and 05 **accepted**. Day 21 merged to `main`, both parts solved but **never run through the integrator** (no verified acceptance). Days 07, 22, 23 merged to `main`, **Part 1 only** (Part 2 never attempted), also unverified. Day 24 merged to `main` with only the gathered problem statement/input — no solution code at all. Day 06 and day 04 have no code in `main` and no accepted entry. |

### `scala3-aoc` repo cleanup (done as part of this hibernation)

The parallel solver run left 19 stale remote branches
(`aoc/104895c0-64f5-4000-b17b-abd26b8c772e/2018/dayNN`). Before tearing
anything down, each was inspected (`git rev-list --count main..<branch>`):

- **14 branches had zero commits ahead of `main`** (day04, day08–day20) —
  frozen snapshots from early admission that `main` had long since passed.
  Confirmed no unique content; deleted with nothing lost.
- **5 branches had real, never-merged work** and were merged into `main`
  as-is, with no verification gate (explicit user decision — these were
  never run through the AoC-answer/test-suite acceptance pipeline, so
  `.aoc/progress.json` was deliberately **not** updated to claim acceptance
  for any of them):
  - `day21` — complete, both parts (merged first, cleanest state)
  - `day07`, `day22`, `day23` — Part 1 only
  - `day24` — problem/input only, no solution

  Merge conflicts were limited entirely to `2018/src/main/scala/aoc2018/Main.scala`
  (each branch's own `object` registration block) — resolved by taking the
  union of all blocks in day order. No other file conflicted.

- **Build verification** (sanity check only, not a gate — explicitly
  requested "no verification" by the user, done anyway to leave an honest
  record): `sbt compile` and `sbt test` on the fully-merged `main` —
  **both succeeded. 24 test suites, 78+94 individual tests, 0 failures.**
  The merged code is genuinely clean, not just mechanically merged.
- Pushed to `origin/main` (commit range `e26f60c..56d731d`); all 19 stale
  branches deleted from `origin`.

## 3. The AWS teardown

Executed against the `pulumi-paperclip` stack
(`rolandtritsch/paperclip/paperclip`, AWS profile `roland`, region
`eu-west-1`).

**Important scope note, discovered mid-teardown**: this Paperclip instance
is a **shared, general-purpose platform**, not AoC-dedicated — only the
`paperclip-aoc-runtime` ECS service/EFS/ECR were AoC-specific; the
controller, RDS, controller EFS, and ALB are shared infrastructure that
could in principle host other companies. A sole-tenant check before
destroying (`GET /companies`) found a **second active company,
`Dark DevOps Factory Demo` (`504c01ba-309b-464c-b278-a94bc508b5a0`)**, still
live despite its AWS-side code support having been removed from this same
Pulumi repo earlier (commit `dc06ca3`). **The user was asked explicitly and
confirmed destroying everything anyway**, including that company's data.
If you are that demo's owner reading this later: its data did not survive
this hibernation.

Sequence:

1. Sole-tenant check via the Paperclip API (above) — user confirmed proceed.
2. `operators/aoc.py archive apply --company 356ad4ca-5214-442b-979a-449276dccd13`
   attempted as a best-effort courtesy — **failed** ("Live runs remain; wait
   for drain before retrying", because of the CTO reconnect loop in §1) and
   was skipped without blocking, since the database was about to be
   destroyed anyway.
3. Attempted to drain ECS services to zero first
   (`pulumi config set desired_count 0` / `aoc_runtime_desired_count 0`,
   `pulumi up`). **Found a pre-existing config-reading bug**:
   `src/config.py`'s `desired_count` reads
   `cfg.get_int("desired_count") or 1` — since `0` is falsy in Python, an
   explicit `0` silently falls back to the default of `1`, so the controller
   never actually drained via config (`aoc_runtime_desired_count` uses a
   correct `is not None` check and drained to 0 fine). Not fixed — moot,
   since the services were about to be destroyed outright regardless. Worth
   fixing properly if this stack is ever reused for anything where a clean
   drain-without-destroy matters.
4. `pulumi config set allow_data_replacement true`, `pulumi up` — lifted
   `protect: true` on `paperclip-db`, `paperclip-efs`, and `aoc-runtime-data`.
5. Emptied the `paperclip-aoc-runtime` ECR repository (45 images, both
   tagged and untagged) via `aws ecr batch-delete-image` — required before
   Pulumi could delete the repository itself.
6. `pulumi destroy --yes` — **all 48 resources deleted successfully**,
   16m15s, exit code 0. Destroyed: both ECS services and the cluster, the
   RDS instance, both EFS filesystems (+ mount targets), the ALB (+ target
   group + listeners), the ACM certificate (+ DNS validation record), the
   Route53 `paperclip.tritsch.org` record, the AoC ECR repository, the
   service-discovery namespace (`aoc.paperclip.internal`), all IAM
   roles/policies, both CloudWatch log groups, all security groups, and the
   two Secrets Manager secrets (database URL, better-auth secret).
7. Deleted the RDS final snapshot (`paperclip-db-final`) immediately —
   confirmed `Status: "deleted"`. **No RDS snapshot of any kind survives**
   this teardown (the 7-day automated snapshots were left to expire on
   their own, per AWS's normal retention — not separately deletable, and
   negligible cost regardless).
8. **Did not** run `pulumi stack rm` — the stack and its
   `Pulumi.paperclip.yaml` config are intentionally preserved, so a future
   `pulumi up` recreates everything without re-entering config from
   scratch.
9. Full verification sweep confirmed clean: no `paperclip` ECS cluster, no
   RDS instance, no `paperclip`-named EFS filesystem, no ALB, no
   `paperclip-aoc-runtime` ECR repo, no manual RDS snapshots. (Unrelated
   `hermes`/`devops-demo` resources in the same AWS account are a different
   project, untouched.)

**Net result: zero ongoing AWS cost from this stack.**

## 4. How to restart

This is a condensed pointer, not a replacement for the real docs — read
those first:

- Infra: `pulumi-paperclip/README.md` (deploy steps, config keys, the
  `allow_data_replacement`/`protect` mechanism this hibernation exercised in
  reverse) and `pulumi-paperclip/CLAUDE.md` (the AoC runtime's two-stage
  deploy).
- Company: the [deploy-aoc-company skill][] (the exact, battle-tested
  sequence: package → deploy → credentials → environment → secrets → bind →
  own → probe → activate) and `operators/OPERATIONS.md`.

Condensed sequence, in order:

1. `pulumi up` from the preserved stack/config — recreates the controller,
   RDS (fresh and empty), controller EFS (fresh and empty), ALB, ACM cert,
   DNS record. No manual secret re-provisioning needed (Pulumi
   auto-generates `DATABASE_URL`/`BETTER_AUTH_SECRET` on every apply).
2. If the AoC runtime is wanted back: it's a two-stage `pulumi up` —
   (a) with `aoc_runtime_enabled=true` and a *new* SSH keypair in
   `aoc_runtime_ssh_public_key`, creates just the ECR repo; (b) build/publish
   a fresh runtime image (`runtime/publish.py`), set `aoc_runtime_image` to
   its digest, `pulumi up` again to create the actual service/EFS/task-def.
3. Stand up a **brand-new Paperclip company** via the deploy-aoc-company
   skill — do **not** try to resume company `356ad4ca-5214-442b-979a-449276dccd13`
   or generation `104895c0-64f5-4000-b17b-abd26b8c772e`; both are gone with
   the destroyed database, and nothing about this hibernation was designed
   to make the old company resumable. A fresh company gets a brand-new
   generation UUID automatically.
4. `own apply` against `scala3-aoc` to re-point `.aoc/owner.json` at the new
   company/generation (the repo's own history — commits, the 2015–2017
   acceptance record, and the merged-but-unverified 2018 day21/07/22/23/24
   code from §2 — all survives independently of any of this; only the
   Paperclip-side company/database state was destroyed).
5. For the parallel multi-day setup specifically:
   `configure-parallel apply` with fresh worker environments — see
   `operators/OPERATIONS.md`'s "Parallel company and worker pool" section.

**IDs that only matter if someone ever insists on trying to resume the
exact old company/generation instead of going fresh** (not reconstructable
from anything in either repo — everything else needed is either in this
doc or auto-generated on redeploy): environment
`212b8dcf-6f8c-4c88-972d-54674d62cf6c`, project
`092c4d6b-c61c-43e1-b495-03116772a381`. Given the database is destroyed,
this is almost certainly moot — included only for completeness.

[deploy-aoc-company skill]: ../.claude/skills/deploy-aoc-company/SKILL.md
