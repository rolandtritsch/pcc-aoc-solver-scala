"""Scoped, reversible test recovery; accepted Git/site facts are never reset."""
from copy import deepcopy
import json
from pathlib import Path
import shlex
import subprocess
import uuid

from common import Blocked, digest, now, read_json, write_json
from company import assert_quiet, quiesce
from status import runtime_snapshot
from workflow import assignment


def restart_state(spec, state, child, result, scope, suffix, account):
    """Reduce a stopped attempt to its last durable boundary before requeue."""
    spec,state=deepcopy(spec),deepcopy(state)
    if state.get('phase') in ('integrating','integrated'):
        return spec,state,None
    publication=None
    pending=state.get('pending')
    if result:
        if result.get('assignment')!=pending:
            raise Blocked('Reset result does not match pending assignment')
        outcome=result['outcome']
        if outcome in ('intent','uncertain'):
            state.update(phase='needs_operator',error='Uncertain POST preserved; reconcile site before retry')
            return spec,state,None
        if outcome=='gathered':state.update(stage='solve',inputCommit=result['commit'])
        elif outcome=='published':
            publication=result['receipt']
            if publication.get('owner')!={'company':spec['company'],'generation':spec['generation']}:
                raise Blocked('Reset cannot adopt a foreign publication')
            state.update(stage='submit',inputCommit=publication['commit'])
        elif outcome=='accepted':
            site=result.get('site',{})
            if site.get('account')!=account or site.get('complete',0)<state['part']:
                raise Blocked('Reset acceptance evidence is not authenticated for this part')
            state.setdefault('parts',{})[str(state['part'])]={k:v for k,v in result.items() if k!='assignment'}
            if state['part']==1:state.update(part=2,stage='gather',attempt=0)
            else:
                state.update(phase='integrating');state.pop('pending',None)
                return spec,state,None
        elif outcome=='rejected':
            state.update(stage='solve',repairReason='Previous answer was explicitly rejected; correct it from first principles.')
    if state.get('phase')=='needs_operator' and 'Uncertain' in state.get('error',''):
        return spec,state,None
    state.pop('pending',None)
    state.pop('outcome',None)
    state.pop('error',None)
    state.pop('integrationError',None)
    state.update(attempt=state.get('attempt',0)+1,phase='queued')
    if scope=='hard':
        spec['branch']=spec['branch'].split('/reset-')[0]+'/reset-'+suffix
        state.pop('workspace',None)
    elif child and child.get('executionWorkspaceId'):
        state['workspace']={'id':child['executionWorkspaceId'],'issue':child['id']}
    return spec,state,publication


def plan(api,company,scope,year=2018):
    if scope not in ('soft','hard'):raise Blocked('Test reset requires soft or hard scope')
    agents=api.request('GET',f'/companies/{company}/agents')
    cto=next(a for a in agents if a['name']=='CTO')
    metadata=(cto.get('metadata') or {}).get('aoc',{})
    rows=api.request('GET',f'/companies/{company}/issues?status=backlog,todo,in_progress,blocked,in_review&limit=1000')
    controls=[]
    for row in rows:
        spec=assignment(row)
        if spec and spec.get('parallel') and spec['stage']=='control' and spec['year']==year:
            controls.append(row['id'])
    body={'company':company,'generation':metadata['generation'],'account':metadata['account'],
          'scope':scope,'year':year,'controls':sorted(controls),'resetId':uuid.uuid4().hex[:12],
          'preserves':['main history','accepted solutions and receipts','pending POST intents','cooldowns','fence counters'],
          'hardBehavior':'Retain old workspace as quarantine; create a fresh day branch from the last published predecessor'}
    return {'schema':1,'action':'reset-test','plan':body,'planHash':digest(body),'createdAt':now(),'steps':{}}


def reset_registry(infra,owner,changes,operation):
    tasks=infra.aws('ecs','list-tasks','--cluster','paperclip','--service-name','paperclip-aoc-runtime')['taskArns']
    if not tasks:raise Blocked('No runtime available for fenced reset')
    payload={'owner':owner,'changes':changes,'operation':operation}
    code='''import fcntl,json,os,pathlib
root=pathlib.Path('/workspaces/aoc/coordination')
payload=PAYLOAD
with open(root/'admission.lock','a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX)
 path=root/'admission.json'; state=json.loads(path.read_text()) if path.exists() else {'schema':1,'days':{}}
 for key,change in payload['changes'].items():
  row=state['days'][key]
  if row['owner']!=payload['owner'] or row['attemptId']!=change['attemptId']:raise RuntimeError('Reset reservation identity changed')
  if row.get('lastReset')==payload['operation']:continue
  row.update(holderRunId=None,expiresAt=0,fenceToken=row['fenceToken']+1,phase='repair',branch=change['branch'],lastReset=payload['operation'])
 temporary=path.with_name(path.name+'.reset-new')
 with open(temporary,'w',opener=lambda p,f:os.open(p,f,0o600)) as out:
  json.dump(state,out);out.flush();os.fsync(out.fileno())
 temporary.replace(path)
print('AOC_RESET_REGISTRY '+json.dumps({'operation':payload['operation'],'days':sorted(payload['changes'])}))
'''.replace('PAYLOAD',repr(payload))
    result=subprocess.run(['aws','--profile','roland','--region','eu-west-1','ecs','execute-command',
        '--cluster','paperclip','--task',tasks[0],'--container','aoc-runtime','--interactive',
        '--command','python3 -c '+shlex.quote(code)],capture_output=True,text=True,timeout=60)
    markers=[line.split('AOC_RESET_REGISTRY ',1)[1] for line in result.stdout.splitlines() if 'AOC_RESET_REGISTRY ' in line]
    if not markers:raise Blocked('Reset registry response uncertain; read operation marker before retry')
    return json.loads(markers[-1])


