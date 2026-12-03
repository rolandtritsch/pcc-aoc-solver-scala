"""One main writer, bounded merge batches, and recoverable publication receipts."""
from pathlib import Path

from common import Blocked, command, digest, finale, git, identity, named_lock, now, read_json, write_json
from publication import check_answer, check_full_suite, check_tests, lint_command
from repository import Repository, load_progress


def validate_candidate(repo, spec, state, main_tip):
    tip=git(repo.path,'rev-parse','FETCH_HEAD')
    git(repo.path,'merge-base','--is-ancestor',spec['baseCommit'],tip)
    # spec['baseCommit'] is the day's admission-time base, immutable forever --
    # a day that takes many retries across hours naturally sees main advance
    # far past it via OTHER days' own legitimate integrations (each of which
    # touches .aoc/progress.json). Diffing from that stale base would flag
    # that ambient drift as this branch's own "ownership tampering", even
    # though it never touched those files. The branch's own unique commits
    # start at its actual divergence point from current main, not admission
    # time -- merge-base(tip, main_tip) finds that correctly regardless of
    # how long ago baseCommit was set.
    trunk_point=git(repo.path,'merge-base',tip,main_tip)
    changed=git(repo.path,'diff','--name-only',trunk_point,tip).splitlines()
    if any(n.startswith('.aoc/') for n in changed):
        raise Blocked('Day branch modified ownership/progress')
    for part,result in state['parts'].items():
        if result.get('outcome')!='accepted' or not result.get('site'):
            raise Blocked('Day lacks accepted result')
        if finale(spec['year'],spec['day'],int(part)): continue
        receipt=result['receipt']
        if receipt.get('owner')!=repo.owner or any(receipt.get(k)!=spec[k] for k in ('year','day')) or receipt.get('part')!=int(part):
            raise Blocked('Candidate identity mismatch')
        if any(receipt.get(k)!='passed' for k in ('formatting','tests','runner')):
            raise Blocked('Candidate verification missing')
        git(repo.path,'merge-base','--is-ancestor',receipt['commit'],tip)
        for name,checksum in receipt['files'].items():
            # Read raw bytes: hashing text via git() would strip trailing newlines.
            import subprocess
            raw=subprocess.check_output(['git','show',receipt['commit']+':'+name],cwd=repo.path)
            if digest(raw)!=checksum: raise Blocked('Immutable receipt file hash differs')
    return tip


