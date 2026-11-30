---
name: switch-model
description: >
  Switch an AoC Solver agent to a different model, both live in Paperclip and
  in the checked-in pcc-aoc-solver-scala package. Use when the user asks to
  switch/change the solver model, "use DeepSeek V4 Pro again", "move off the
  free model", "switch model", or mentions a rate limit / model comparison as
  the reason for a model change. Do not use for creating or replacing agents
  (deploy-aoc-company / replace-stuck-agent) or for rebuilding the runtime
  image (deploy-aoc-runtime-image).
---

# Switch the AoC solver model

A model switch has **two halves**. Doing only one is a bug:

- **Live**: PATCH the running agent's `adapterConfig.model` in Paperclip.
- **Durable**: update `.paperclip.yaml`, the model-history docs, and the test
  in this repo, so a reimport does not silently put the old model back.

The historical `.paperclip/releases/*.json` and `.paperclip/operations/*.json`
snapshots are records of past deployments. **Never rewrite them.** Neither are
the older rows in `README.md`'s "Solver model history" table.

## Step 0 — Pin down the target

Ask/confirm the exact OpenRouter model id before touching anything. Known ids
in this project:

| Model | Id |
| --- | --- |
| DeepSeek V4 Pro (current solver) | `openrouter/deepseek/deepseek-v4-pro-0813` |
| DeepSeek V4 Flash (CTO/gatherer/submitter) | `openrouter/deepseek/deepseek-v4-flash-0731` |
| Nemotron 3 Ultra free (previous solver) | `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free` |

If the user says "DeepSeek V4 Pro" without an id, use the dated snapshot above
unless they explicitly ask for the undated alias. Record the reason for the
switch (rate limit, cost, quality comparison, etc.) — it belongs in the README.

Free-model rate limits are per account/provider, not per agent: extra API keys
or another free model do not bypass OpenRouter's daily cap. If the trigger was
`free-models-per-day-*`, say so explicitly in the docs.

## Step 1 — Resolve the live company and agent

Do not hardcode agent ids; replacements change them. Discover them:

```bash
export PAPERCLIP_API_BASE=https://paperclip.tritsch.org

# Active company is "AoC Solver - Scala" (prefix AOCAAAA, id
# 61fdfdaf-9385-4c0c-a3df-dbe63e3fef33 as of 2026-11-30); verify, don't assume.
paperclipai company list --api-base "$PAPERCLIP_API_BASE" --json

export COMPANY_ID=61fdfdaf-9385-4c0c-a3df-dbe63e3fef33
export ROLE=problem-solver       # .paperclip.yaml key: cto | problem-gatherer | problem-solver | problem-submitter

export AGENT_ID=$(paperclipai agent list -C "$COMPANY_ID" \
  --api-base "$PAPERCLIP_API_BASE" --json | python3 -c '
import json, sys
rows = json.load(sys.stdin)
role = "problem-solver"
hits = [a for a in rows if a.get("urlKey") == role or a.get("name") == "Problem Solver"]
if len(hits) != 1:
    raise SystemExit(f"expected one active {role} agent, got {len(hits)}")
print(hits[0]["id"])')
```

`agent list` excludes terminated agents, so this finds the active one after a
replacement.

## Step 2 — Read the current live configuration

Use `agent configuration`, **not** `agent get`: only `configuration` includes
`configurationRevision`, which is needed for a safe PATCH.

```bash
paperclipai agent configuration "$AGENT_ID" \
  --api-base "$PAPERCLIP_API_BASE" --json | python3 -m json.tool | head -40
```

Plain `env` values come back as `***REDACTED***`; that is expected and is safe
to send back verbatim — the server restores the stored values. Secret refs
must be preserved as `{"type": "secret_ref", "secretId": ..., "version": ...}`.

## Step 3 — Patch the live model

Send the **whole** `adapterConfig` with only `model` changed, set
`replaceAdapterConfig: true`, and include the revision read in step 2. Do not
hand-write a partial config: it is easy to drop env bindings or secret refs
(the solver currently has 11 env entries, 3 of them secret refs).

