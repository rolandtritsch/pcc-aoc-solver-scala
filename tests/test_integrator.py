"""Real Git publication with failures injected at verification/API boundaries."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts'))
import integrator
from common import Blocked,digest,write_json
from repository import Repository
from admission import Admission

OWNER={'company':'company','generation':'gen'}


def git(path,*args):
    return subprocess.check_output(['git',*args],cwd=path,text=True,stderr=subprocess.DEVNULL).strip()


class Api:
    def __init__(self,fail=False):self.docs={};self.fail=fail;self.finished=[]
    def put_document(self,task,key,value):self.docs[task,key]=value.copy()
    def finish(self,*args):
        if self.fail:self.fail=False;raise Blocked('Injected API failure after remote push')
        self.finished.append(args)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.remote=self.root/'remote.git';self.seed=self.root/'seed'
        subprocess.run(['git','init','-q','--bare',str(self.remote)],check=True)
        subprocess.run(['git','clone','-q',str(self.remote),str(self.seed)],check=True,stderr=subprocess.DEVNULL)
        git(self.seed,'checkout','-b','main');git(self.seed,'config','user.name','Test');git(self.seed,'config','user.email','test@example.com')
        write_json(self.seed/'.aoc/owner.json',OWNER)
        write_json(self.seed/'.aoc/progress.json',{'schema':1,'account':'account','parts':{}})
        (self.seed/'2018').mkdir();(self.seed/'2018/build.sbt').write_text('// fixture\n')
        git(self.seed,'add','.');git(self.seed,'commit','-qm','Baseline');git(self.seed,'push','-q','origin','main')
        subprocess.run(['git','--git-dir',str(self.remote),'symbolic-ref','HEAD','refs/heads/main'],check=True)
        self.base=git(self.seed,'rev-parse','HEAD')
        git(self.seed,'checkout','-b','day01')
        source=self.seed/'2018/src/main/scala/aoc2018/day01/Part1.scala';source.parent.mkdir(parents=True);source.write_text('val fixture = 1\n')
        git(self.seed,'add','.');git(self.seed,'commit','-qm','Candidate');git(self.seed,'push','-q','origin','day01')
        self.tip=git(self.seed,'rev-parse','HEAD')
        store=Admission(self.root/'runtime/coordination',OWNER);r=store.reserve('2018/01',self.base,'day01')
        self.spec={'year':2018,'day':1,'generation':'gen','baseCommit':self.base,'branch':'day01','attemptId':r['attemptId']}
        receipt={'schema':1,'owner':OWNER,'year':2018,'day':1,'commit':self.tip,'files':{str(source.relative_to(self.seed)):digest(source.read_bytes())},'formatting':'passed','tests':'passed','runner':'passed'}
        self.state={'phase':'integrating','parts':{str(p):{'outcome':'accepted','receipt':{**receipt,'part':p,'answer':str(p)},'site':{'account':'account','complete':2}} for p in (1,2)}}
        self.ready=[('control',self.spec,self.state)]
        self.anchor=self.root/'anchor';subprocess.run(['git','clone','-q',str(self.remote),str(self.anchor)],check=True)
        self.api=Api();self.calls=[]

    def prepare(self,*args,**kwargs):
        repo=Repository(self.anchor,OWNER,origin=str(self.remote));repo.sync();return repo

    def command(self,cwd,args,*rest):
        if args[0]!='sbt':return integrator_command(cwd,args,*rest)
        self.calls.append(args[-1])
        if self.fail_year and args[-1]=='testOnly *':raise Blocked('Injected full-year failure')
        if args[-1]=='testOnly *':
            # A real repo's full suite reruns every already-merged day's own
            # test class, not just the one in this batch: one summary line
            # per class, not a single aggregate line.
            return ('+ Day00\n1 tests passed. 0 tests failed. 0 tests ignored.\n'
                    '+ Day01\n2 tests passed. 0 tests failed. 0 tests ignored.\nDay01 - part1: 1\nDay01 - part2: 2')
        return '+ Day01\n2 tests passed. 0 tests failed. 0 tests ignored.\nDay01 - part1: 1\nDay01 - part2: 2'

    def run_batch(self,fail_year=False):
        self.fail_year=fail_year
        with patch.object(Repository,'prepare',side_effect=self.prepare),patch.object(integrator,'command',side_effect=self.command):
            return integrator.integrate(self.api,self.root/'runtime',OWNER,'cto','account',self.ready)

    def remote_head(self):return git(self.seed,'ls-remote','origin','refs/heads/main').split()[0]
    def remote_branch_exists(self,name):return bool(git(self.seed,'ls-remote','origin','refs/heads/'+name))

    def test_batch_gate_passes_before_main_and_capacity_release(self):
        self.assertEqual(self.run_batch(),['control'])
        self.assertNotEqual(self.remote_head(),self.base)
        self.assertEqual(self.calls.count('testOnly *'),1)
        row=Admission(self.root/'runtime/coordination',OWNER).snapshot()['2018/01']
        self.assertEqual(row['phase'],'released')
        self.assertEqual(self.api.docs['control','integration']['commit'],self.remote_head())

    def test_successful_batch_deletes_the_merged_day_branch(self):
        self.assertTrue(self.remote_branch_exists('day01'))
        self.run_batch()
        self.assertFalse(self.remote_branch_exists('day01'))

    def test_failed_year_gate_never_publishes_main_or_releases_slot(self):
        with self.assertRaises(Blocked):self.run_batch(fail_year=True)
        self.assertEqual(self.remote_head(),self.base)
        row=Admission(self.root/'runtime/coordination',OWNER).snapshot()['2018/01']
        self.assertNotEqual(row['phase'],'released')
        self.assertEqual(self.api.finished,[])
        self.assertTrue(self.remote_branch_exists('day01'))

    def test_push_then_api_failure_recovers_without_second_merge(self):
        self.api.fail=True
        with self.assertRaises(Blocked):self.run_batch()
        published=self.remote_head();self.assertNotEqual(published,self.base)
        self.assertTrue(self.remote_branch_exists('day01'))
        self.assertEqual(self.run_batch(),['control'])
        self.assertEqual(self.remote_head(),published)
        self.assertEqual(self.calls.count('testOnly *'),1)
        self.assertFalse(self.remote_branch_exists('day01'))

    def test_wrong_owner_receipt_cannot_reach_main(self):
        self.state['parts']['1']['receipt']['owner']={'company':'other'}
        with self.assertRaises(Blocked):self.run_batch()
        self.assertEqual(self.remote_head(),self.base)

    def test_stale_base_commit_does_not_block_a_day_that_never_touched_aoc(self):
        # Regression for 2026-12-03: a day that takes many retries across
        # hours can have its branch recreated from a LATER main than its own
        # admission-time baseCommit (e.g. after a gather-stage fix rebases it
        # onto current main) -- so the branch's real history legitimately
        # includes other days' own .aoc/progress.json updates that landed
        # between the stale baseCommit and that later point, even though
        # THIS day's own commits never touch .aoc/. Diffing from the stale
        # baseCommit instead of the actual divergence point from main used
        # to misreport that ambient drift as this day's own tampering.
        git(self.seed,'checkout','main');git(self.seed,'pull','-q','origin','main')
        write_json(self.seed/'.aoc/progress.json',{'schema':1,'account':'account','parts':{'2018/02/1':{'outcome':'accepted'}}})
        git(self.seed,'add','.');git(self.seed,'commit','-qm','Record verified parallel AoC completion')
        git(self.seed,'push','-q','origin','main')
        subprocess.run(['git','--git-dir',str(self.remote),'symbolic-ref','HEAD','refs/heads/main'],check=True)
        later_main=git(self.seed,'rev-parse','HEAD')
        git(self.seed,'checkout','-B','day01','main')
        source=self.seed/'2018/src/main/scala/aoc2018/day01/Part1.scala'
        source.parent.mkdir(parents=True,exist_ok=True)
        source.write_text('val fixture = 1\n')
        git(self.seed,'add','.');git(self.seed,'commit','-qm','Candidate')
        git(self.seed,'push','-qf','origin','day01')
        self.tip=git(self.seed,'rev-parse','HEAD')
        self.spec['baseCommit']=self.base  # stays stale: predates later_main
        receipt=self.state['parts']['1']['receipt']
        receipt['commit']=self.tip
        receipt['files']={str(source.relative_to(self.seed)):digest(source.read_bytes())}
        self.state['parts']['2']['receipt']=dict(receipt,part=2,answer='2')
        self.assertNotEqual(self.base,later_main)
        self.assertEqual(self.run_batch(),['control'])

    def test_a_day_branch_that_actually_modified_aoc_is_still_rejected(self):
        git(self.seed,'checkout','day01')
        write_json(self.seed/'.aoc/progress.json',{'schema':1,'account':'account','parts':{'2018/01/1':{'outcome':'accepted'}}})
        git(self.seed,'add','.');git(self.seed,'commit','-qm','Tampered')
        git(self.seed,'push','-q','origin','day01')
        with self.assertRaisesRegex(Blocked,'ownership/progress'):self.run_batch()


integrator_command=integrator.command
