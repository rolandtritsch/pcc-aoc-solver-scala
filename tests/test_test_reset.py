"""Reset recovery preserves accepted work and never authorizes uncertain POSTs."""
from pathlib import Path
import sys
import unittest

sys.path[:0]=[str(Path(__file__).resolve().parent.parent/'operators'),str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts')]
from reset import restart_state
from common import Blocked


class TestResetTests(unittest.TestCase):
    def setUp(self):
        self.spec={'company':'c','generation':'g','year':2018,'day':1,'branch':'day01'}
        self.pending={**self.spec,'stage':'solve','part':2,'attempt':0}
        self.first={'outcome':'accepted','receipt':{'commit':'accepted-part1'},'site':{'account':'a','complete':1}}
        self.state={'part':2,'stage':'solve','attempt':0,'inputCommit':'gathered-part2',
                    'pending':self.pending,'parts':{'1':self.first}}
        self.child={'id':'child','executionWorkspaceId':'workspace'}
    def test_soft_retry_keeps_part1_and_recovers_exact_workspace(self):
        spec,state,publication=restart_state(self.spec,self.state,self.child,None,'soft','reset','a')
        self.assertEqual(state['parts']['1'],self.first)
        self.assertEqual(state['inputCommit'],'gathered-part2')
        self.assertEqual(state['workspace']['id'],'workspace')
        self.assertEqual(state['attempt'],1)
        self.assertNotIn('pending',state)
        self.assertEqual(self.state['attempt'],0)
        self.assertEqual(spec,self.spec)
    def test_hard_retry_uses_fresh_branch_without_rewinding_accepted_code(self):
        spec,state,_=restart_state(self.spec,self.state,self.child,None,'hard','reset','a')
        self.assertEqual(spec['branch'],'day01/reset-reset')
        self.assertEqual(state['inputCommit'],'gathered-part2')
        self.assertEqual(state['parts']['1']['receipt']['commit'],'accepted-part1')
        self.assertNotIn('workspace',state)
    def test_completed_publication_survives_lost_controller_continuation(self):
        receipt={'owner':{'company':'c','generation':'g'},'commit':'published-part2'}
        result={'assignment':self.pending,'outcome':'published','receipt':receipt}
        _,state,publication=restart_state(self.spec,self.state,self.child,result,'hard','reset','a')
        self.assertEqual(state['stage'],'submit')
        self.assertEqual(state['inputCommit'],'published-part2')
        self.assertEqual(publication,receipt)
    def test_uncertain_submission_is_preserved_in_both_reset_scopes(self):
        result={'assignment':self.pending,'outcome':'uncertain'}
        for scope in ('soft','hard'):
            spec,state,_=restart_state(self.spec,self.state,self.child,result,scope,'reset','a')
            self.assertEqual(state['phase'],'needs_operator')
            self.assertEqual(spec,self.spec)
            self.assertEqual(state['pending'],self.pending)
    def test_accepted_result_cannot_be_fabricated_from_another_account(self):
        result={'assignment':self.pending,'outcome':'accepted','site':{'account':'other','complete':2}}
        with self.assertRaises(Blocked):restart_state(self.spec,self.state,self.child,result,'soft','reset','a')
    def test_finished_day_stays_in_integration_queue(self):
        result={'assignment':self.pending,'outcome':'accepted','site':{'account':'a','complete':2}}
        spec,state,_=restart_state(self.spec,self.state,self.child,result,'hard','reset','a')
        self.assertEqual(state['phase'],'integrating')
        self.assertEqual(spec,self.spec)
        self.assertEqual(set(state['parts']),{'1','2'})
