"""reconcile()/admit()/tick() must each call exactly the phases they own.
Regression for 2026-12-02: the two-routine split only separated prose, not
code -- both routines called the same tick(), sharing one lock/checkout,
which stalled the live company. Phases are tested as black boxes here since
test_parallel_controller.py already exercises their internals via tick()."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/aoc-runtime/scripts"))
from parallel_controller import ParallelController

OWNER = {"company": "company", "generation": "gen"}


class Api:
    def __init__(self):
        self.finished = []

    def request(self, method, path, body=None):
        if method == "GET" and path.endswith("/agents"):
            return []
        raise AssertionError((method, path))

    def document(self, task, key):
        return None, None

    def put_document(self, task, key, value):
        self.docs = getattr(self, "docs", {})
        self.docs[task, key] = value

    def finish(self, task, agent, company):
        self.finished.append((task, agent, company))


class Site:
    account = "account"


class SplitDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.api = Api()
        self.ctl = ParallelController(self.api, None, Site(), OWNER, "cto", self.tmp.name, "project")

    def test_reconcile_never_admits(self):
        with patch.object(self.ctl, "_reconcile_phase", return_value=(["2018/01"], False, {})) as reconcile_phase, \
             patch.object(self.ctl, "_admit_phase") as admit_phase:
            result = self.ctl.reconcile("task")
        reconcile_phase.assert_called_once()
        admit_phase.assert_not_called()
        self.assertEqual(result["outcome"], "reconciled")
        self.assertEqual(result["days"], ["2018/01"])
        self.assertEqual(result["failures"], {})
        self.assertEqual(self.api.finished, [("task", "cto", "company")])

    def test_admit_never_reconciles(self):
        with patch.object(self.ctl, "_admit_phase", return_value=["2018/09"]) as admit_phase, \
             patch.object(self.ctl, "_reconcile_phase") as reconcile_phase, \
             patch.object(self.ctl.store, "snapshot", return_value={}):
            result = self.ctl.admit("task")
        admit_phase.assert_called_once()
        reconcile_phase.assert_not_called()
        self.assertEqual(result["outcome"], "dispatched")
        self.assertEqual(result["days"], ["2018/09"])
        self.assertEqual(self.api.finished, [("task", "cto", "company")])

    def test_legacy_tick_still_calls_both_phases_in_order(self):
        calls = []
        with patch.object(self.ctl, "_reconcile_phase", side_effect=lambda: calls.append("reconcile") or ([], False, {})), \
             patch.object(self.ctl, "_admit_phase", side_effect=lambda: calls.append("admit") or []), \
             patch.object(self.ctl.store, "snapshot", return_value={}):
            self.ctl.tick("task")
        self.assertEqual(calls, ["reconcile", "admit"])
        self.assertEqual(self.api.finished, [("task", "cto", "company")])

    def test_reconcile_and_admit_each_finish_exactly_once(self):
        with patch.object(self.ctl, "_reconcile_phase", return_value=([], False, {})), \
             patch.object(self.ctl, "_admit_phase", return_value=[]), \
             patch.object(self.ctl.store, "snapshot", return_value={}):
            self.ctl.reconcile("task-a")
            self.ctl.admit("task-b")
        self.assertEqual(self.api.finished, [("task-a", "cto", "company"), ("task-b", "cto", "company")])


if __name__ == "__main__":
    unittest.main()
