"""Board-only maintenance and declarative runtime bindings."""
import json
from pathlib import Path
import time

from common import Blocked
from package import AGENTS

NAMES = dict(zip(AGENTS, ("CTO", "Problem Gatherer", "Problem Solver", "Problem Submitter")))


def inventory(api, company):
    return {"company": api.request("GET", "/companies/" + company),
        "agents": api.request("GET", f"/companies/{company}/agents"),
        "routines": api.request("GET", f"/companies/{company}/routines"),
        "liveRuns": api.request("GET", f"/companies/{company}/live-runs")}


def quiesce(api, company, timeout=1800, poll=10):
    state = inventory(api, company)
    for routine in state["routines"]:
        for trigger in routine.get("triggers", []):
            api.request("PATCH", "/routine-triggers/" + trigger["id"], {"enabled": False})
        if routine["status"] != "archived":
            api.request("PATCH", "/routines/" + routine["id"], {"status": "paused"})
    deadline = time.monotonic() + timeout
    for agent in state["agents"]:
        if agent["status"] == "terminated":
            continue
        # Pausing an agent mid-run cancels that run; on an SSH/remote
        # environment the cancelled run's lease gets no termination receipt,
        # and Paperclip's own stop-check can then never prove the remote
        # process died -- the agent is stuck in lifecycleState "pausing"
        # forever, with no API/CLI lever to clear it (upstream paperclipai/
        # paperclip#16346, unfixed as of 2026-11-25: PR #20766 open but not
        # merged). Never pause a "running" agent; wait for it to go idle on
        # its own first, even if that means waiting out a long Solver run.
        # Re-fetch live status right before deciding, not the stale
        # inventory() snapshot: an earlier agent's own wait loop can take
        # a long time, during which THIS agent can transition idle ->
        # running before its turn comes up. Checking the snapshot alone
        # reopens the exact race this function exists to close.
        agent = api.request("GET", "/agents/" + agent["id"])
        while agent["status"] == "running":
            if time.monotonic() > deadline:
                raise Blocked("Agent still running after the wait timeout; "
                    "pausing it now would risk an unrecoverable stuck lifecycle "
                    "(see AGENTS.md's stuck-pausing note) -- wait longer or retry later")
            time.sleep(poll)
            agent = api.request("GET", "/agents/" + agent["id"])
        if agent["status"] not in ("paused", "terminated"):
            api.request("POST", f"/agents/{agent['id']}/pause", {})
    assert_quiet(api, company)


def assert_quiet(api, company):
    state = inventory(api, company)
    if state["liveRuns"]:
        raise Blocked("Live runs remain; wait for drain before retrying")
    if any(a["status"] not in ("paused", "terminated") for a in state["agents"]):
        raise Blocked("All agents must be paused")
    if any(r["status"] == "active" or any(t["enabled"] for t in r.get("triggers", []))
           for r in state["routines"]):
        raise Blocked("Disable schedules as well as pausing agents")
    return state


