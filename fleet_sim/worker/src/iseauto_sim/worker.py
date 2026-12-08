"""Queue worker: claim a job from PostgreSQL, simulate it, store the result, repeat.

    python -m iseauto_sim.worker                  # run until stopped (SIGTERM/SIGINT)
    python -m iseauto_sim.worker --idle-exit 30   # stop after 30 s with an empty queue

Any number of workers can run in parallel (``docker compose up --scale worker=N``):
the database hands every job to exactly one of them. On SIGTERM the current
episode is finished and stored before exiting, so scaling down loses no work.
The dashboard can also pause some of the running workers (active-worker limit, see
``store.active_workers``): a worker checks the limit between episodes.
"""
import argparse
import logging
import os
import signal
import socket
import sys
import time

import psycopg

from iseauto_sim import store
from iseauto_sim.job import JobSpec, JobValidationError

log = logging.getLogger("iseauto_sim.worker")


class Worker:
    def __init__(self, poll_s: float = 2.0, idle_exit_s: float = 0, max_jobs: int = 0, lease_s: float = 900):
        self.worker_id = f"{socket.gethostname()}-{os.getpid()}"
        self.poll_s, self.idle_exit_s, self.max_jobs, self.lease_s = poll_s, idle_exit_s, max_jobs, lease_s
        self.stopping = False
        self.done = 0
        self._conn = None
        self.slot: int | None = None  # active-worker slot held (see store.active_workers)
        self._paused = False

    def stop(self, *_):
        if not self.stopping:
            log.info("stop requested: finishing current episode")
        self.stopping = True

    def _db(self):
        if self._conn is None or self._conn.closed:
            self.slot = None  # advisory locks belong to the closed session
            self._conn = store.connect(application_name=store.WORKER_APP_PREFIX + self.worker_id)
        return self._conn

    def _may_work(self, conn) -> bool:
        """Hold an active-worker slot if a limit is set. Called between episodes only, so lowering
        the limit lets the current episode finish."""
        limit = store.active_workers(conn)
        if self.slot is not None and (limit is None or self.slot >= limit):
            store.release_slot(conn, self.slot)
            self.slot = None
        if limit is None or self.slot is not None:
            return True
        for i in range(limit):
            if store.try_slot(conn, i):
                self.slot = i
                return True
        return False

    def _with_db(self, fn):
        """Run ``fn(conn)`` in a transaction, reconnecting with backoff if the database is unreachable."""
        delay = 1.0
        while True:
            try:
                conn = self._db()
                out = fn(conn)
                conn.commit()
                return out
            except psycopg.OperationalError as e:
                log.warning("database unavailable (%s), retrying in %.0fs", e.__class__.__name__, delay)
                if self._conn is not None:
                    self._conn.close()
                self._conn = None
                time.sleep(delay)
                delay = min(delay * 2, 30)

    def run(self) -> int:
        from iseauto_sim.runner import EpisodeRunner  # imports MetaDrive

        runner = EpisodeRunner()
        idle_since = time.monotonic()
        log.info("worker %s started", self.worker_id)
        try:
            while not self.stopping and not (self.max_jobs and self.done >= self.max_jobs):
                may_work = self._with_db(self._may_work)
                if may_work == self._paused:  # state changed
                    self._paused = not may_work
                    if self._paused:
                        log.info("paused: active-worker limit reached")
                    else:
                        log.info("active (slot %s)", "none, no limit" if self.slot is None else self.slot)
                if self._paused:
                    time.sleep(self.poll_s)
                    continue
                raw = self._with_db(lambda c: store.claim_job(c, self.worker_id, self.lease_s))
                if raw is None:
                    if self.idle_exit_s and time.monotonic() - idle_since >= self.idle_exit_s:
                        log.info("queue empty for %.0fs, exiting", self.idle_exit_s)
                        break
                    time.sleep(self.poll_s)
                    continue

                try:
                    spec = JobSpec.from_dict(raw)
                except JobValidationError as e:  # should not happen: the orchestrator validates
                    log.error("invalid job %s: %s", raw.get("job_id"), e)
                    continue  # the lease will expire and the job will eventually be failed
                result = runner.run(spec).to_dict()
                self._with_db(lambda c: store.finish_job(c, self.worker_id, result))
                self.done += 1
                idle_since = time.monotonic()
                log.info("job %s seed=%s -> %s (%.1fs)", spec.job_id[:8], spec.seed,
                         result["outcome"], result["wall_time_s"])
        finally:
            runner.close()
            if self._conn is not None:
                self._conn.close()
        log.info("worker %s stopped after %d jobs", self.worker_id, self.done)
        return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="iseauto_sim.worker", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--poll", type=float, default=2.0, help="seconds between polls of an empty queue")
    p.add_argument("--idle-exit", type=float, default=0, help="exit after this many idle seconds (0 = never)")
    p.add_argument("--max-jobs", type=int, default=0, help="exit after this many jobs (0 = no limit)")
    p.add_argument("--lease", type=float, default=900, help="seconds a claimed job stays reserved")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)

    w = Worker(a.poll, a.idle_exit, a.max_jobs, a.lease)
    signal.signal(signal.SIGTERM, w.stop)
    signal.signal(signal.SIGINT, w.stop)
    return w.run()


if __name__ == "__main__":
    sys.exit(main())
