"""Validate the realized SSH workspace and exact branch publication target."""
from contextlib import chdir
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'skills/aoc-runtime/scripts'))
import native_repository
from common import Blocked,write_json

OWNER={'company':'company','generation':'gen'}


def git(path,*args):return subprocess.check_output(['git',*args],cwd=path,text=True,stderr=subprocess.DEVNULL).strip()


class Api:
    def request(self,*args):return {'cwd':'/controller-only/path','branchName':'aoc/day01'}


class NativeWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.remote=self.root/'remote.git';self.work=self.root/'workspace'
        subprocess.run(['git','init','-q','--bare',str(self.remote)],check=True)
        subprocess.run(['git','clone','-q',str(self.remote),str(self.work)],check=True,stderr=subprocess.DEVNULL)
        git(self.work,'checkout','-b','main');git(self.work,'config','user.name','Test');git(self.work,'config','user.email','test@example.com')
        write_json(self.work/'.aoc/owner.json',OWNER);git(self.work,'add','.');git(self.work,'commit','-qm','Baseline');git(self.work,'push','-q','origin','main')
        self.base=git(self.work,'rev-parse','HEAD');git(self.work,'checkout','-b','aoc/day01')
        self.spec={'year':2018,'day':1,'part':1,'stage':'gather','branch':'aoc/day01','baseCommit':self.base,'inputCommit':self.base}
    def resolve(self,spec=None):
        with chdir(self.work),patch.dict('os.environ',{'PAPERCLIP_WORKSPACE_CWD':str(self.work)}),patch.object(native_repository,'ORIGIN',str(self.remote)):
            return native_repository.NativeRepository.resolve(Api(),{'executionWorkspaceId':'binding'},OWNER,spec or self.spec)
    def test_controller_path_is_metadata_remote_cwd_is_execution_path(self):
        self.assertEqual(self.resolve().path,self.work)
    def test_mapped_remote_path_mismatch_blocks_without_clone_fallback(self):
        with chdir(self.work),patch.dict('os.environ',{'PAPERCLIP_WORKSPACE_CWD':'/missing'}):
            with self.assertRaises(Blocked):native_repository.NativeRepository.resolve(Api(),{'executionWorkspaceId':'binding'},OWNER,self.spec)
    def test_branch_push_never_changes_main(self):
        repo=self.resolve()
        name='2018/problems/Day01Problem.txt';data=self.work/name;data.parent.mkdir(parents=True);data.write_text('fixture\n')
        repo.commit([name],'Fixture branch publication')
        self.assertEqual(git(self.work,'ls-remote','origin','refs/heads/main').split()[0],self.base)
        self.assertEqual(git(self.work,'ls-remote','origin','refs/heads/aoc/day01').split()[0],git(self.work,'rev-parse','HEAD'))
    def test_missing_binding_or_wrong_branch_blocks(self):
        with self.assertRaises(Blocked):native_repository.NativeRepository.resolve(Api(),{},OWNER,self.spec)
        git(self.work,'checkout','main')
        with self.assertRaises(Blocked):self.resolve()
    def test_owner_revocation_is_checked_from_live_main(self):
        git(self.work,'checkout','main');write_json(self.work/'.aoc/owner.json',{'company':'replacement','generation':'new'})
        git(self.work,'add','.');git(self.work,'commit','-qm','Transfer owner');git(self.work,'push','-q','origin','main');git(self.work,'checkout','aoc/day01')
        with self.assertRaises(Blocked):self.resolve()
