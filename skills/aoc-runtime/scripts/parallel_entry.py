"""Native workspace execution path; serial generations retain their old launcher."""
import json
import os
from pathlib import Path
import sys

from common import Blocked, LockContention, git, named_lock, read_json, write_json, cleanup_run_sbt
from execution_holder import Holder
from native_repository import NativeRepository
from parallel_controller import ParallelController
from publication import verify
from repository import Repository
from aoc_site import Site
from stages import gather, submit
from submission_gate import SubmissionGate
from workflow import complete_stage, stage_notifier


def fence_check(root, owner, spec):
    from admission import Admission
    store=Admission(root/'coordination',owner)
    def check():
        with store.effect(f"{spec['year']}/{spec['day']:02}",spec['attemptId'],
                          os.environ['PAPERCLIP_RUN_ID'],int(os.environ['AOC_FENCE_TOKEN'])):
            pass
    return check


def publish_repository(api,row,owner,spec,root):
    return NativeRepository.resolve(api,row,owner,spec,fence_check(root,owner,spec))


def run(args, context):
    api,task,row,spec,owner,root=context
    run_id=os.environ['PAPERCLIP_RUN_ID']
    os.environ['SBT_GLOBAL_SERVER_DIR']='/tmp/aoc-sbt-'+run_id
    task_id=os.environ.get('AOC_TASK_ID')
    if not task_id:
        raise Blocked('Parallel runtime requires verified ECS task identity')
    cache=Path('/workspaces/.cache/tasks')/task_id/'runs'/run_id
    cache.mkdir(parents=True,exist_ok=True)
    options=f"-Dsbt.global.base={cache}/sbt -Dsbt.boot.directory={cache}/boot -Xmx1536m -XX:ActiveProcessorCount=2"
    os.environ['JAVA_TOOL_OPTIONS']=os.environ.get('JAVA_TOOL_OPTIONS','')+' '+options

    role=os.environ['AOC_ROLE']
    if role=='cto':
        name=('control-'+task) if spec else ('scheduler-'+owner['generation'])
        lock_name=task if spec else 'scheduler'
        try:
            with named_lock(root/'coordination',lock_name+'-invocation'):
                repo=Repository.prepare(root,name,owner)
                site=Site(os.environ['AOC_SESSION'],os.environ['AOC_ACCOUNT'])
                controller=ParallelController(api,repo,site,owner,os.environ['PAPERCLIP_AGENT_ID'],root,
                    os.environ['AOC_PROJECT_ID'],int(os.environ.get('AOC_YEAR','2018')),
                    int(os.environ.get('AOC_END_DAY','25')),int(os.environ['AOC_PARALLEL_DAYS']))
                if spec:
                    result=controller.advance(task)
                    api.put_document(task,'decision',result)
                else:
                    result=controller.tick(task)
        except LockContention:
            result={'outcome':'wait','reason':'coordination already active'}
            if not spec:
                api.put_document(task,'decision',result)
                api.finish(task,os.environ['PAPERCLIP_AGENT_ID'],owner['company'])
        finally:
            cleanup_run_sbt(run_id, os.environ.get('SBT_GLOBAL_SERVER_DIR'))
        print(json.dumps({'type':'text','part':{'type':'text','text':json.dumps(result)}}))
        return 0
    if not spec or not spec.get('parallel') or spec['stage']!={'problem-gatherer':'gather','problem-solver':'solve','problem-submitter':'submit'}[role]:
        raise Blocked('Parallel role/stage identity mismatch')
    with stage_notifier(api,task,spec), Holder(root/'coordination',owner,spec,run_id) as holder:
        os.environ['AOC_FENCE_TOKEN']=str(holder.fence)
        repo=NativeRepository.resolve(api,row,owner,spec,holder.check)
        saved,_=api.document(task,'result')
        if saved:
            complete_stage(api,task,spec,saved,notify=False)
            return 0
        if spec['stage']=='gather':
            site=Site(os.environ['AOC_SESSION'],os.environ['AOC_ACCOUNT'])
            result=gather(repo,site,spec)
        elif spec['stage']=='submit':
            site=Site(os.environ['AOC_SESSION'],os.environ['AOC_ACCOUNT'])
            receipt,_=api.document(row['parentId'],'publication')
            rejected,_=api.document(row['parentId'],'rejections')
            checkpoint=root/'submissions'/(task+'.json')
            prior,_=api.document(task,'submission')
            if prior and not checkpoint.exists():write_json(checkpoint,prior)
            with SubmissionGate(root/'account-submissions',site.account,spec,holder.check) as gate:
                def persist(value):
                    gate.record(value)
                    api.put_document(task,'submission',value)
                result=submit(repo,site,spec,receipt,checkpoint,persist=persist,
                    rejected_answers=(rejected or {}).get(str(spec['part']),[]),gate=gate)
                if result.get('outcome')=='accepted':gate.record(result)
        else:
            journal=read_json(root/'publications'/(task+'.json'))
            if journal and journal['assignment']==spec and not git(repo.path,'status','--porcelain'):
                receipt=verify(repo,spec['year'],spec['day'],spec['part'],journal['answer'])
                complete_stage(api,task,spec,{'outcome':'published','receipt':receipt},notify=False)
                return 0
            from entry import run_model
            env={**os.environ,'AOC_REPO_DIR':str(repo.path),'AOC_ASSIGNMENT':json.dumps(spec),
                 'AOC_RUNTIME_DIR':str(Path(__file__).resolve().parent.parent)}
            prompt=sys.stdin.read()+'\n\nAssigned stage (authoritative):\n'+json.dumps(spec)
            prompt+='\nUse the assigned Paperclip workspace and branch. Preserve all earlier parts. Publish with python3 "$AOC_RUNTIME_DIR/scripts/entry.py" publish --answer ANSWER --files PATH ...'
            fresh=[];skip=False
            for argument in args:
                if skip:skip=False;continue
                if argument in ('--session','-s'):skip=True
                elif argument not in ('--continue','-c') and not argument.startswith('--session='):fresh.append(argument)
            code=run_model(['/usr/local/bin/opencode',*fresh],repo.path,prompt,env)
            if code:raise Blocked('Solver failed; native attempt preserved')
            saved,_=api.document(task,'result')
            if not saved:raise Blocked('Solver exited without published result')
            return 0
        holder.check()
        complete_stage(api,task,spec,result,notify=False)
    print(json.dumps({'type':'text','part':{'type':'text','text':json.dumps(result)}}))
    return 0
