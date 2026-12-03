"""Real /proc-based process-kill behavior for cleanup_run_sbt/cleanup_stale_sbt.

A fake 'java' process is a sleep binary exec'd via a symlink named java --
Linux sets /proc/<pid>/comm from the execve() filename argument, not the
resolved target, so this reliably matches the real matching logic without
needing an actual JVM.
"""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'skills/aoc-runtime/scripts'))
from common import cleanup_run_sbt, cleanup_stale_sbt


class FakeSbt:
    def __init__(self, run_id, server_dir):
        self.tmp = tempfile.TemporaryDirectory()
        fake_java = Path(self.tmp.name) / 'java'
        fake_java.symlink_to('/bin/bash')
        env = dict(os.environ)
        if run_id is not None:
            env['PAPERCLIP_RUN_ID'] = run_id
        if server_dir is not None:
            env['SBT_GLOBAL_SERVER_DIR'] = server_dir
        # `-c '... sbt ...'` keeps the literal word "sbt" in cmdline (matched
        # by the real code) without exec-replacing this process image, which
        # would reset /proc/<pid>/comm away from "java".
        self.process = subprocess.Popen(
            [str(fake_java), '-c', '# sbt\nwhile true; do sleep 1; done'], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.2)

    def alive(self):
        return self.process.poll() is None

    def cleanup(self):
        if self.alive():
            self.process.terminate()
        self.process.wait(timeout=5)
        self.tmp.cleanup()


class SbtCleanupTests(unittest.TestCase):
    def test_cleanup_run_sbt_kills_only_the_matching_run(self):
        mine = FakeSbt('this-run', '/tmp/aoc-sbt-this-run')
        other = FakeSbt('other-run', '/tmp/aoc-sbt-other-run')
        self.addCleanup(mine.cleanup)
        self.addCleanup(other.cleanup)
        cleanup_run_sbt('this-run', '/tmp/aoc-sbt-this-run')
        time.sleep(0.3)
        self.assertFalse(mine.alive())
        self.assertTrue(other.alive())

    def test_cleanup_stale_sbt_kills_other_runs_not_the_current_one(self):
        mine = FakeSbt('this-run', '/tmp/aoc-sbt-this-run')
        stale = FakeSbt('abandoned-run', '/tmp/aoc-sbt-abandoned-run')
        self.addCleanup(mine.cleanup)
        self.addCleanup(stale.cleanup)
        cleanup_stale_sbt('this-run')
        time.sleep(0.3)
        self.assertTrue(mine.alive())
        self.assertFalse(stale.alive())

    def test_cleanup_stale_sbt_ignores_processes_outside_the_sbt_server_dir_namespace(self):
        unrelated = FakeSbt('other-run', '/tmp/not-an-aoc-sbt-dir')
        self.addCleanup(unrelated.cleanup)
        cleanup_stale_sbt('this-run')
        time.sleep(0.3)
        self.assertTrue(unrelated.alive())

    def test_cleanup_stale_sbt_does_nothing_without_a_current_run_id(self):
        other = FakeSbt('other-run', '/tmp/aoc-sbt-other-run')
        self.addCleanup(other.cleanup)
        cleanup_stale_sbt(None)
        time.sleep(0.3)
        self.assertTrue(other.alive())


if __name__ == '__main__':
    unittest.main()
