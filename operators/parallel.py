"""Bind the parallel generation to a year project and explicit task workers."""
import json

from common import Blocked, days
from company import assert_quiet


def configure(api,company,project,environments,year=2018,end_day=25,cap=3):
    if type(cap) is not int or not 1 <= cap <= 50 or not 2015 <= year <= 2025 or not 1 <= end_day <= days(year):
        raise Blocked('Invalid parallel capacity or calendar window')
    if len(set(environments))!=len(environments) or len(environments)<cap:
        raise Blocked('Distinct task environments must cover the parallel cap')
    state=assert_quiet(api,company)
    project_row=api.request('GET','/projects/'+project)
    if project_row['companyId']!=company:raise Blocked('Year project belongs to another company')
    for environment in environments:
        row=api.request('GET','/environments/'+environment)
        if row.get('driver')!='ssh':raise Blocked('Parallel workers require tested SSH environments')
    for agent in state['agents']:
        if agent['status']=='terminated':continue
        config=api.request('GET','/agents/'+agent['id']+'/configuration')
        adapter=config['adapterConfig'];env=adapter.setdefault('env',{})
        values={'AOC_PARALLEL_DAYS':str(cap),'AOC_YEAR':str(year),'AOC_END_DAY':str(end_day),
                'AOC_PROJECT_ID':project,'AOC_ENVIRONMENTS':json.dumps(environments)}
        env.update({k:{'type':'plain','value':v} for k,v in values.items()})
        runtime=config.get('runtimeConfig') or {}
        slots=1 if agent['name']=='Problem Submitter' else cap
        runtime['heartbeat']={**runtime.get('heartbeat',{}),'enabled':False,'maxConcurrentRuns':slots}
        metadata=config.get('metadata') or {}
        metadata['aoc']={**metadata.get('aoc',{}),'parallelDays':cap,'year':year,'endDay':end_day,
                         'projectId':project,'workerEnvironments':environments}
        saved=api.request('PATCH','/agents/'+agent['id'],{'expectedConfigurationRevision':config['configurationRevision'],
            'adapterConfig':adapter,'runtimeConfig':runtime,'metadata':metadata})
        readback=api.request('GET','/agents/'+agent['id']+'/configuration')
        if readback.get('runtimeConfig',{}).get('heartbeat',{}).get('maxConcurrentRuns')!=slots:
            raise Blocked('Parallel agent slots did not persist')
    routines=[r for r in state['routines'] if r['status']!='archived']
    if len(routines)!=2:raise Blocked('Exactly two selection routines required (admission + reconciliation)')
    for routine in routines:
        api.request('PATCH','/routines/'+routine['id'],{'projectId':project})
    return {'company':company,'parallelDays':cap,'year':year,'endDay':end_day,'project':project,
            'workers':environments,'paused':True}


def pool_environments(api,infra,company,base_environment,size=3,previous=None):
    """One stable environment per ECS worker; retain mappings for live tasks."""
    if type(size) is not int or not 1<=size<=50:
        raise Blocked('Invalid worker pool size')
    assert_quiet(api,company)
    base=api.request('GET','/environments/'+base_environment)
    config=base['config']
    if not config.get('privateKeySecretRef') or not config.get('knownHosts'):
        raise Blocked('Pool requires an authenticated host pin and company-local SSH key reference')
    tasks=infra.aws('ecs','list-tasks','--cluster','paperclip','--service-name','paperclip-aoc-runtime')['taskArns']
    details=infra.aws('ecs','describe-tasks','--cluster','paperclip','--tasks',*tasks)['tasks']
    if len(details)!=size or any(t.get('lastStatus')!='RUNNING' or t.get('healthStatus')!='HEALTHY' for t in details):
        raise Blocked(f'{size} healthy runtime tasks required before pool binding')
    live={t['taskArn']:t for t in details}
    previous=previous or []
    selected={r['slot']:r['task'] for r in previous if r['task'] in live}
    remaining=sorted(set(live)-set(selected.values()))
    for slot in range(size):
        if slot not in selected:selected[slot]=remaining.pop(0)
    rows=api.request('GET',f'/companies/{company}/environments')
    result=[]
    pin_fields=config['knownHosts'].strip().splitlines()[0].split()
    if len(pin_fields)<3:raise Blocked('Host pin is not a recognized known-hosts entry')
    for slot,task in sorted(selected.items()):
        networks=[n for c in live[task]['containers'] for n in c.get('networkInterfaces',[])]
        host=next(n['privateIpv4Address'] for n in networks if n.get('privateIpv4Address'))
        name=f'AoC worker {company} {slot}'
        worker_config={k:v for k,v in config.items() if k in ('port','username','remoteWorkspacePath','useHostAuth','strictHostKeyChecking','privateKeySecretRef')}
        worker_config.update(host=host,knownHosts=host+' '+' '.join(pin_fields[1:])+'\n')
        existing=next((r for r in rows if r['name']==name),None)
        body={'name':name,'driver':'ssh','config':worker_config,
              'metadata':{'aocWorker':{'company':company,'slot':slot,'taskArn':task}}}
        if existing:
            row=api.request('PATCH','/environments/'+existing['id']+'?companyId='+company,{k:v for k,v in body.items() if k!='driver'})
        else:
            row=api.request('POST',f'/companies/{company}/environments',body)
        probe=api.request('POST','/environments/'+row['id']+'/probe?companyId='+company,{})
        if not probe.get('ok'):raise Blocked('Task worker SSH probe failed')
        result.append({'slot':slot,'task':task,'environment':row['id'],'host':host})
    return result
