"""Scratch native workspace transport proof; never touches AoC or repository main."""
import os
from pathlib import Path
from common import Blocked, git


def probe(api, task, row, owner, request):
    binding = row.get('executionWorkspaceId')
    if not binding:
        raise Blocked('Native workspace probe has no execution-workspace binding')
    workspace = api.request('GET', '/execution-workspaces/' + binding)
    path = Path.cwd().resolve()
    branch = git(path, 'branch', '--show-current')
    if branch != request['branch']:
        raise Blocked('Probe branch differs from assignment')
    before = git(path, 'rev-parse', 'HEAD')
    if request.get('expectedCommit') and before != request['expectedCommit']:
        raise Blocked('Previous stage output did not reach remote workspace')
    marker = path / '.aoc-workspace-probe'
    expected = request.get('previousMarker')
    if expected is not None and (not marker.exists() or marker.read_text() != expected):
        raise Blocked('Previous stage marker missing or changed')
    git(path, 'config', 'user.name', 'AoC Transport Qualification')
    git(path, 'config', 'user.email', 'aoc-solver@users.noreply.github.com')
    marker.write_text(request['marker'])
    git(path, 'add', '--', marker.name)
    git(path, 'commit', '-m', 'Qualify scratch workspace handoff')
    after = git(path, 'rev-parse', 'HEAD')
    result = {'schema': 'aoc-workspace-proof-v1', 'workspaceId': binding,
              'controllerCwd': workspace.get('cwd'), 'remoteCwd': str(path),
              'adapterCwd': os.environ.get('PAPERCLIP_WORKSPACE_CWD'),
              'origin': git(path, 'remote', 'get-url', 'origin'),
              'taskId': os.environ.get('AOC_TASK_ID'), 'runId': os.environ['PAPERCLIP_RUN_ID'],
              'branch': branch, 'inputCommit': before, 'outputCommit': after,
              'marker': request['marker']}
    api.put_document(task, 'qualification', result)
    api.finish(task, os.environ['PAPERCLIP_AGENT_ID'], owner['company'])
    return result
