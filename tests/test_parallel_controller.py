"""Exercise two live day controls and remote-restoration handoff boundaries."""
from pathlib import Path
import sys
import tempfile
import unittest
import json
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts'))
from parallel_controller import ParallelController
from workflow import assignment

OWNER={'company':'company','generation':'gen'}


class Api:
    def __init__(self):self.rows={};self.keys={};self.docs={};self.live=[]
    def request(self,method,path,body=None):
        if method=='GET' and '/issues?' in path:return list(self.rows.values())
        if method=='GET' and path.endswith('/agents'):
            return [{'id':n,'name':n,'status':'idle'} for n in ('Problem Gatherer','Problem Solver','Problem Submitter')]
        if method=='GET' and path.endswith('/live-runs'):return self.live
        if method=='GET' and path.startswith('/issues/'):return self.rows[path.rsplit('/',1)[1]]
        if method=='PATCH' and path.startswith('/issues/'):
            row=self.rows[path.rsplit('/',1)[1]];row.update(body);return row
        if method=='POST' and path.endswith('/issues'):
            key=body['idempotencyKey']
            if key in self.keys:return self.rows[self.keys[key]]
            ident=str(len(self.rows)+1);row={**body,'id':ident,'companyId':'company','executionWorkspaceId':'workspace-'+str(ident)}
            self.rows[ident]=row;self.keys[key]=ident;return row
        raise AssertionError((method,path))
    def document(self,task,key):return self.docs.get((task,key)),None
    def put_document(self,task,key,value):self.docs[task,key]=value.copy()
    def finish(self,*args):raise AssertionError('No control may finish before integration')


class Site:
    account='account'
    def page(self,year,day):return {'complete':2,'account':self.account}


class ParallelControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.api=Api()
        self.ctl=ParallelController(self.api,None,Site(),OWNER,'cto',self.tmp.name,'project')
    def control(self,day):
        spec={'schema':'aoc-task-v1',**OWNER,'year':2018,'day':day,'part':1,
              'stage':'control','attempt':0,'attemptId':'attempt-'+str(day),'baseCommit':'base','branch':'day'+str(day),'parallel':True}
        return self.ctl.create(spec,status='backlog')
    def child(self,parent):
        return next(r for r in self.api.rows.values() if r.get('parentId')==parent)

    def test_lost_registry_cannot_authorize_more_work_over_active_controls(self):
        c=self.control(1);self.ctl.repo=Mock(spec=["assert_owner"])
        from common import Blocked
        with self.assertRaisesRegex(Blocked,'lacks its durable reservation'):
            self.ctl.tick('tick')
        self.assertEqual(len(self.api.rows),1)
        self.assertEqual(self.ctl.store.snapshot(),{})

    def test_control_created_before_scheduler_crash_is_rebound_to_its_reservation(self):
        c=self.control(1);self.ctl.repo=Mock(spec=["assert_owner"])
        r=self.ctl.store.reserve('2018/01','base','day1')
        spec=assignment(c);spec['attemptId']=r['attemptId'];c['description']=json.dumps(spec)
        from common import Blocked
        with patch.object(self.ctl,'advance',side_effect=Blocked('stop after rebind')):
            advanced,integrated,failures=self.ctl._reconcile_phase()
        self.assertEqual(self.ctl.store.snapshot()['2018/01']['controlId'],c['id'])
        self.assertEqual(failures,{'2018/01':'stop after rebind'})

    def test_childless_control_self_heals_without_duplicate_first_child(self):
        c=self.control(1)
        self.ctl.advance(c['id']);self.ctl.advance(c['id'])
        children=[r for r in self.api.rows.values() if r.get('parentId')==c['id']]
        self.assertEqual(len(children),1)
        self.assertEqual(children[0]['status'],'todo')
        self.assertEqual(assignment(children[0])['mode'],'compare_only')
        self.assertNotIn('answer',assignment(children[0]))

    def test_waking_second_control_never_advances_first(self):
        first=self.control(1);second=self.control(2)
        self.ctl.advance(second['id'])
        self.assertNotIn((first['id'],'state'),self.api.docs)
        self.assertEqual(assignment(self.child(second['id']))['day'],2)

    def test_successor_waits_for_remote_restoration_then_consumes_tip(self):
        c=self.control(1);self.ctl.advance(c['id']);child=self.child(c['id']);spec=assignment(child)
        child['status']='done'
        self.api.docs[child['id'],'result']={'outcome':'gathered','commit':'gather-output','assignment':spec}
        self.api.live=[{'issueId':child['id']}]
        self.ctl.advance(c['id'])
        self.assertEqual(len(self.api.rows),2)
        self.api.live=[];self.ctl.advance(c['id'])
        solve=next(r for r in self.api.rows.values() if assignment(r)['stage']=='solve')
        self.assertEqual(assignment(solve)['inputCommit'],'gather-output')
        self.assertEqual(solve['executionWorkspacePreference'],'reuse_existing')
        self.assertEqual(solve['inheritExecutionWorkspaceFromIssueId'],child['id'])

    def test_verified_existing_candidate_skips_solver_and_goes_to_submitter(self):
        c=self.control(1);self.ctl.advance(c['id']);child=self.child(c['id']);child['status']='done'
        receipt={'owner':OWNER,'year':2018,'day':1,'part':1,'commit':'existing-candidate'}
        self.api.docs[child['id'],'result']={'outcome':'candidate_verified','assignment':assignment(child),'receipt':receipt}
        self.ctl.advance(c['id'])
        stages=[assignment(r)['stage'] for r in self.api.rows.values()]
        self.assertIn('submit',stages)
        self.assertNotIn('solve',stages)
        self.assertEqual(self.api.docs[c['id'],'publication'],receipt)

    def test_failed_existing_candidate_never_dispatches_a_solver_over_it(self):
        c=self.control(1);self.ctl.advance(c['id']);child=self.child(c['id']);child['status']='done'
        self.api.docs[child['id'],'result']={'outcome':'reconcile_failed','assignment':assignment(child),'reason':'Mismatch'}
        self.ctl.advance(c['id']);self.ctl.advance(c['id'])
        self.assertEqual(len(self.api.rows),2)
        self.assertEqual(self.api.docs[c['id'],'state']['phase'],'needs_operator')
        self.assertIn('RECONCILE_FAILED',self.api.docs[c['id'],'state']['error'])

    def test_uncertain_submission_parks_instead_of_dispatching_again(self):
        c=self.control(1)
        self.api.docs[c['id'],'state']={'part':1,'stage':'submit','attempt':0,'inputCommit':'candidate','parts':{}}
        self.ctl.advance(c['id']);child=self.child(c['id']);child['status']='done'
        self.api.docs[child['id'],'result']={'outcome':'uncertain','assignment':assignment(child)}
        self.ctl.advance(c['id']);self.ctl.advance(c['id'])
        self.assertEqual(len(self.api.rows),2)
        self.assertEqual(self.api.docs[c['id'],'state']['phase'],'needs_operator')

    def test_one_failing_control_does_not_starve_the_rest(self):
        """Regression for 2026-12-03: an uncaught Blocked from one control's
        advance() aborted the whole reconcile tick, silently starving every
        day positioned after it in admission.json's iteration order. Day18/
        Day20 sat unadvanced for 7+ hours because of exactly this."""
        first=self.control(1);second=self.control(2)
        self.ctl.repo=Mock(spec=["assert_owner"])
        r1=self.ctl.store.reserve('2018/01','base','day1')
        spec1=assignment(first);spec1['attemptId']=r1['attemptId'];first['description']=json.dumps(spec1)
        self.ctl.store.bind_control('2018/01',r1['attemptId'],first['id'])
        r2=self.ctl.store.reserve('2018/02','base','day2')
        spec2=assignment(second);spec2['attemptId']=r2['attemptId'];second['description']=json.dumps(spec2)
        self.ctl.store.bind_control('2018/02',r2['attemptId'],second['id'])
        from common import Blocked
        real_advance=self.ctl.advance
        def fake_advance(control_id):
            if control_id==first['id']:raise Blocked('Parallel result assignment mismatch')
            return real_advance(control_id)
        with patch.object(self.ctl,'advance',side_effect=fake_advance):
            advanced,integrated,failures=self.ctl._reconcile_phase()
        self.assertEqual(failures,{'2018/01':'Parallel result assignment mismatch'})
        self.assertEqual(advanced,['2018/02'])
        self.assertEqual(assignment(self.child(second['id']))['day'],2)
