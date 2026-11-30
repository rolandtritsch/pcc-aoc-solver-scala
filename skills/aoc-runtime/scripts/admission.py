"""Durable, bounded day reservations and fenced short transactions on shared EFS."""
from contextlib import contextmanager
import fcntl
from pathlib import Path
import time
import uuid

from common import Blocked, read_json, write_json


class Admission:
    def __init__(self, root, owner, cap=3, clock=time.time):
        self.root, self.owner, self.cap, self.clock = Path(root), owner, cap, clock
        if type(cap) is not int or cap < 1:
            raise Blocked("Positive day capacity required")
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "admission.json"

    @contextmanager
    def transaction(self):
        # Never replace/unlink this inode. State replacement is a separate file.
        with open(self.root / "admission.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            state = read_json(self.path, {"schema": 1, "days": {}})
            if state.get("schema") != 1 or not isinstance(state.get("days"), dict):
                raise Blocked("Invalid admission registry; preserve and reconcile")
            yield state
            write_json(self.path, state)

    def snapshot(self):
        with self.transaction() as state:
            return state["days"].copy()

    def reserve(self, key, base, branch, environments=()):
        with self.transaction() as state:
            rows = state["days"]
            existing = rows.get(key)
            if existing and existing["phase"] != "released":
                if existing["owner"] != self.owner:
                    raise Blocked("Day reserved by another generation")
                return existing.copy()
            occupied = sum(r["phase"] != "released" for r in rows.values())
            if occupied >= self.cap:
                raise Blocked("All day slots occupied")
            used = {r.get('environmentId') for r in rows.values() if r['phase'] != 'released'}
            available = [env for env in environments if env not in used]
            if environments and not available:
                raise Blocked('No unoccupied runtime environment')
            row = {"environmentId": available[0] if available else None,
                   "owner": self.owner, "attemptId": str(uuid.uuid4()),
                   "fenceToken": (existing or {}).get("fenceToken", 0) + 1,
                   "holderRunId": None, "expiresAt": 0, "phase": "reserved",
                   "baseCommit": base, "branch": branch, "controlId": None}
            rows[key] = row
            return row.copy()

    def bind_control(self, key, attempt, control):
        with self.transaction() as state:
            row = self._row(state, key, attempt)
            if row["controlId"] not in (None, control):
                raise Blocked("Reservation already bound to another control")
            row["controlId"] = control

    def _row(self, state, key, attempt):
        row = state["days"].get(key)
        if not row or row["owner"] != self.owner or row["attemptId"] != attempt or row["phase"] == "released":
            raise Blocked("Stale reservation")
        return row

    def claim(self, key, attempt, run, ttl=180):
        with self.transaction() as state:
            row = self._row(state, key, attempt)
            if row["holderRunId"] not in (None, run):
                # Even expiry does not prove a remote process stopped.
                raise Blocked("Previous holder requires verified stop reconciliation")
            if row["holderRunId"] is None:
                row["fenceToken"] += 1
            elif row["expiresAt"] <= self.clock():
                raise Blocked("Expired holder cannot reclaim itself")
            row.update(holderRunId=run, expiresAt=self.clock() + ttl, phase="running")
            return row["fenceToken"]

    def _check(self, state, key, attempt, run, fence):
        row = self._row(state, key, attempt)
        if row["holderRunId"] != run or row["fenceToken"] != fence or row["expiresAt"] <= self.clock():
            raise Blocked("Expired or superseded execution holder")
        return row

    def renew(self, key, attempt, run, fence, ttl=180):
        with self.transaction() as state:
            self._check(state, key, attempt, run, fence)["expiresAt"] = self.clock() + ttl

    @contextmanager
    def effect(self, key, attempt, run, fence):
        # Protected short effects only. A long build must renew outside this lock.
        with self.transaction() as state:
            self._check(state, key, attempt, run, fence)
            yield

    def handoff(self, key, attempt, run, fence, phase="queued"):
        with self.transaction() as state:
            row = self._check(state, key, attempt, run, fence)
            row.update(holderRunId=None, expiresAt=0, phase=phase)

    def stopped(self, key, attempt, run, evidence):
        if not evidence or evidence.get("runId") != run or not evidence.get("remoteStopped"):
            raise Blocked("Exact remote stop evidence required")
        with self.transaction() as state:
            row = self._row(state, key, attempt)
            if row["holderRunId"] != run:
                raise Blocked("Stop evidence belongs to another holder")
            row.update(holderRunId=None, expiresAt=0, fenceToken=row["fenceToken"] + 1,
                       phase="repair", stopEvidence=evidence)

    def release(self, key, attempt, integration):
        with self.transaction() as state:
            row = self._row(state, key, attempt)
            if row["holderRunId"] is not None or not integration.get("remoteVerified"):
                raise Blocked("Release requires stopped holders and verified main publication")
            row.update(phase="released", integration=integration,
                       fenceToken=row["fenceToken"] + 1)
