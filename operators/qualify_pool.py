"""Exercise the exact admission implementation on separate ECS/EFS clients."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shlex
import subprocess
import uuid

from common import Blocked

ROOT=Path(__file__).resolve().parent.parent


def execute(task,code,user=False):
    prefix=''
    if user:code='import os; os.setgroups([]); os.setgid(1000); os.setuid(1000); '+code
    result=subprocess.run(['aws','--profile','roland','--region','eu-west-1','ecs','execute-command',
        '--cluster','paperclip','--task',task,'--container','aoc-runtime','--interactive',
        '--command',prefix+'python3 -c '+shlex.quote(code)],capture_output=True,text=True,timeout=60)
    markers=[line.split('AOC_POOL_PROOF ',1)[1] for line in result.stdout.splitlines() if 'AOC_POOL_PROOF ' in line]
    if not markers:
        from tempfile import NamedTemporaryFile
        with NamedTemporaryFile(mode='w',prefix='aoc-pool-',suffix='.log',delete=False) as out:
            out.write(result.stdout+result.stderr);diagnostic=out.name
        raise Blocked('Pool qualification response missing; private diagnostic '+diagnostic)
    return json.loads(markers[-1])


def qualify(infra):
    tasks=infra.aws('ecs','list-tasks','--cluster','paperclip','--service-name','paperclip-aoc-runtime')['taskArns']
    if len(tasks)!=3:raise Blocked('Exactly three runtime tasks required')
    tasks=sorted(tasks);nonce=uuid.uuid4().hex
    root='/workspaces/aoc/qualification/pool-'+nonce
    files={name:base64.b64encode((ROOT/'skills/aoc-runtime/scripts'/name).read_bytes()).decode()
           for name in ('common.py','admission.py')}
    code='''import base64,json,os,pathlib
root=pathlib.Path(ROOT)
(root/'scripts').mkdir(parents=True)
for name,content in FILES.items():(root/'scripts'/name).write_bytes(base64.b64decode(content))
for path in [root,*root.rglob('*')]:os.chown(path,1000,1000)
print('AOC_POOL_PROOF '+json.dumps({'root':str(root)}))
'''.replace('ROOT',repr(root)).replace('FILES',repr(files))
    execute(tasks[0],code)
    common=f"import sys,json,time,pathlib; sys.path.insert(0,{root!r}+'/scripts'); from admission import Admission; from common import Blocked; owner={{'company':'qualification','generation':{nonce!r}}}; root=pathlib.Path({root!r}); "
    identities=[]
    for task in tasks:
        code="import json,pathlib; print('AOC_POOL_PROOF '+json.dumps({'taskId':pathlib.Path('/run/aoc/task-id').read_text().strip(),'cache':str(pathlib.Path('/home/paperclip/.cache').resolve())}))"
        result=execute(task,code,user=True)
        if result['taskId']!=task.rsplit('/',1)[-1] or result['taskId'] not in result['cache']:
            raise Blocked('Task metadata/cache identity mismatch')
        identities.append(result)
    initial=execute(tasks[0],common+"store=Admission(root/'leases',owner); r=store.reserve('2018/01','base','branch'); print('AOC_POOL_PROOF '+json.dumps(r))",user=True)
    def race(task):
        run=nonce+'-'+task.rsplit('/',1)[-1]
        code=common+f"store=Admission(root/'leases',owner); run={run!r}\ntry:\n token=store.claim('2018/01',{initial['attemptId']!r},run,ttl=1); result={{'won':True,'run':run,'fence':token}}\nexcept Blocked:result={{'won':False,'run':run}}\nprint('AOC_POOL_PROOF '+json.dumps(result))"
        return execute(task,code,user=True)
    with ThreadPoolExecutor(3) as pool:race_results=list(pool.map(race,tasks))
    winners=[r for r in race_results if r['won']]
    if len(winners)!=1:raise Blocked('Cross-task admission did not produce exactly one holder')
    winner=winners[0]
    code=common+f"store=Admission(root/'leases',owner); time.sleep(2); rejected=False\ntry:store.renew('2018/01',{initial['attemptId']!r},{winner['run']!r},{winner['fence']})\nexcept Blocked:rejected=True\nassert rejected, 'Expired renewal succeeded'\nstore.stopped('2018/01',{initial['attemptId']!r},{winner['run']!r},{{'runId':{winner['run']!r},'remoteStopped':True}})\nnew=store.claim('2018/01',{initial['attemptId']!r},'replacement'); assert new>{winner['fence']}\nprint('AOC_POOL_PROOF '+json.dumps({{'expiredRenewRejected':rejected,'newFence':new}}))"
    takeover=execute(tasks[1],code,user=True)
    execute(tasks[0],common+"store=Admission(root/'capacity',owner); store.reserve('2018/01','base','one'); store.reserve('2018/02','base','two'); print('AOC_POOL_PROOF {}')",user=True)
    def capacity(item):
        index,task=item
        code=common+f"store=Admission(root/'capacity',owner)\ntry:\n store.reserve('2018/{index+3:02}','base','branch'); result={{'won':True}}\nexcept Blocked:result={{'won':False}}\nprint('AOC_POOL_PROOF '+json.dumps(result))"
        return execute(task,code,user=True)
    with ThreadPoolExecutor(3) as pool:capacity_results=list(pool.map(capacity,enumerate(tasks)))
    if sum(r['won'] for r in capacity_results)!=1:raise Blocked('Cross-task capacity exceeded three days')
    return {'tasks':tasks,'identities':identities,'qualificationRoot':root,'oneHolderAcrossThreeTasks':True,
            'expiredRenewRejected':takeover['expiredRenewRejected'],'fenceMonotonicAcrossTasks':takeover['newFence']>winner['fence'],
            'capacityRaceWithTwoOccupied':True}