```bash
export MODEL=openrouter/deepseek/deepseek-v4-pro-0813

python3 - "$AGENT_ID" "$MODEL" <<'PY'
import json, os, subprocess, sys

agent_id, model = sys.argv[1], sys.argv[2]
base = os.environ["PAPERCLIP_API_BASE"]

def cli(*args):
    return subprocess.check_output(
        ["paperclipai", *args, "--api-base", base], text=True)

cfg = json.loads(cli("agent", "configuration", agent_id, "--json"))
adapter = dict(cfg["adapterConfig"])
old = adapter.get("model")
if old == model:
    raise SystemExit(f"already on {model}; nothing to do")
adapter["model"] = model
payload = {
    "adapterConfig": adapter,
    "replaceAdapterConfig": True,
    "expectedConfigurationRevision": cfg["configurationRevision"],
}
subprocess.run(
    ["paperclipai", "agent", "update", agent_id,
     "--payload-json", json.dumps(payload), "--api-base", base, "--json"],
    check=True)
print(f"{old} -> {model}")
PY
```

Why the two extra fields:

- `replaceAdapterConfig: true` makes the patch an explicit full replacement,
  matching how Paperclip's own UI saves adapter config.
- `expectedConfigurationRevision` makes a concurrent config edit fail the PATCH
  instead of being silently overwritten.

## Step 4 — Verify the live switch

```bash
paperclipai agent configuration "$AGENT_ID" \
  --api-base "$PAPERCLIP_API_BASE" --json | python3 -c '
import json, sys
d = json.load(sys.stdin)
print(d["adapterConfig"]["model"], d["configurationRevision"])
print("env entries:", len(d["adapterConfig"]["env"]))'
```

Check that the model is the target, the revision changed, and the env/secret
refs survived. An old `errorReason` (e.g. `Rate limit exceeded:
free-models-per-day-high-balance.`) often remains after the switch — that is a
stale field, not evidence the switch failed. Clearing it is a separate action
via `POST /api/agents/:id/clear-error` (not exposed by the CLI); do not confuse
the two.

## Step 5 — Make it durable in this repo

Work from the repository root, `pcc-aoc-solver-scala/`.

1. `.paperclip.yaml`: change the `adapter.config.model` under the target role
   (usually `agents.problem-solver`) to the exact same id as live.
2. `tests/test_operators.py`: in `ManifestTest`, rename/update
   `test_solver_uses_deepseek_v4_pro` (or the equivalent test for the role) to
   assert the new model string.
3. `README.md` → "Solver model history": add or split a row with the effective
   date and add a one-sentence note explaining why. Keep the old rows as
   history. Example from 2026-11-30:

   ```markdown
   | 2017 Day 01–14 (until 2026-11-30) | NVIDIA Nemotron 3 Ultra (`...:free`) |
   | 2017 Day 14 onward (from 2026-11-30) | DeepSeek (`openrouter/deepseek/deepseek-v4-pro-0813`) |

   On 2026-11-30 the live Problem Solver was switched back to DeepSeek V4 Pro
   after the Nemotron free variant hit OpenRouter's daily free-model quota.
   ```

4. Search for other **current-state** claims and update them:

   ```bash
   grep -R -n "$OLD_MODEL" --exclude-dir=.git --exclude-dir=.paperclip .
   ```

   `docs/2026-11-30_parallel-solver-plan.md` §1.3 describes the current
   manifest and has needed updating before. Hits in `README.md` history are
   intentional; hits under `.paperclip/` are ignored local snapshots.

## Step 6 — Verify the repo change

```bash
python3 -m py_compile tests/test_operators.py
python3 -m unittest discover -s tests -v
git diff --check
```

Only run the full suite when Python changed; for a docs/manifest-only tweak,
`git diff --check` plus the targeted assertion is enough.

## Step 7 — Commit and push

Match the repo's short commit style and explain **why**, not just which files:

```bash
git add -A
git commit -m "Keep checked-in solver config aligned with the live DeepSeek switch"
git push
```

Confirm with `git status --short --branch` that the tree is clean and tracking
`origin/main`. If the user only asked for the live switch and did not mention
committing, ask before pushing.

## Gotchas

- Editing `.paperclip.yaml` alone does **not** change the running agent.
- Patching live alone does **not** survive the next company reimport.
- `agent get` omits `configurationRevision`; use `agent configuration`.
- `adapterConfig.env` is replaced as a whole map. Round-trip the config from
  GET; never build it from scratch.
- Do not treat a stale `errorReason` as a failed switch; verify the model and
  revision instead.
- Model ids are exact strings: `deepseek-v4-pro-0813` is not
  `deepseek-v4-pro`, and the free aliases have a `:free` suffix.
