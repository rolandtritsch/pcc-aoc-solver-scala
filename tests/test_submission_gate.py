"""Crash/retry safety spans puzzle days and company generations."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'skills/aoc-runtime/scripts'))
from submission_gate import SubmissionGate
from common import Blocked


class SubmissionGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.at = 100
        self.spec = {'year': 2018, 'day': 1, 'part': 1, 'generation': 'g', 'attemptId': 'a'}

    def gate(self, **updates):
        return SubmissionGate(self.tmp.name, 'account', {**self.spec, **updates}, lambda: None,
                              clock=lambda: self.at, sleep=self.advance)

    def advance(self, delay): self.at += delay

    def test_intent_survives_new_generation_and_answer(self):
        with self.gate() as gate:
            gate.before_post({'answer': 'one', 'commit': 'sha'})
            gate.record({'outcome': 'intent'})
        with self.gate(generation='other') as gate:
            with self.assertRaises(Blocked): gate.before_post({'answer': 'different'})

    def test_rate_limit_is_account_wide(self):
        with self.gate() as gate:
            gate.before_post({'answer': 'one'})
            gate.record({'outcome': 'rate_limited', 'delay': 90})
        with self.gate(day=2) as gate:
            gate.before_post({'answer': 'two'})
        self.assertEqual(self.at, 190)

    def test_compare_only_never_posts(self):
        with self.gate(mode='compare_only') as gate:
            with self.assertRaises(Blocked): gate.before_post({})

    def test_rejected_answer_stays_rejected_across_attempts(self):
        with self.gate() as gate:
            gate.before_post({'answer': 'one'})
            gate.record({'outcome': 'rejected'})
        with self.gate(attemptId='new') as gate:
            with self.assertRaises(Blocked): gate.before_post({'answer': 'one'})
            gate.before_post({'answer': 'two'})
