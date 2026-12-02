"""sync_routine must keep exactly the routines today's package describes,
archiving (never deleting) any routine left over from a prior mode switch."""
from pathlib import Path
import itertools
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "operators"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/aoc-runtime/scripts"))
from company import sync_routine
from common import Blocked

ADMISSION = "tasks/day-admission/TASK.md"
RECONCILIATION = "tasks/day-reconciliation/TASK.md"
FILES = {
    ADMISSION: "---\nname: Day admission\nslug: day-admission\n---\nAdmit new days only.\n",
    RECONCILIATION: "---\nname: Day reconciliation\nslug: day-reconciliation\n---\nReconcile in-flight days.\n",
}


class FakeApi:
    def __init__(self, routines):
        self.routines = {r["id"]: r for r in routines}
        self.ids = itertools.count(100)
        self.calls = []

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/companies/company/agents":
            return [{"id": "cto-1", "name": "CTO"}]
        if method == "GET" and path == "/companies/company/routines":
            return list(self.routines.values())
        if method == "POST" and path == "/companies/company/routines":
            new_id = f"r{next(self.ids)}"
            self.routines[new_id] = {"id": new_id, "title": body["title"], "status": body["status"],
                "triggers": []}
            return self.routines[new_id]
        if method == "PATCH" and path.startswith("/routines/"):
            rid = path.rsplit("/", 1)[1]
            self.routines[rid].update(body)
            return self.routines[rid]
        if method == "GET" and path.startswith("/routines/"):
            return self.routines[path.rsplit("/", 1)[1]]
        if method == "POST" and path.endswith("/triggers"):
            rid = path.split("/")[2]
            trigger = {"id": f"t{next(self.ids)}", **body}
            self.routines[rid].setdefault("triggers", []).append(trigger)
            return trigger
        if method == "PATCH" and path.startswith("/routine-triggers/"):
            return body
        raise AssertionError(f"unexpected call {method} {path}")


class SyncRoutineTests(unittest.TestCase):
    def test_fresh_company_creates_both_routines(self):
        api = FakeApi([])
        result = sync_routine(api, "company", FILES)
        titles = {api.routines[rid]["title"] for rid in result["routines"]}
        self.assertEqual(titles, {"Day admission", "Day reconciliation"})
        for rid in result["routines"]:
            self.assertEqual(len(api.routines[rid]["triggers"]), 1)

    def test_legacy_single_routine_is_archived_not_deleted_on_split(self):
        api = FakeApi([{"id": "legacy", "title": "Parallel day selection", "status": "active",
            "triggers": [{"id": "legacy-trigger", "enabled": True}]}])
        result = sync_routine(api, "company", FILES)
        self.assertEqual(api.routines["legacy"]["status"], "archived")
        self.assertEqual(len(result["routines"]), 2)
        self.assertNotIn("legacy", result["routines"])

    def test_rerun_is_idempotent_and_reuses_existing_routines_by_title(self):
        api = FakeApi([])
        first = sync_routine(api, "company", FILES)
        second = sync_routine(api, "company", FILES)
        self.assertEqual(set(first["routines"]), set(second["routines"]))
        self.assertEqual(second["duplicatesArchived"], 0)

    def test_duplicate_same_title_routines_are_deduplicated(self):
        api = FakeApi([
            {"id": "old1", "title": "Day admission", "status": "active", "createdAt": "1",
                "triggers": [{"id": "tr1", "enabled": True}]},
            {"id": "old2", "title": "Day admission", "status": "active", "createdAt": "2",
                "triggers": [{"id": "tr2", "enabled": True}]},
        ])
        result = sync_routine(api, "company", FILES)
        self.assertIn("old1", result["routines"])
        self.assertEqual(api.routines["old2"]["status"], "archived")
        self.assertEqual(result["duplicatesArchived"], 1)


if __name__ == "__main__":
    unittest.main()
