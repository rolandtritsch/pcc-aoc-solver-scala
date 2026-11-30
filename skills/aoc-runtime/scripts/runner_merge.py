"""Merge only independent day registrations in the conventional Main runner."""
import re

from common import Blocked, git


START = re.compile(r'^      input([0-9]{2}) <- ', re.M)


def split_runner(text):
    matches=list(START.finditer(text))
    footer=text.find('    yield ()\n',matches[-1].start() if matches else 0)
    if not matches or footer<0:
        raise Blocked('Runner structure is not recognized; preserve conflict')
    blocks={}
    for i,match in enumerate(matches):
        key=match[1]
        if key in blocks:raise Blocked('Duplicate runner registration')
        end=matches[i+1].start() if i+1<len(matches) else footer
        blocks[key]=text[match.start():end]
    return text[:matches[0].start()],blocks,text[footer:]


def merge_runner_text(base,ours,theirs):
    b,o,t=map(split_runner,(base,ours,theirs))
    if b[0]!=o[0] or b[0]!=t[0] or b[2]!=o[2] or b[2]!=t[2]:
        raise Blocked('Runner header/footer changed; explicit repair required')
    merged={}
    for key in sorted(set(b[1])|set(o[1])|set(t[1])):
        before,left,right=b[1].get(key),o[1].get(key),t[1].get(key)
        if left==right:value=left
        elif left==before:value=right
        elif right==before:value=left
        else:raise Blocked('Both branches changed the same day runner')
        if value is not None:merged[key]=value
    return b[0]+''.join(merged.values())+b[2]


def resolve_registration_conflict(path,year):
    name=f'{year}/src/main/scala/aoc{year}/Main.scala'
    conflicts=git(path,'diff','--name-only','--diff-filter=U').splitlines()
    if conflicts!=[name]:
        raise Blocked('Conflict includes solution/shared files; explicit repair required')
    versions=[git(path,'show',f':{stage}:{name}')+'\n' for stage in (1,2,3)]
    result=merge_runner_text(*versions)
    (path/name).write_text(result)
    git(path,'add','--',name)
    git(path,'commit','--no-edit')
