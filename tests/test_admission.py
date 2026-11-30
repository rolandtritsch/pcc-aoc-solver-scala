"""Exercise durable ownership boundaries rather than only local lock exclusion."""
import multiprocessing
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'skills/aoc-runtime/scripts'))
from admission import Admission
from common import Blocked

OWNER = {'company': 'company', 'generation': 'generation'}


def reserve_racer(root, day, queue):
    try:
        row = Admission(root, OWNER).reserve(day, 'base', 'branch-' + day)
        queue.put(row['attemptId'])
    except Blocked:
        queue.put(None)


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.at = 100
        self.store = Admission(self.tmp.name, OWNER, clock=lambda: self.at)

    def reserve(self, day='2018/01'):
        return self.store.reserve(day, 'base', 'branch')

    def test_capacity_is_atomic_across_processes(self):
        self.reserve('2018/01')
        self.reserve('2018/02')
        queue = multiprocessing.Queue()
        processes = [multiprocessing.Process(target=reserve_racer,
            args=(self.tmp.name, f'2018/{d:02}', queue)) for d in range(3, 11)]
        for p in processes: p.start()
        for p in processes: p.join(5)
        self.assertEqual(sum(queue.get(timeout=2) is not None for _ in processes), 1)
        self.assertEqual(len(self.store.snapshot()), 3)

    def test_scheduler_exit_keeps_reservation_and_identity(self):
        first = self.reserve()
        new = Admission(self.tmp.name, OWNER)
        self.assertEqual(new.reserve('2018/01', 'different', 'other'), first)

    def test_new_holder_bumps_persisted_fence(self):
        r = self.reserve()
        token = self.store.claim('2018/01', r['attemptId'], 'first')
        self.store.handoff('2018/01', r['attemptId'], 'first', token)
        new = Admission(self.tmp.name, OWNER, clock=lambda: self.at)
        self.assertGreater(new.claim('2018/01', r['attemptId'], 'second'), token)

    def test_expired_holder_cannot_renew_or_be_replaced(self):
        r = self.reserve()
        token = self.store.claim('2018/01', r['attemptId'], 'first', ttl=5)
        self.at += 6
        with self.assertRaises(Blocked): self.store.renew('2018/01', r['attemptId'], 'first', token)
        with self.assertRaises(Blocked): self.store.claim('2018/01', r['attemptId'], 'second')
        self.store.stopped('2018/01', r['attemptId'], 'first', {'runId': 'first', 'remoteStopped': True})
        new = self.store.claim('2018/01', r['attemptId'], 'second')
        self.assertGreater(new, token)
        with self.assertRaises(Blocked):
            with self.store.effect('2018/01', r['attemptId'], 'first', token): self.fail('stale effect')

    def test_release_preserves_counter_and_requires_publication(self):
        r = self.reserve()
        with self.assertRaises(Blocked): self.store.release('2018/01', r['attemptId'], {})
        self.store.release('2018/01', r['attemptId'], {'remoteVerified': True, 'commit': 'sha'})
        fresh = self.reserve()
        self.assertGreater(fresh['fenceToken'], r['fenceToken'])
        self.assertNotEqual(fresh['attemptId'], r['attemptId'])

    def test_task_environments_are_reserved_once_and_reused_after_release(self):
        environments=['task-a','task-b','task-c']
        first=self.store.reserve('2018/01','base','one',environments)
        second=self.store.reserve('2018/02','base','two',environments)
        third=self.store.reserve('2018/03','base','three',environments)
        self.assertEqual({first['environmentId'],second['environmentId'],third['environmentId']},set(environments))
        self.store.release('2018/01',first['attemptId'],{'remoteVerified':True})
        fourth=self.store.reserve('2018/04','base','four',environments)
        self.assertEqual(fourth['environmentId'],first['environmentId'])

    def test_foreign_generation_cannot_take_reserved_day(self):
        self.reserve()
        with self.assertRaises(Blocked): Admission(self.tmp.name, {'generation': 'other'}).reserve('2018/01', 'base', 'branch')

    def test_corruption_blocks_admission(self):
        self.store.path.write_text('{bad')
        with self.assertRaises(Blocked): self.reserve()

    def test_duplicate_control_binding_rejected(self):
        r = self.reserve()
        self.store.bind_control('2018/01', r['attemptId'], 'first')
        self.store.bind_control('2018/01', r['attemptId'], 'first')
        with self.assertRaises(Blocked): self.store.bind_control('2018/01', r['attemptId'], 'other')
