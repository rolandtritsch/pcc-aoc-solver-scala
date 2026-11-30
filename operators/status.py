"""Read-only operator snapshot and exact task explanations."""
import json
from pathlib import Path
import shlex
import subprocess

from common import Blocked, git, now
from workflow import assignment
from infrastructure import Infrastructure


def runtime_snapshot(infra, company=None):
    tasks=infra.aws('ecs','list-tasks','--cluster','paperclip','--service-name','paperclip-aoc-runtime')['taskArns']
    if not tasks:return {'tasks':[],'error':'No runtime tasks'}
    # No credentials or raw process environments leave the container.
    code='''import json,pathlib,os
root=pathlib.Path('/workspaces/aoc')
p=root/'coordination/admission.json'
registry=json.loads(p.read_text()) if p.exists() else {'days':{}}
processes=[]; unreadable=[]
for d in pathlib.Path('/proc').iterdir():
 if not d.name.isdigit():continue
 try:
  if d.stat().st_uid!=1000:continue
  env=dict(v.split(b'=',1) for v in (d/'environ').read_bytes().split(b'\\0') if b'=' in v)
  if env.get(b'PAPERCLIP_COMPANY_ID',b'').decode()==TARGET_COMPANY_VALUE:
   processes.append({'pid':int(d.name),'run':env.get(b'PAPERCLIP_RUN_ID',b'').decode(),'command':(d/'comm').read_text().strip()})
 except FileNotFoundError:pass
 except PermissionError:unreadable.append(int(d.name))
print('AOC_STATUS '+json.dumps({'registry':registry,'processes':processes,'unreadable':unreadable}))
'''.replace('TARGET_COMPANY_VALUE',repr(company))
    results=[]
    for task in tasks:
        result=subprocess.run(['aws','--profile','roland','--region','eu-west-1','ecs','execute-command',
            '--cluster','paperclip','--task',task,'--container','aoc-runtime','--interactive',
            '--command','python3 -c '+shlex.quote(code)],capture_output=True,text=True,timeout=60)
        markers=[line.split('AOC_STATUS ',1)[1] for line in result.stdout.splitlines() if 'AOC_STATUS ' in line]
        if not markers:raise Blocked('Runtime status response missing; private ECS diagnostics required')
        results.append({'task':task,**json.loads(markers[-1])})
    return {'tasks':results}


def status(api,company,repository=None,infra=None):
    agents=api.request('GET',f'/companies/{company}/agents')
    runs=api.request('GET',f'/companies/{company}/live-runs')
    rows=api.request('GET',f'/companies/{company}/issues?status=backlog,todo,in_progress,blocked,in_review&limit=1000')
    controls=[]
    for row in rows:
        spec=assignment(row)
        if not spec or spec['stage']!='control':continue
        state,_=api.document(row['id'],'state')
        controls.append({'id':row['id'],'identifier':row['identifier'],'year':spec['year'],'day':spec['day'],
                         'status':row['status'],'state':state,'workspaceId':row.get('executionWorkspaceId')})
    result={'observedAt':now(),'company':company,'controls':controls,
            'agents':[{k:a.get(k) for k in ('id','name','status','lifecycleState','lifecycleError')} for a in agents],
            'liveRuns':[{k:r.get(k) for k in ('id','agentId','issueId','status','startedAt')} for r in runs]}
    if repository:
        repo=Path(repository)
        git(repo,'fetch','origin','main')
        progress=json.loads(git(repo,'show','origin/main:.aoc/progress.json'))
        result['repository']={'main':git(repo,'rev-parse','origin/main'),'acceptedParts':len(progress['parts']),
            'byYear':{str(y):sum(k.startswith(str(y)+'/') for k in progress['parts']) for y in range(2015,2019)}}
    if infra:result['runtime']=runtime_snapshot(infra,company)
    try:result['serverMetrics']=api.request('GET','/instance/server-metrics')
    except Blocked:result['serverMetrics']={'available':False}
    return result


def explain(api,company,task):
    row=api.request('GET','/issues/'+task)
    if row['companyId']!=company:raise Blocked('Task belongs to another company')
    result={'issue':{k:row.get(k) for k in ('id','identifier','title','status','executionWorkspaceId')},'assignment':assignment(row)}
    for key in ('state','decision','result','publication','submission','integration','qualification'):
        value,_=api.document(task,key)
        if value is not None:result[key]=value
    return result
