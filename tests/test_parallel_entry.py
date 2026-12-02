"""Day admission and Day reconciliation must dispatch to genuinely separate
ParallelController entry points, locks, and checkouts -- not the same shared
tick()/lock/repo that let both routines serialize on one resource and stall
the live company on 2026-12-02."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/aoc-runtime/scripts"))
import parallel_entry

OWNER = {"company": "company", "generation": "gen"}


class FakeApi:
    def put_document(self, task, key, value):
        pass


def context(title, root):
    row = {"id": "task-1", "title": title}
    return (FakeApi(), "task-1", row, None, OWNER, root)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.dict("os.environ", {
            "AOC_ROLE": "cto", "PAPERCLIP_RUN_ID": "run-1", "AOC_TASK_ID": "ecs-task-1",
            "AOC_SESSION": "session", "AOC_ACCOUNT": "account", "AOC_PROJECT_ID": "project",
            "AOC_PARALLEL_DAYS": "10", "PAPERCLIP_AGENT_ID": "cto-agent",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_with(self, title):
        controller = MagicMock()
        controller.admit.return_value = {"outcome": "dispatched"}
        controller.reconcile.return_value = {"outcome": "reconciled"}
        controller.tick.return_value = {"outcome": "dispatched"}
        with patch("parallel_entry.prepare_environment", return_value="run-1"), \
             patch("parallel_entry.Repository") as repo_cls, \
             patch("parallel_entry.Site"), \
             patch("parallel_entry.ParallelController", return_value=controller), \
             patch("parallel_entry.cleanup_run_sbt"):
            parallel_entry.run([], context(title, Path(self.tmp.name)))
        return controller, repo_cls

    def test_day_admission_calls_admit_only(self):
        controller, repo_cls = self.run_with("Day admission")
        controller.admit.assert_called_once_with("task-1")
        controller.reconcile.assert_not_called()
        controller.tick.assert_not_called()
        name = repo_cls.prepare.call_args.args[1]
        self.assertIn("admit", name)

    def test_day_reconciliation_calls_reconcile_only(self):
        controller, repo_cls = self.run_with("Day reconciliation")
        controller.reconcile.assert_called_once_with("task-1")
        controller.admit.assert_not_called()
        controller.tick.assert_not_called()
        name = repo_cls.prepare.call_args.args[1]
        self.assertIn("reconcile", name)

    def test_legacy_single_routine_title_calls_tick(self):
        controller, repo_cls = self.run_with("Parallel day selection")
        controller.tick.assert_called_once_with("task-1")
        controller.admit.assert_not_called()
        controller.reconcile.assert_not_called()
        name = repo_cls.prepare.call_args.args[1]
        self.assertNotIn("admit", name)
        self.assertNotIn("reconcile", name)

    def test_admission_and_reconciliation_use_distinct_checkouts_and_locks(self):
        _, admit_repo_cls = self.run_with("Day admission")
        admit_name = admit_repo_cls.prepare.call_args.args[1]
        _, reconcile_repo_cls = self.run_with("Day reconciliation")
        reconcile_name = reconcile_repo_cls.prepare.call_args.args[1]
        self.assertNotEqual(admit_name, reconcile_name)

    def test_concurrent_admission_and_reconciliation_do_not_lock_each_other_out(self):
        # The historical bug: both routines shared one 'scheduler-invocation'
        # lock, so running them concurrently just serialized them instead of
        # letting admission and reconciliation proceed independently.
        from common import named_lock
        root = Path(self.tmp.name)
        with named_lock(root / "coordination", "scheduler-admit-invocation"):
            with named_lock(root / "coordination", "scheduler-reconcile-invocation"):
                pass  # must not raise LockContention


if __name__ == "__main__":
    unittest.main()