def bind(api, company, environment, generation, release, account):
    state = assert_quiet(api, company)
    active = [a for a in state["agents"] if a["status"] != "terminated"]
    if {a["name"] for a in active} != set(NAMES.values()) or len(active) != 4:
        raise Blocked("Expected exactly four intended roles; retire obsolete agents first")
    env_row = api.request("GET", "/environments/" + environment)
    # adapterConfig.cwd is read by TWO independent Paperclip subsystems with
    # incompatible expectations for a remote (ssh) agent:
    #   - the adapter's own remote execution/test path uses it VERBATIM as
    #     the working directory on the REMOTE host (resolveAdapterExecutionTargetCwd
    #     in packages/adapter-utils/execution-target.ts: a non-empty
    #     configuredCwd is returned as-is, never remapped).
    #   - the server's own heartbeat/run setup (resolveAnchorWorkspaceForRun
    #     in server/src/services/heartbeat/workspaces.ts) ALSO reads the same
    #     field and fs.mkdir()'s it as a LOCAL anchor directory on the
    #     Paperclip SERVER's own filesystem, for session/workspace tracking,
    #     regardless of the agent's execution environment.
    # No single literal path satisfies both: the local instructions-bundle
    # path (/paperclip/instances/...) fails remotely (EACCES on the remote
    # host, surfaced only as a generic, unlogged lifecycle "unclassified"
    # failure); remoteWorkspacePath (/workspaces/agents) fails locally
    # (EACCES mkdir '/workspaces' on the Paperclip server itself, surfaced as
    # heartbeat errorCode "setup_failed"/"EACCES" during real task dispatch).
    # Both subsystems have a correct, independent fallback when cwd is EMPTY
    # (adapterExecutionTargetRemoteCwd uses the environment's own remote cwd;
    # resolveAnchorWorkspaceForRun materializes its own local task/agent
    # directory) -- so for a remote environment, leave cwd unset entirely
    # rather than forcing either literal value. Root-caused 2026-11-25.
    is_remote_environment = env_row.get("driver") not in (None, "local")
    shared = {}
    for agent in active:
        config = api.request("GET", "/agents/" + agent["id"] + "/configuration")
        for key, value in config["adapterConfig"].get("env", {}).items():
            if key in ("GH_TOKEN", "AOC_SESSION", "OPENROUTER_API_KEY") and value.get("type") == "secret_ref":
                shared.setdefault(key, value)
    for agent in active:
        role = next(key for key, value in NAMES.items() if value == agent["name"])
        path = "/agents/" + agent["id"]
        config = api.request("GET", path + "/configuration")
        adapter = config["adapterConfig"]
        bundle = api.request("GET", path + "/instructions-bundle")
        instructions = bundle.get("resolvedEntryPath") or adapter.get("instructionsFilePath")
        if not instructions or not instructions.startswith("/"):
            raise Blocked("Import must materialize a managed instruction bundle first")
        # PATCH merges adapterConfig rather than replacing it wholesale, so
        # omitting cwd would leave a stale value in place -- clear it
        # explicitly with an empty string (both consuming Paperclip
        # subsystems treat an empty/blank cwd as "unset", never "/").
        adapter["cwd"] = "" if is_remote_environment else str(Path(instructions).parent)
        adapter["instructionsFilePath"] = instructions
        adapter["command"] = "/usr/local/bin/aoc-cto" if role == "cto" else "/usr/local/bin/aoc-opencode"
        env = adapter.setdefault("env", {})
        for key in ("GH_TOKEN", "AOC_SESSION"):
            if not env.get(key) and key in shared:
                env[key] = shared[key]
        if role == "problem-solver":
            env.pop("AOC_SESSION", None)
        # PATCH replaces env; preserve all existing bindings and redacted values.
        values = {"AOC_ROLE": role, "AOC_GENERATION": generation, "AOC_RELEASE": release,
            "AOC_ACCOUNT": account, "AOC_PAPERCLIP_API_URL": api.base,
            "AOC_WORKSPACE_ROOT": "/workspaces/aoc", "JAVA_HOME": "/opt/java"}
        parallel = (config.get('metadata') or {}).get('aoc') or {}
        if parallel.get('parallelDays') and parallel.get('projectId'):
            values.update(AOC_PARALLEL_DAYS=str(parallel['parallelDays']),
                AOC_YEAR=str(parallel['year']), AOC_END_DAY=str(parallel['endDay']),
                AOC_PROJECT_ID=parallel['projectId'],
                AOC_ENVIRONMENTS=json.dumps(parallel['workerEnvironments']))
        for key in ("AOC_REPO_DIR", "AOC_COMPANY_PACKAGE_DIR", "AOC_CYCLE_STARTED_AT"):
            env.pop(key, None)
        env.update({k: {"type": "plain", "value": v} for k, v in values.items()})
        api.request("PATCH", path, {"expectedConfigurationRevision": config["configurationRevision"],
            "defaultEnvironmentId": environment, "runner": "legacy", "adapterConfig": adapter,
            "metadata": {**(config.get("metadata") or {}), "aoc": {
                **((config.get("metadata") or {}).get("aoc") or {}),
                "generation": generation, "release": release, "account": account}}})
        saved = api.request("GET", path + "/configuration")
        if saved.get("defaultEnvironmentId") != environment or saved["adapterConfig"].get("cwd") != adapter.get("cwd"):
            raise Blocked("Agent binding readback failed")


