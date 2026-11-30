"""Compile the exact remote code before trusting an ECS status receipt."""
from pathlib import Path
import json
import shlex
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parent.parent/'operators'),str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts')]
from status import runtime_snapshot
from reset import reset_registry
from infrastructure import Infrastructure
from common import Blocked


class Infra:
    def aws(self,*args):return {'taskArns':['task-a','task-b']}


class RemoteCommandTests(unittest.TestCase):
    def execute(self,args,**kwargs):
        code=shlex.split(args[-1])[-1]
        compile(code,'remote-ecs-command','exec')
        self.assertIn("PAPERCLIP_COMPANY_ID",code)
        self.assertNotIn('TARGET_COMPANY_VALUE',code)
        return SimpleNamespace(stdout='AOC_STATUS '+json.dumps({'registry':{'days':{}},'processes':[],'unreadable':[]}),stderr='',returncode=0)
    def test_all_runtime_tasks_are_inspected_with_valid_quoted_code(self):
        with patch('status.subprocess.run',side_effect=self.execute) as run:
            result=runtime_snapshot(Infra(),'company-id')
        self.assertEqual(len(result['tasks']),2)
        self.assertEqual(run.call_count,2)
    def test_reset_mutation_code_is_valid_and_scoped_to_exact_owner(self):
        def execute(args,**kwargs):
            code=shlex.split(args[-1])[-1];compile(code,'remote-reset','exec')
            self.assertIn("'generation': 'gen'",code)
            self.assertIn('admission.lock',code)
            self.assertNotIn('progress.json',code)
            return SimpleNamespace(stdout='AOC_RESET_REGISTRY {"operation":"op","days":[]}',stderr='',returncode=0)
        with patch('reset.subprocess.run',side_effect=execute):
            self.assertEqual(reset_registry(Infra(),{'company':'company','generation':'gen'},{},'op')['operation'],'op')


class ControllerHealthTests(unittest.TestCase):
    def health(self,states):
        infra=Infrastructure('/tmp','stack')
        targets={'TargetHealthDescriptions':[{'TargetHealth':{'State':s}} for s in states]}
        with patch.object(infra,'outputs',return_value={'serviceName':'controller','targetGroupArn':'tg','dnsRecord':'example.com'}), \
             patch.object(infra,'wait',return_value={'rollout':'COMPLETED'}), \
             patch.object(infra,'aws',return_value=targets), \
             patch('infrastructure.urllib.request.urlopen') as request:
            request.return_value.__enter__.return_value.status=200
            return infra.health()
    def test_retired_draining_target_does_not_hide_healthy_completed_rollout(self):
        result=self.health(['healthy','draining'])
        self.assertEqual(result['targets'],'healthy')
        self.assertEqual(result['drainingTargets'],1)
    def test_no_healthy_active_target_or_active_unhealthy_target_blocks(self):
        for states in (['draining'],['healthy','unhealthy']):
            with self.assertRaises(Blocked):self.health(states)
