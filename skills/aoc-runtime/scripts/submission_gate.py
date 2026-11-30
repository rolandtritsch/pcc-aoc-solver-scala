"""One account-wide POST journal and cooldown across runs and generations."""
import fcntl
import time
from pathlib import Path

from common import Blocked, digest, read_json, write_json


class SubmissionGate:
    def __init__(self, root, account, spec, check, clock=time.time, sleep=time.sleep):
        self.root = Path(root) / account
        self.root.mkdir(parents=True, exist_ok=True)
        self.spec, self.check, self.clock, self.sleep = spec, check, clock, sleep
        self.path = self.root / 'journal.json'
        self.key = f"{spec['year']}/{spec['day']:02}/{spec['part']}"

    def __enter__(self):
        self.handle = open(self.root / 'submission.lock', 'a')
        fcntl.flock(self.handle, fcntl.LOCK_EX)
        self.state = read_json(self.path, {'schema': 1, 'nextAllowedAt': 0, 'parts': {}})
        if self.state.get('schema') != 1 or not isinstance(self.state.get('parts'), dict):
            self.handle.close()
            raise Blocked('Corrupt account submission journal')
        return self

    def before_post(self, receipt):
        if self.spec.get('mode') == 'compare_only':
            raise Blocked('Compare-only work cannot POST')
        self.check()
        prior = self.state['parts'].get(self.key, {})
        if prior.get('outcome') in ('intent', 'uncertain'):
            raise Blocked('Unresolved account submission intent; site reconciliation required')
        if prior.get('outcome') == 'accepted':
            raise Blocked('Part already accepted in account journal; reconcile without POST')
        answer_hash = digest((receipt or {}).get('answer', 'finale'))
        if answer_hash in prior.get('rejectedAnswerHashes', []):
            raise Blocked('Previously rejected answer cannot be reposted')
        delay = self.state['nextAllowedAt'] - self.clock()
        if delay > 0:
            self.sleep(delay)
        self.check()
        self.candidate = {'commit': (receipt or {}).get('commit'), 'answerHash': answer_hash,
                          'generation': self.spec['generation'], 'attemptId': self.spec['attemptId']}

    def record(self, value):
        previous = self.state['parts'].get(self.key, {})
        row = {**previous, **getattr(self, 'candidate', {}), **value}
        if value.get('outcome') == 'rate_limited':
            self.state['nextAllowedAt'] = max(self.state['nextAllowedAt'],
                self.clock() + max(1, value.get('delay') or 60))
        if value.get('outcome') == 'rejected' and row.get('answerHash'):
            row['rejectedAnswerHashes'] = sorted(set(previous.get('rejectedAnswerHashes', []) + [row['answerHash']]))
        self.state['parts'][self.key] = row
        write_json(self.path, self.state)

    def __exit__(self, kind, value, trace):
        self.handle.close()