def verify(api, company):
    state = assert_quiet(api, company)
    agents = [a for a in state["agents"] if a["status"] != "terminated"]
    if len(agents) != 4 or {a["name"] for a in agents} != set(NAMES.values()):
        raise Blocked("Imported roster mismatch")
    routines = [r for r in state["routines"] if r["status"] != "archived"]
    if len(routines) == 1:
        routine = api.request("GET", "/routines/" + routines[0]["id"])
        triggers = routine.get("triggers", [])
        cron = "* * * * *" if routine.get("title") == "Parallel day selection" else "0 * * * *"
        if len(triggers) != 1 or triggers[0].get("cronExpression") != cron or triggers[0].get("timezone") != "UTC":
            raise Blocked("Daily trigger is missing or malformed")
        schedule = cron + " UTC"
    elif len(routines) == 2:
        if {r["title"] for r in routines} != {"Day admission", "Day reconciliation"}:
            raise Blocked("Unexpected pair of selection routines")
        for row in routines:
            routine = api.request("GET", "/routines/" + row["id"])
            triggers = routine.get("triggers", [])
            if (len(triggers) != 1 or triggers[0].get("cronExpression") != "* * * * *"
                    or triggers[0].get("timezone") != "UTC"):
                raise Blocked("Daily trigger is missing or malformed")
        schedule = "* * * * * UTC (admission + reconciliation)"
    else:
        raise Blocked("Expected one or two selection routines")
    for agent in agents:
        config = api.request("GET", "/agents/" + agent["id"] + "/configuration")
        if not config.get("defaultEnvironmentId"):
            raise Blocked("Agent environment not bound")
        if config.get("runtimeConfig", {}).get("heartbeat", {}).get("enabled"):
            raise Blocked("Interval heartbeat must be disabled")
        env = config["adapterConfig"].get("env", {})
        parallel = (config.get('metadata') or {}).get('aoc') or {}
        if parallel.get('parallelDays'):
            expected_slots = 1 if agent['name'] == 'Problem Submitter' else parallel['parallelDays']
            if config.get('runtimeConfig',{}).get('heartbeat',{}).get('maxConcurrentRuns') != expected_slots:
                raise Blocked('Parallel agent slot configuration drift')
            for key in ('AOC_PARALLEL_DAYS','AOC_PROJECT_ID','AOC_ENVIRONMENTS'):
                if not env.get(key):raise Blocked('Missing parallel binding: '+key)
        for key in ("AOC_PAPERCLIP_API_KEY", "GH_TOKEN", "AOC_RELEASE", "AOC_ACCOUNT"):
            if not env.get(key):
                raise Blocked("Missing required agent binding: " + key)
        if agent["name"] != "Problem Solver" and not env.get("AOC_SESSION"):
            raise Blocked("Missing site account credential")
        if agent["name"] == "Problem Solver" and not env.get("OPENROUTER_API_KEY"):
            raise Blocked("Solver model credential is not bound")
    return {"company": company, "roles": 4, "schedule": schedule, "paused": True,
            "runtimeQualification": "required: probe, release hashes, authenticated Git, template tests"}