def apply(api,infra,record,path,approval):
    body=record['plan'];company=body['company'];owner={'company':company,'generation':body['generation']}
    if digest(body)!=record['planHash'] or approval!=record['planHash']:
        raise Blocked('Exact saved test-reset plan hash required')
    if record.get('steps',{}).get('complete'):return record['steps']['complete']
    quiesce(api,company)
    snapshot=runtime_snapshot(infra,company)
    if any(t['processes'] or t['unreadable'] for t in snapshot['tasks']):
        raise Blocked('Remote stop proof incomplete; no holders or workspaces changed')
    record['steps']['stopped']={'at':now(),'tasks':[t['task'] for t in snapshot['tasks']]}
    write_json(path,record)
    changes={}
    for control_id in body['controls']:
        key='control:'+control_id
        if key in record['steps']:
            changes.update(record['steps'][key]['registry']);continue
        row=api.request('GET','/issues/'+control_id);spec=assignment(row)
        if not spec or spec['company']!=company or spec['generation']!=body['generation']:
            raise Blocked('Control owner changed since reset planning')
        state,_=api.document(control_id,'state')
        if not state:raise Blocked('Missing control state; repair creation journal first')
        pending=state.get('pending');child=None;result=None
        if pending:
            children=api.request('GET',f'/companies/{company}/issues?parentId={control_id}&limit=1000')
            children=[api.request('GET','/issues/'+c['id']) for c in children]
            child=next((c for c in children if assignment(c)==pending),None)
            if child:
                result,_=api.document(child['id'],'result')
                if child['status'] not in ('done','cancelled'):
                    api.request('PATCH','/issues/'+child['id'],{'status':'done' if result else 'cancelled'})
        if result and result.get('outcome')=='rejected' and result.get('receipt'):
            rejected,_=api.document(control_id,'rejections'); rejected=rejected or {}
            answers=rejected.setdefault(str(state['part']),[])
            if result['receipt']['answer'] not in answers:answers.append(result['receipt']['answer'])
            api.put_document(control_id,'rejections',rejected)
        new_spec,new_state,publication=restart_state(spec,state,child,result,body['scope'],body['resetId'],body['account'])
        if publication:api.put_document(control_id,'publication',publication)
        if new_spec!=spec:
            workspace=state.get('workspace') or ({'id':child['executionWorkspaceId']} if child and child.get('executionWorkspaceId') else None)
            if workspace:
                old=api.request('GET','/execution-workspaces/'+workspace['id'])
                api.request('PATCH','/execution-workspaces/'+workspace['id'],{'metadata':{
                    **(old.get('metadata') or {}),'aocResetQuarantine':{'operation':body['resetId'],'at':now()}},
                    'cleanupReason':'Retained during approved test reset; preserve unpublished files'})
            api.request('PATCH','/issues/'+control_id,{'description':json.dumps(new_spec,sort_keys=True)})
        api.put_document(control_id,'state',new_state)
        day=f"{spec['year']}/{spec['day']:02}"
        update={day:{'attemptId':spec['attemptId'],'branch':new_spec['branch']}}
        record['steps'][key]={'registry':update,'oldSpec':spec,'newSpec':new_spec,'state':new_state}
        changes.update(update);write_json(path,record)
    record['steps']['registry']=reset_registry(infra,owner,changes,body['resetId'])
    write_json(path,record)
    for agent in api.request('GET',f'/companies/{company}/agents'):
        api.request('POST','/agents/'+agent['id']+'/runtime-state/reset-session',{})
    assert_quiet(api,company)
    record['steps']['complete']={'company':company,'scope':body['scope'],'controls':body['controls'],
        'paused':True,'preserved':body['preserves'],'next':'Qualify/resume and trigger one selection occurrence'}
    write_json(path,record)
    return record['steps']['complete']



def dispatch(api,infra,args):
    if not args.company or not args.record:
        raise Blocked('Reset requires --company and a saved --record')
    if args.phase == 'plan':
        if args.record.exists(): raise Blocked('Preserve the existing reset record; choose a fresh path')
        record=plan(api,args.company,args.scope,args.year)
        write_json(args.record,record)
        return {k:v for k,v in record.items() if k!='steps'}
    record=read_json(args.record)
    if not record or record.get('action')!='reset-test': raise Blocked('Invalid reset record')
    if args.phase == 'verify':
        return {'complete':record.get('steps',{}).get('complete'),'quiet':bool(assert_quiet(api,args.company))}
    return apply(api,infra,record,args.record,args.approval)
