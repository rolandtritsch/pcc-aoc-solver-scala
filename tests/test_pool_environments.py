"""pool_environments() must generalize past the historical hardcoded 3,
binding exactly `size` distinct worker environments to `size` healthy tasks."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "operators"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/aoc-runtime/scripts"))
from parallel import pool_environments
from common import Blocked

COMPANY = "company"
BASE_CONFIG = {"privateKeySecretRef": "secret", "knownHosts": "pinnedhost ssh-ed25519 AAAA\n",
    "port": 22, "username": "paperclip", "remoteWorkspacePath": "/workspaces/agents"}


class FakeInfra:
    def __init__(self, tasks):
        self.tasks = tasks

    def aws(self, *args):
        if args[:2] == ("ecs", "list-tasks"):
            return {"taskArns": [t["taskArn"] for t in self.tasks]}
        if args[:2] == ("ecs", "describe-tasks"):
            return {"tasks": self.tasks}
        raise AssertionError(f"unexpected aws call {args}")


def task(n, healthy=True):
    return {"taskArn": f"arn:task{n}", "lastStatus": "RUNNING" if healthy else "PENDING",
        "healthStatus": "HEALTHY" if healthy else "UNKNOWN",
        "containers": [{"networkInterfaces": [{"privateIpv4Address": f"10.0.0.{n}"}]}]}


class FakeApi:
    def __init__(self):
        self.environments = {}
        self.probed = []

    def request(self, method, path, body=None):
        if path == f"/companies/{COMPANY}":
            return {"id": COMPANY}
        if path == f"/companies/{COMPANY}/agents":
            return []
        if path == f"/companies/{COMPANY}/routines":
            return []
        if path == f"/companies/{COMPANY}/live-runs":
            return []
        if path == "/environments/base":
            return {"id": "base", "config": BASE_CONFIG}
        if method == "GET" and path == f"/companies/{COMPANY}/environments":
            return list(self.environments.values())
        if path.startswith("/environments/") and "/probe" in path:
            eid = path.split("/")[2]
            self.probed.append(eid)
            return {"ok": True}
        if method == "POST" and path == f"/companies/{COMPANY}/environments":
            eid = f"env{len(self.environments)}"
            row = {"id": eid, **body}
            self.environments[eid] = row
            return row
        if method == "PATCH" and path.startswith("/environments/"):
            eid = path.split("/")[2].split("?")[0]
            self.environments[eid].update(body)
            return self.environments[eid]
        raise AssertionError(f"unexpected call {method} {path}")


class PoolEnvironmentsTests(unittest.TestCase):
    def test_binds_five_distinct_environments_to_five_healthy_tasks(self):
        api = FakeApi()
        infra = FakeInfra([task(i) for i in range(5)])
        result = pool_environments(api, infra, COMPANY, "base", size=5)
        self.assertEqual(len(result), 5)
        self.assertEqual({r["slot"] for r in result}, set(range(5)))
        self.assertEqual({r["task"] for r in result}, {f"arn:task{i}" for i in range(5)})
        self.assertEqual(len(api.environments), 5)

    def test_wrong_task_count_for_requested_size_blocks(self):
        api = FakeApi()
        infra = FakeInfra([task(i) for i in range(3)])
        with self.assertRaises(Blocked):
            pool_environments(api, infra, COMPANY, "base", size=5)

    def test_unhealthy_task_blocks_even_at_right_count(self):
        api = FakeApi()
        infra = FakeInfra([task(0), task(1, healthy=False), task(2)])
        with self.assertRaises(Blocked):
            pool_environments(api, infra, COMPANY, "base", size=3)

    def test_invalid_size_is_rejected(self):
        api = FakeApi()
        infra = FakeInfra([])
        for bad in (0, -1, 51, "10"):
            with self.assertRaises(Blocked):
                pool_environments(api, infra, COMPANY, "base", size=bad)

    def test_rerun_at_same_size_retains_previous_slot_task_mapping(self):
        api = FakeApi()
        infra = FakeInfra([task(i) for i in range(5)])
        first = pool_environments(api, infra, COMPANY, "base", size=5)
        second = pool_environments(api, infra, COMPANY, "base", size=5, previous=first)
        self.assertEqual(first, second)
        self.assertEqual(len(api.environments), 5)

    def test_default_size_still_three_for_backward_compatibility(self):
        api = FakeApi()
        infra = FakeInfra([task(i) for i in range(3)])
        result = pool_environments(api, infra, COMPANY, "base")
        self.assertEqual(len(result), 3)


if __name__ == "__main__":
    unittest.main()