def sync_instructions(api, company, files):
    agents = api.request("GET", f"/companies/{company}/agents")
    by_name = {a["name"]: a for a in agents}
    for slug, name in NAMES.items():
        path = f"/agents/{by_name[name]['id']}/instructions-bundle/file"
        desired = files[f"agents/{slug}/AGENTS.md"].split("\n---\n", 1)[1].lstrip()
        current = api.request("GET", path + "?path=AGENTS.md")
        if current["content"] != desired:
            api.request("PUT", path, {"path": "AGENTS.md", "content": desired,
                "baseRevisionId": (current.get("revision") or {}).get("id"),
                "clearLegacyPromptTemplate": True})
        saved = api.request("GET", path + "?path=AGENTS.md")
        if saved["content"] != desired:
            raise Blocked("Canonical agent instruction readback failed")
    return {"instructions": "canonical revisions verified for four roles"}


# Every selection-routine title this package has ever produced, across every
# mode/split. A routine carrying one of these titles that today's package no
# longer produces is a leftover from a prior mode switch and gets archived,
# never deleted (e.g. the single "Parallel day selection" routine replaced by
# the "Day admission" / "Day reconciliation" split).
KNOWN_SELECTION_TITLES = {"Daily next-day selection", "Parallel day selection",
    "Day admission", "Day reconciliation"}


def sync_routine(api, company, files):
    rows = api.request("GET", f"/companies/{company}/routines")
    task_paths = sorted(p for p in files if p.startswith("tasks/") and p.endswith("/TASK.md"))
    parallel = task_paths != ["tasks/daily-selection/TASK.md"]
    cron = "* * * * *" if parallel else "0 * * * *"
    agents = api.request("GET", f"/companies/{company}/agents")
    cto = next(a for a in agents if a["name"] == "CTO")
    synced, duplicates_archived, known_titles = [], 0, set()
    for task_path in task_paths:
        frontmatter, body = files[task_path].split("\n---\n", 1)
        title = next(line for line in frontmatter.splitlines() if line.startswith("name:")).split(":", 1)[1].strip()
        known_titles.add(title)
        candidates = sorted([r for r in rows if r["title"] == title and r["status"] != "archived"],
                            key=lambda r: r.get("createdAt", r["id"]))
        desired = {"title": title, "status": "paused", "assigneeAgentId": cto["id"],
            "description": body.lstrip(),
            "concurrencyPolicy": "coalesce_if_active", "catchUpPolicy": "skip_missed"}
        if candidates:
            routine = api.request("PATCH", "/routines/" + candidates[0]["id"], desired)
            for duplicate in candidates[1:]:
                for trigger in duplicate.get("triggers", []):
                    api.request("PATCH", "/routine-triggers/" + trigger["id"], {"enabled": False})
                api.request("PATCH", "/routines/" + duplicate["id"], {"status": "archived"})
            duplicates_archived += len(candidates[1:])
        else:
            routine = api.request("POST", f"/companies/{company}/routines", desired)
        routine = api.request("GET", "/routines/" + routine["id"])
        triggers = routine.get("triggers", [])
        desired_trigger = {"enabled": False, "cronExpression": cron, "timezone": "UTC"}
        if len(triggers) > 1:
            raise Blocked("Multiple triggers on canonical routine; disable/reconcile explicitly")
        if triggers:
            api.request("PATCH", "/routine-triggers/" + triggers[0]["id"], desired_trigger)
        else:
            api.request("POST", "/routines/" + routine["id"] + "/triggers", {"kind": "schedule", **desired_trigger})
        synced.append(routine["id"])
    for row in rows:
        if row["title"] in KNOWN_SELECTION_TITLES and row["title"] not in known_titles and row["status"] != "archived":
            for trigger in row.get("triggers", []):
                api.request("PATCH", "/routine-triggers/" + trigger["id"], {"enabled": False})
            api.request("PATCH", "/routines/" + row["id"], {"status": "archived"})
    return {"routines": synced, "duplicatesArchived": duplicates_archived}
