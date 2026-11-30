"""An assigned Paperclip workspace and branch; never a silent clone fallback."""
import os
from pathlib import Path

from common import Blocked, git
from repository import Repository, ORIGIN, check_whitespace


class NativeRepository(Repository):
    def __init__(self, path, owner, branch, expected=None, fence_check=lambda: None):
        super().__init__(path, owner)
        self.branch, self.expected, self.fence_check = branch, expected, fence_check

    @classmethod
    def resolve(cls, api, row, owner, spec, fence_check=lambda: None):
        binding = row.get('executionWorkspaceId')
        if not binding:
            raise Blocked('Assigned stage lacks Paperclip workspace binding')
        workspace = api.request('GET', '/execution-workspaces/' + binding)
        remote = os.environ.get('PAPERCLIP_WORKSPACE_CWD')
        actual = Path(git(Path.cwd(), 'rev-parse', '--show-toplevel')).resolve()
        if not remote or actual != Path(remote).resolve():
            raise Blocked('Adapter remote workspace mapping does not match process cwd')
        if workspace.get('branchName') not in (None, spec['branch']):
            raise Blocked('Controller workspace branch differs from assignment')
        repo = cls(remote, owner, spec['branch'], spec.get('inputCommit'), fence_check)
        if git(repo.path, 'remote', 'get-url', 'origin') != ORIGIN:
            raise Blocked('Unexpected native workspace origin')
        if git(repo.path, 'branch', '--show-current') != repo.branch:
            raise Blocked('Native workspace is on another branch')
        git(repo.path, 'config', 'user.name', 'AoC Solver')
        git(repo.path, 'config', 'user.email', 'aoc-solver@users.noreply.github.com')
        git(repo.path, 'config', 'credential.https://github.com.helper', '!gh auth git-credential')
        head = git(repo.path, 'rev-parse', 'HEAD')
        from publication import allowed_files
        allowed = allowed_files(spec['year'], spec['day'], spec['part'])
        data = {f"{spec['year']}/problems/Day{spec['day']:02}Problem.txt",
                f"{spec['year']}/src/main/resources/inputs/Day{spec['day']:02}.txt"}
        def permitted(name):
            return name in (data if spec['stage'] == 'gather' else allowed) if spec['stage'] != 'submit' else False
        if repo.expected and head != repo.expected:
            git(repo.path, 'merge-base', '--is-ancestor', repo.expected, head)
            changed = git(repo.path, 'diff', '--name-only', repo.expected, head).splitlines()
            if not changed or not all(permitted(name) for name in changed):
                raise Blocked('Predecessor output missing or foreign committed work preserved')
        git(repo.path, 'merge-base', '--is-ancestor', spec['baseCommit'], head)
        dirty = git(repo.path, 'status', '--porcelain', '-uall')
        if dirty and not all(permitted(line[3:]) for line in dirty.splitlines()):
            raise Blocked('Unexpected interrupted workspace preserved')
        repo.allowed = permitted
        repo.assert_owner()
        fence_check()
        if not git(repo.path, 'ls-remote', 'origin', 'refs/heads/' + repo.branch):
            # A fresh/reset workspace may start directly at submission from
            # an already-published predecessor. Publish that assigned ref,
            # never main, before parity-bound verification consumes it.
            if dirty or (repo.expected and head != repo.expected):
                raise Blocked('New branch must start at its exact clean predecessor')
            git(repo.path, 'push', 'origin', 'HEAD:refs/heads/' + repo.branch)
            repo.parity()
        return repo

    def sync(self, allowed_dirty=None):
        self.clean()
        self.assert_owner()
        self.parity()
        return git(self.path, 'rev-parse', 'HEAD')

    def parity(self):
        head = git(self.path, 'rev-parse', 'HEAD')
        rows = git(self.path, 'ls-remote', 'origin', 'refs/heads/' + self.branch)
        if not rows or rows.split()[0] != head:
            raise Blocked('Native branch tip differs from live remote')
        return head

    def commit(self, files, message, force=False):
        self.assert_owner()
        self.fence_check()
        dirty = {line[3:] for line in git(self.path, 'status', '--porcelain', '-uall').splitlines()}
        if (not dirty <= set(files) or any(name.startswith('.aoc/') for name in files)
                or not all(self.allowed(name) for name in files)):
            raise Blocked('Day branch cannot publish unrelated files or progress')
        for name in files:
            path = self.path / name
            if path.is_symlink() or not path.resolve().is_relative_to(self.path.resolve()):
                raise Blocked('Publication path escapes native workspace')
        git(self.path, 'add', *(['--force'] if force else []), '--', *files)
        if git(self.path, 'diff', '--cached', '--name-only'):
            check_whitespace(self.path)
            git(self.path, 'commit', '-m', message, '-m',
                'Co-Authored-By: Paperclip <noreply@paperclip.ing>')
        self.assert_owner()
        self.fence_check()
        git(self.path, 'push', 'origin', 'HEAD:refs/heads/' + self.branch)
        self.clean()
        return self.parity()

    def validate_receipt(self, receipt):
        if (receipt.get('schema') != 1 or receipt.get('owner') != self.owner
                or not receipt.get('files') or receipt['files'] != self.hashes(receipt['year'], receipt['day'])
                or any(receipt.get(k) != 'passed' for k in ('formatting', 'tests', 'runner'))):
            raise Blocked('Native candidate receipt does not match current files/owner/checks')
        git(self.path, 'merge-base', '--is-ancestor', receipt['commit'], 'HEAD')
