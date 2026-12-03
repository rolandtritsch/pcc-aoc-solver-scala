"""Keep a fenced day holder alive while an independent model/build executes."""
import os
import signal
import threading

from admission import Admission
from common import Blocked, cleanup_run_sbt, cleanup_stale_sbt


class Holder:
    def __init__(self, root, owner, spec, run):
        self.store = Admission(root, owner)
        self.key = f"{spec['year']}/{spec['day']:02}"
        self.attempt, self.run = spec['attemptId'], run
        self.stop = threading.Event()
        self.failed = None

    def __enter__(self):
        self.fence = self.store.claim(self.key, self.attempt, self.run)
        # Admission just granted exclusive ownership of this environment --
        # any OTHER run's sbt JVM still alive here is an orphan left behind
        # by a prior run that was killed abruptly (e.g. an OpenCode crash)
        # before it could clean up after itself. Kill it before it can
        # corrupt this run's build.
        cleanup_stale_sbt(self.run)
        self.thread = threading.Thread(target=self._renew, daemon=True)
        self.thread.start()
        return self

    def _renew(self):
        while not self.stop.wait(30):
            try:
                self.store.renew(self.key, self.attempt, self.run, self.fence)
            except Exception as error:
                self.failed = error
                # The model's process-group handler forwards this signal.
                os.kill(os.getpid(), signal.SIGTERM)
                return

    def check(self):
        if self.failed:
            raise Blocked('Day holder renewal failed')
        with self.store.effect(self.key, self.attempt, self.run, self.fence):
            pass

    def __exit__(self, kind, value, trace):
        cleanup_run_sbt(self.run, os.environ.get("SBT_GLOBAL_SERVER_DIR"))
        self.stop.set()
        self.thread.join(timeout=5)
        if not self.failed:
            self.store.handoff(self.key, self.attempt, self.run, self.fence,
                               phase='queued' if kind is None else 'repair')
