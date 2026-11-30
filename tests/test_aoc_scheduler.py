from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'skills/aoc-runtime/scripts'))
from aoc_scheduler import eligible_days, work_identity
from common import Blocked, identity


class EligibilityTests(unittest.TestCase):
    def progress(self, year, count):
        return {'parts': {identity(year,d,p): {'outcome':'accepted','site':{'account':'a'}}
                          for d in range(1,count+1) for p in (1,2)}}

    def test_calendar_and_finale_barrier(self):
        self.assertEqual(len(eligible_days(self.progress(2018,0),2018)),24)
        self.assertEqual(eligible_days(self.progress(2018,24),2018),[(2018,25,1)])
        self.assertEqual(eligible_days(self.progress(2018,25),2018),[])
        self.assertEqual(eligible_days(self.progress(2025,11),2025),[(2025,12,1)])

    def test_parts_are_sequential(self):
        p=self.progress(2018,0)
        p['parts']['2018/01/1']={'outcome':'accepted','site':{'account':'a'}}
        self.assertEqual(eligible_days(p,2018)[0],(2018,1,2))

    def test_unknown_acceptance_cannot_authorize(self):
        with self.assertRaises(Blocked): eligible_days({'parts':{'2018/01/1':{'outcome':'accepted'}}},2018)

    def test_holder_changes_do_not_change_work_identity(self):
        s=dict(generation='g',year=2018,day=1,part=1,stage='gather',attemptId='a',attempt=0)
        self.assertEqual(work_identity(s),work_identity({**s,'fenceToken':99,'expiresAt':123,'holderRunId':'other'}))
