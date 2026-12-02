"""A rejected/malformed preview must never become permission to apply."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path[:0]=[str(Path(__file__).resolve().parent.parent/'operators'),str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts')]
from package import AGENTS,validate_preview
from common import Blocked


class PreviewTests(unittest.TestCase):
    def preview(self,cron='* * * * *',count=1):
        return {'errors':[],'manifest':{'agents':[{'slug':s,'adapterType':'opencode_local'} for s in AGENTS],
            'issues':[{'routine':{'triggers':[{'cronExpression':cron,'timezone':'UTC','enabled':False}]}}
                      for _ in range(count)]}}
    def test_parallel_and_saved_serial_packages_have_distinct_valid_contracts(self):
        self.assertEqual(len(validate_preview(self.preview(),{'files':{'tasks/parallel-selection/TASK.md':''}})[0]),4)
        self.assertEqual(len(validate_preview(self.preview('0 * * * *'),{'files':{'tasks/daily-selection/TASK.md':''}})[1]),1)
    def test_split_admission_and_reconciliation_package_requires_exactly_two_routines(self):
        package={'files':{'tasks/day-admission/TASK.md':'','tasks/day-reconciliation/TASK.md':''}}
        self.assertEqual(len(validate_preview(self.preview(count=2),package)[1]),2)
        with self.assertRaises(Blocked):validate_preview(self.preview(count=1),package)
        with self.assertRaises(Blocked):validate_preview(self.preview(count=3),package)
    def test_wrong_hourly_parallel_trigger_missing_trigger_and_enabled_trigger_block(self):
        package={'files':{'tasks/parallel-selection/TASK.md':''}}
        for variant in ('wrong-cron','missing','enabled'):
            preview=self.preview()
            trigger=preview['manifest']['issues'][0]['routine']['triggers'][0]
            if variant=='wrong-cron':trigger['cronExpression']='0 * * * *'
            elif variant=='missing':preview['manifest']['issues'][0]['routine']['triggers']=[]
            else:trigger['enabled']=True
            with self.assertRaises(Blocked):validate_preview(preview,package)
    def test_missing_or_failed_preview_is_not_usable_by_apply(self):
        for preview in (None,{'errors':['failed']},{}):
            with self.assertRaises(Blocked):validate_preview(preview,{'files':{}})
