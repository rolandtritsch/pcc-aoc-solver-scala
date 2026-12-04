# AoC Solver - Scala

> **Hibernated as of 2026-12-04.** All AWS infrastructure has been torn down
> and the live company retired; this is a records-only state. See
> [the hibernation record][] for status, why, and how to restart.

A four-role Paperclip company solving Advent of Code 2015–2025 in Scala 3.
The CTO maintains three eligible days in flight within an explicitly configured
year/day window. Parts remain sequential; the final day waits for every earlier
day. Gatherer/Solver run in parallel, Submitter is serialized, and a deterministic
integrator publishes verified batches. The current authorized goal ends at
2018 day 25, including completion of the remaining 2017 work.

The Solver works from first principles. There is no Reviewer, source audit,
or algorithm assessment. Completion requires mechanical verification and
authenticated site acceptance; it does not claim audited independence.

## Solver model history

| Puzzle days | Solver model |
| --- | --- |
| 2015 Day 01–16 | DeepSeek (`openrouter/deepseek/deepseek-v4-pro-0813`) |
| 2015 Day 17–25 | NVIDIA Nemotron 3 Ultra (`openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`) |
| 2016 Day 01–12 | Kimi K3.1 Pro (`openrouter/moonshotai/kimi-k3.1-pro`) |
| 2016 Day 13 (initial attempts) | Particle-1 (`openrouter/particle-ai/particle-1:free`) |
| 2016 Day 13 onward | ERNIE 5.5 Flash Preview (`openrouter/baidu/ernie-5.5-flash-preview:free`) |
| 2017 Day 01–14 (until 2026-11-30) | NVIDIA Nemotron 3 Ultra (`openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`) |
| 2017 Day 14 onward (from 2026-11-30) | DeepSeek (`openrouter/deepseek/deepseek-v4-pro-0813`) |

On 2026-11-30 the live Problem Solver was switched back to DeepSeek V4 Pro
after the Nemotron free variant hit OpenRouter's daily free-model quota.

## Architecture

[DESIGN.md][] records the decisions, authority boundaries, restart behavior,
and qualification requirements. Company code is imported as complete managed
skill resources. The dedicated Fargate image supplies only tools and a small
launcher. Solvers use verified native Paperclip day workspaces with sequential
stage inheritance; coordinator/integrator checkouts are separate. Published Git
commits and AoC evidence survive company replacement.

## Operator commands

```bash
python3 operators/aoc.py --help
python3 operators/aoc.py diagnose
python3 operators/aoc.py package --package /tmp/aoc-package.json
python3 operators/aoc.py deploy plan --company COMPANY --package /tmp/aoc-package.json --record /tmp/aoc-deploy.json
```

Read [operator procedures][operations] before apply, activation, or recovery.
The API wrapper includes executable helper files that the existing CLI package
collector omits. Imports stay paused; deployment success alone does not prove
runtime readiness. Rollback uses a saved package, not an unpinned branch.

Install the local operator skills with:

```bash
python3 operators/aoc.py install
```

Canonical skill sources are versioned here. They are excluded from company
imports and do not grant company agents deployment permissions.

## Parallel operations

Inspect the current company with `status`, inspect an exact task with `explain`,
and recover a stopped test attempt with the saved `reset-test` workflow. Runtime
qualification includes actual three-task EFS ownership and native SSH handoff;
local tests alone do not authorize activation. [Operator procedures][operations]
cover pool binding, qualification and recovery. Contributor checks are in
[AGENTS.md][]. Versioned release receipts record what actually passed.

[AGENTS.md]: AGENTS.md
[DESIGN.md]: DESIGN.md
[operations]: operators/OPERATIONS.md
[the hibernation record]: docs/2026-12-04_hibernate-aoc-effort.md
