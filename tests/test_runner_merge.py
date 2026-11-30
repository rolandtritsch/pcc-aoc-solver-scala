from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts'))
from runner_merge import merge_runner_text
from common import Blocked


def runner(days):
    return 'object Main:\n    for\n'+''.join(f'      input{d:02} <- day{d:02}.readFile("input")\n      _ <- print(input{d:02})\n' for d in days)+'    yield ()\nend Main\n'


class RunnerMergeTests(unittest.TestCase):
    def test_independent_day_registrations_combine_in_calendar_order(self):
        self.assertEqual(merge_runner_text(runner([0]),runner([0,2]),runner([0,1])),runner([0,1,2]))
    def test_same_day_changed_differently_is_preserved_as_conflict(self):
        with self.assertRaises(Blocked):
            merge_runner_text(runner([0]),runner([0]).replace('print(input00)','print("left")'),runner([0]).replace('print(input00)','print("right")'))
    def test_unknown_structure_or_changed_imports_are_never_guessed(self):
        with self.assertRaises(Blocked):merge_runner_text(runner([0]),'import changed\n'+runner([0,1]),runner([0,2]))
        with self.assertRaises(Blocked):merge_runner_text('unrecognized',runner([0,1]),runner([0,2]))
