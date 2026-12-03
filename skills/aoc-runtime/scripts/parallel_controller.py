"""Bounded native-workspace day pipelines; Paperclip issues are projections."""
import json
import os
from pathlib import Path

from admission import Admission
from aoc_scheduler import eligible_days, work_identity
from common import Blocked, digest, finale, git, identity, named_lock, LockContention
from repository import load_progress
from workflow import ROLES, assignment


class ParallelController:
    def __init__(self, api, repo, site, owner, agent, root, project, year=2018, end_day=25, cap=3):
        self.api, self.repo, self.site, self.owner, self.agent = api, repo, site, owner, agent
        self.root, self.project, self.year, self.end_day = Path(root), project, year, end_day
        self.store = Admission(self.root / 'coordination', owner, cap)
        self.company = owner['company']
        self.environments = json.loads(os.environ.get('AOC_ENVIRONMENTS', '[]'))
        if self.environments and (len(set(self.environments)) != len(self.environments) or len(self.environments) < cap):
            raise Blocked('Distinct task environments must cover the day cap')
        agents = api.request('GET', f'/companies/{self.company}/agents')
        self.agents = {a['name']: a['id'] for a in agents if a['status'] != 'terminated'}

    def create(self, spec, parent=None, status='todo', workspace=None):
        body = {'title': f"AoC {spec['year']} Day{spec['day']:02} part{spec['part']}: {spec['stage']}",
                'description': json.dumps(spec, sort_keys=True), 'status': status,
                'assigneeAgentId': self.agent if spec['stage'] in ('control','integrate') else self.agents[ROLES[spec['stage']]],
                'projectId': self.project, 'parentId': parent,
                'idempotencyKey': digest(work_identity(spec)), 'allowDuplicate': True}
        if spec['stage'] in ('control','integrate'):
            body['executionWorkspacePreference'] = 'shared_workspace'
        elif workspace:
            body.update(executionWorkspaceId=workspace['id'],
                inheritExecutionWorkspaceFromIssueId=workspace['issue'],
                executionWorkspacePreference='reuse_existing',
                executionWorkspaceSettings={'mode':'isolated_workspace',
                    'workspaceStrategy':{'type':'git_worktree','existingBranch':spec['branch']}})
        else:
            # A raw commit SHA only resolves here when it is already present in
            # the project's local mirror; a day freshly admitted off a commit
            # the mirror has not fetched yet fails closed (HTTP 128, "Needed a
            # single revision"). `main` resolves through Paperclip's normal
            # branch-fetch path regardless of mirror staleness, and the day's
            # pinned commit is always main's tip at reservation time, so this
            # names the identical commit through a ref Paperclip can fetch.
            body.update(executionWorkspacePreference='isolated_workspace',
                executionWorkspaceSettings={'mode':'isolated_workspace','workspaceStrategy':{
                    'type':'git_worktree','baseRef':'main','branchTemplate':spec['branch']}})
        if spec.get('environmentId') and spec['stage'] not in ('control', 'integrate'):
            body['executionWorkspaceSettings']['environmentId'] = spec['environmentId']
        return self.api.request('POST',f'/companies/{self.company}/issues',body)

    def _reconcile_phase(self):
        """Resume/advance every already-admitted day; batch ready integrations.
        Never admits a new day -- that is _admit_phase's job, not this one's."""
        self.repo.assert_owner()
        rows = self.store.snapshot()
        projected=self.api.request('GET',f'/companies/{self.company}/issues?status=backlog,todo,in_progress,blocked,in_review&limit=1000')
        for short in projected:
            if not short['title'].startswith('AoC ') or ': control' not in short['title']:continue
            control=self.api.request('GET','/issues/'+short['id']); spec=assignment(control)
            if not spec or not spec.get('parallel') or spec['generation']!=self.owner['generation']:continue
            key=f"{spec['year']}/{spec['day']:02}"
            reservation=rows.get(key)
            if (not reservation or reservation['phase']=='released' or reservation['attemptId']!=spec['attemptId']
                    or reservation['controlId'] not in (None,control['id'])):
                raise Blocked('Active control lacks its durable reservation; reconcile before admission')
            if reservation['controlId'] is None:
                self.store.bind_control(key,spec['attemptId'],control['id'])
        rows = self.store.snapshot()
        advanced=[]
        failures={}
        for key,row in rows.items():
            if row['owner'] != self.owner or row['phase']=='released': continue
            if row.get('controlId'):
                # One control's failure (e.g. a transient create() idempotency
                # mismatch) must never starve every day positioned after it in
                # this dict's iteration order -- see the 2026-12-03 incident
                # where Day18/Day20 sat unadvanced for 7+ hours because of
                # exactly this.
                try:
                    self.advance(row['controlId'])
                except (Blocked, LockContention) as error:
                    failures[key]=str(error)
                    continue
                advanced.append(key)
        ready=[]
        for row in self.store.snapshot().values():
            if row['owner']!=self.owner or row['phase']=='released' or not row.get('controlId'):continue
            control=self.api.request('GET','/issues/'+row['controlId'])
            state,_=self.api.document(control['id'],'state')
            if state and state.get('phase') in ('integrating','integrated'):
                ready.append((control['id'],assignment(control),state))
        integrated=False
        if ready and not any(': integrate' in row['title'] for row in projected):
            batch_key=digest([(control,state['inputCommit'],state.get('integrationAttempts',0)) for control,_,state in ready])
            first=ready[0][1]
            integration_spec={**first,'stage':'integrate','attemptId':batch_key,'attempt':0,
                              'controls':[control for control,_,_ in ready]}
            self.create(integration_spec)
            integrated=True
        return advanced,integrated,failures

    def _admit_phase(self):
        """Create a new day control for every free capacity slot. Never
        touches an already-admitted day's state -- that is _reconcile_phase's
        job, not this one's."""
        self.repo.sync()
        progress = load_progress(self.repo,self.site.account)
        base = git(self.repo.path,'rev-parse','HEAD')
        selected = []
        for year,day,part in eligible_days(progress,self.year,self.end_day):
            key=f'{year}/{day:02}'
            branch=f"aoc/{self.owner['generation']}/{year}/day{day:02}"
            try: reservation=self.store.reserve(key,base,branch,self.environments)
            except Blocked as error:
                if str(error)=='All day slots occupied': break
                raise
            spec={'schema':'aoc-task-v1',**self.owner,'stage':'control','year':year,'day':day,
                  'part':part,'attempt':0,'attemptId':reservation['attemptId'],
                  'baseCommit':reservation['baseCommit'],'branch':reservation['branch'],'environmentId':reservation.get('environmentId'),'parallel':True}
            control=self.create(spec,status='backlog')
            self.store.bind_control(key,reservation['attemptId'],control['id'])
            self.advance(control['id'])
            selected.append(key)
        return selected

    def reconcile(self, task):
        """Day reconciliation routine entry point: resume/advance existing
        days only. Shares no lock or deterministic work with admit()."""
        advanced,integrated,failures=self._reconcile_phase()
        result={'outcome':'reconciled','days':advanced,'integrationBatchCreated':integrated,'failures':failures}
        self.api.put_document(task,'decision',result)
        self.api.finish(task,self.agent,self.company)
        return result

    def admit(self, task):
        """Day admission routine entry point: fill free capacity only.
        Shares no lock or deterministic work with reconcile()."""
        selected=self._admit_phase()
        result={'outcome':'dispatched','days':selected,'occupied':sum(r['phase']!='released' for r in self.store.snapshot().values())}
        self.api.put_document(task,'decision',result)
        self.api.finish(task,self.agent,self.company)
        return result

    def tick(self, task):
        """Legacy combined entry point, preserved for the single-routine
        'Parallel day selection' / serial 'daily-selection' modes."""
        self._reconcile_phase()
        selected=self._admit_phase()
        result={'outcome':'dispatched','days':selected,'occupied':sum(r['phase']!='released' for r in self.store.snapshot().values())}
        self.api.put_document(task,'decision',result)
        self.api.finish(task,self.agent,self.company)
        return result

    def integrate(self, task, spec):
        ready=[]
        for control_id in spec['controls']:
            control=self.api.request('GET','/issues/'+control_id)
            state,_=self.api.document(control_id,'state')
            if state and state.get('phase') in ('integrating','integrated'):
                ready.append((control_id,assignment(control),state))
        from integrator import integrate
        try:
            completed=integrate(self.api,self.root,self.owner,self.agent,self.site.account,ready)
            result={'outcome':'integrated','controls':completed}
        except LockContention:
            result={'outcome':'wait','reason':'Another integrator is active'}
        except Blocked as error:
            for control_id,_,state in ready:
                state['integrationAttempts']=state.get('integrationAttempts',0)+1
                state['integrationError']=str(error)
                if state['integrationAttempts']>=3:state['phase']='needs_operator'
                self.api.put_document(control_id,'state',state)
            result={'outcome':'blocked','reason':str(error)}
        self.api.put_document(task,'decision',result)
        self.api.finish(task,self.agent,self.company)
        if result['outcome']=='integrated' and result['controls']:
            self.api.request('POST',f'/companies/{self.company}/issues',{
                'title':'AoC refill parallel day slots','description':'Fill available day slots after verified integration.',
                'status':'todo','assigneeAgentId':self.agent,'projectId':self.project,
                'executionWorkspacePreference':'shared_workspace',
                'idempotencyKey':'refill-'+spec['attemptId']})
        return result

    def advance(self, control_id):
        with named_lock(self.root / 'coordination', control_id):
            return self._advance(control_id)

    def _advance(self, control_id):
        # No LLM/build runs while the per-control transition lock is held.
        control=self.api.request('GET','/issues/'+control_id)
        spec=assignment(control)
        if not spec or spec['generation']!=self.owner['generation']:
            raise Blocked('Parallel control identity mismatch')
        state,_=self.api.document(control_id,'state')
        state=state or {'part':spec['part'],'stage':'gather','attempt':0,
                        'inputCommit':spec['baseCommit'],'parts':{}}
        if state.get('phase') in ('integrating','integrated','needs_operator'):
            return state
        if not state.get('pending'):
            stage=state['stage']
            if stage=='solve' and finale(spec['year'],spec['day'],state['part']):
                stage=state['stage']='submit'
            page=self.site.page(spec['year'],spec['day'])
            child_spec={**spec,'part':state['part'],'stage':stage,'attempt':state['attempt'],
                        'inputCommit':state['inputCommit']}
            if page['complete']>=state['part']: child_spec['mode']='compare_only'
            if state.get('repairReason'): child_spec['repairReason']=state['repairReason']
            state['pending']=child_spec
            self.api.put_document(control_id,'state',state)
        child_spec=state['pending']
        child=self.create(child_spec,control_id,workspace=state.get('workspace'))
        if control.get('status')=='backlog':
            self.api.request('PATCH','/issues/'+control_id,{'status':'blocked',
                'unblockDescriptor':{'owner':{'agentId':self.agent},
                    'action':'Advance specialist results and publish the verified day batch'}})
        result,_=self.api.document(child['id'],'result')
        if not result: return {'outcome':'wait','task':child['id']}
        if result.get('assignment')!=child_spec: raise Blocked('Parallel result assignment mismatch')
        if child['status']!='done': return {'outcome':'wait','reason':'stage disposition pending'}
        # Remote restoration runs after command exit: no successor until the
        # adapter run is terminal, even if its result document already exists.
        live=self.api.request('GET',f'/companies/{self.company}/live-runs')
        if any(r.get('issueId')==child['id'] for r in live):
            return {'outcome':'wait','reason':'remote workspace restoration pending'}
        stage=child_spec['stage']
        expected={'gather':'gathered','solve':'published','submit':'accepted'}[stage]
        candidate = stage=='gather' and result['outcome']=='candidate_verified'
        if result['outcome']!=expected and not candidate:
            if result['outcome']=='reconcile_failed':
                state.update(phase='needs_operator',error='RECONCILE_FAILED: '+result.get('reason','Existing candidate did not verify'))
            elif result['outcome']=='uncertain':
                state.update(phase='needs_operator',error='Uncertain POST: reconcile before retry')
            elif state['attempt']>=8:
                state.update(phase='needs_operator',error=result.get('reason',result['outcome']))
            else:
                state['attempt']+=1
                if result['outcome']=='rejected':
                    rejections,_=self.api.document(control_id,'rejections'); rejections=rejections or {}
                    if result.get('receipt'):
                        answers=rejections.setdefault(str(state['part']),[])
                        if result['receipt']['answer'] not in answers: answers.append(result['receipt']['answer'])
                    self.api.put_document(control_id,'rejections',rejections)
                    state['stage']='solve'
                    state['repairReason']=result.get('reason') or 'Previous answer was rejected. Derive and verify a correction.'
                state.pop('pending',None)
            self.api.put_document(control_id,'state',state)
            return state
        binding=child.get('executionWorkspaceId')
        if not binding: raise Blocked('Completed native stage has no workspace binding')
        state['workspace']={'id':binding,'issue':child['id']}
        if stage=='gather' and not candidate:
            state.update(stage='solve',inputCommit=result['commit'])
        elif stage=='solve' or candidate:
            receipt=result['receipt']
            if receipt['owner']!=self.owner or any(receipt[k]!=spec[k] for k in ('year','day')) or receipt['part']!=state['part']:
                raise Blocked('Publication belongs to another day/owner')
            self.api.put_document(control_id,'publication',receipt)
            state.update(stage='submit',inputCommit=receipt['commit'])
        else:
            if result.get('site',{}).get('account')!=self.site.account or result['site']['complete']<state['part']:
                raise Blocked('Same-account site acceptance missing')
            state['parts'][str(state['part'])]={k:v for k,v in result.items() if k!='assignment'}
            if state['part']==1:
                state.update(part=2,stage='gather',attempt=0)
            else:
                state['phase']='integrating'
        state.pop('pending',None)
        state.pop('repairReason',None)
        self.api.put_document(control_id,'state',state)
        if state.get('phase')=='integrating': return state
        return self._advance(control_id)