def integrate(api, root, owner, agent, account, ready):
    if not ready:return []
    root=Path(root)
    with named_lock(root/'coordination','integrator'):
        main=Repository.prepare(root,'integration-anchor-'+owner['generation'],owner)
        expected=git(main.path,'rev-parse','HEAD')
        tips=[]
        for control,spec,state in ready:
            git(main.path,'fetch','origin',spec['branch'])
            tip=validate_candidate(main,spec,state,expected)
            tips.append((control,spec,state,tip))
        # Recovery is keyed by the persisted journal, even when main advanced
        # after a successful push and the API projection was interrupted.
        for path in (root/'integrations').glob('*.json'):
            previous=read_json(path,{})
            if not previous.get('candidate') or not previous.get('mergedControls'):continue
            recovering=[t for t in tips if t[0] in previous['mergedControls']]
            if not recovering:continue
            try:git(main.path,'merge-base','--is-ancestor',previous['candidate'],'origin/main')
            except Blocked:continue
            return finish_batch(api,owner,agent,root,recovering,previous['candidate'],main.path)
        batch=digest({'main':expected,'tips':[t[3] for t in tips]})
        journal_path=root/'integrations'/(batch+'.json')
        journal=read_json(journal_path,{})
        if journal.get('candidate'):
            main.assert_owner()
            remote=git(main.path,'ls-remote','origin','refs/heads/main').split()[0]
            # Successful push with lost API projection must not merge twice.
            try: git(main.path,'merge-base','--is-ancestor',journal['candidate'],remote)
            except Blocked: pass
            else:return finish_batch(api,owner,agent,root,[t for t in tips if t[0] in journal.get('mergedControls',[])],journal['candidate'],main.path)
        # Never reset the anchor or reuse a dirty interrupted candidate.
        work=root/'integration-candidates'/batch
        if work.exists():
            raise Blocked('Interrupted integration candidate retained; reconcile its journal before retry')
        work.parent.mkdir(parents=True,exist_ok=True)
        command(root,['git','clone','--branch','main',main.origin,str(work)])
        repo=Repository(work,owner)
        git(work,'config','user.name','AoC Integrator')
        git(work,'config','user.email','aoc-solver@users.noreply.github.com')
        git(work,'config','credential.https://github.com.helper','!gh auth git-credential')
        if git(work,'rev-parse','HEAD')!=expected:
            raise Blocked('Main advanced while integration was prepared; retry with fresh base')
        journal={'schema':1,'batchId':batch,'expectedMain':expected,'branchTips':[t[3] for t in tips],'at':now(),'state':'preparing'}
        write_json(journal_path,journal)
        merged=[]
        progress=load_progress(repo,account)
        try:
            for control,spec,state,tip in tips:
                git(work,'fetch','origin',spec['branch'])
                try:git(work,'merge','--no-ff','--no-edit',tip)
                except Blocked:
                    try:
                        from runner_merge import resolve_registration_conflict
                        resolve_registration_conflict(work,spec['year'])
                    except Blocked:
                        git(work,'merge','--abort')
                        state['integrationError']='Merge conflict; branch preserved for repair'
                        api.put_document(control,'state',state)
                        continue
                project=work/str(spec['year'])
                lint,cleanup=lint_command(project)
                try:
                    output=command(project,['sbt','--server','--batch',lint+f"testOnly aoc{spec['year']}.day{spec['day']:02}.Day{spec['day']:02}Test; runMain aoc{spec['year']}.Main"])
                finally:cleanup()
                check_tests(output,spec['day'])
                for part,result in state['parts'].items():
                    if not finale(spec['year'],spec['day'],int(part)):
                        check_answer(output,spec['day'],int(part),result['receipt']['answer'])
                    progress['parts'][identity(spec['year'],spec['day'],int(part))]=result
                merged.append((control,spec,state,tip))
            if not merged:
                journal['state']='blocked';write_json(journal_path,journal)
                return []
            write_json(work/'.aoc/progress.json',progress)
            git(work,'add','--','.aoc/progress.json')
            git(work,'commit','-m','Record verified parallel AoC completion','-m','Co-Authored-By: Paperclip <noreply@paperclip.ing>')
            for year in sorted({s['year'] for _,s,_,_ in merged}):
                output=command(work/str(year),['sbt','--server','--batch','testOnly *'])
                check_full_suite(output,[spec['day'] for _,spec,_,_ in merged if spec['year']==year])
            repo.clean()
            repo.assert_owner()
            journal.update(candidate=git(work,'rev-parse','HEAD'),state='verified',mergedControls=[t[0] for t in merged])
            write_json(journal_path,journal)
            if git(work,'ls-remote','origin','refs/heads/main').split()[0]!=expected:
                raise Blocked('Main advanced before publication; retained verified candidate needs rebuild')
            git(work,'push','origin','HEAD:refs/heads/main')
            repo.parity()
            journal['state']='published';write_json(journal_path,journal)
            return finish_batch(api,owner,agent,root,merged,journal['candidate'],main.path)
        except Exception as error:
            journal.update(state='blocked',error=str(error))
            write_json(journal_path,journal)
            raise


def finish_batch(api,owner,agent,root,merged,commit,repo_path):
    from admission import Admission
    store=Admission(root/'coordination',owner)
    completed=[]
    for control,spec,state,tip in merged:
        state.update(phase='integrated',integrationCommit=commit)
        api.put_document(control,'state',state)
        api.put_document(control,'integration',{'commit':commit,'branchTip':tip,'remoteVerified':True})
        api.finish(control,agent,owner['company'])
        key=f"{spec['year']}/{spec['day']:02}"
        current=store.snapshot()[key]
        if current['phase']!='released':
            store.release(key,spec['attemptId'],{'commit':commit,'remoteVerified':True})
        # The caller only reaches here after confirming this branch's tip is
        # a verified ancestor of main (validate_candidate / the journal's own
        # merge-base check), so it is safe to delete. Best-effort: a branch
        # already gone (e.g. a resumed recovery path deleting it twice) must
        # not block releasing the day's slot or finishing its control.
        try:git(repo_path,'push','origin','--delete',spec['branch'])
        except Blocked:pass
        completed.append(control)
    return completed
