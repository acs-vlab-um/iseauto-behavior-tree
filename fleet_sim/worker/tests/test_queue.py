"""Queue semantics on the real database.

These tests must commit (a claim has to be visible to other connections), so they cannot run in a
rolled-back transaction. Each one uses its own campaign, deleted afterwards, and they are skipped
when other jobs are queued or running, because a claim takes the oldest job of *any* campaign.
"""
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")
if not os.environ.get("DATABASE_URL"):
    pytest.skip("DATABASE_URL not set", allow_module_level=True)

from iseauto_sim import store  # noqa: E402
from iseauto_sim.job import JobSpec  # noqa: E402


@pytest.fixture
def campaign():
    with store.connect() as conn:
        busy = conn.execute("SELECT count(*) FROM jobs WHERE status IN ('queued', 'running')").fetchone()[0]
    if busy:
        pytest.skip("queue not idle: other jobs are queued or running")
    cid = f"qtest-{uuid.uuid4().hex[:8]}"
    with store.connect() as conn:
        store.ensure_campaign(conn, cid)
    yield cid
    with store.connect() as conn:
        conn.execute("DELETE FROM campaigns WHERE id = %s", (cid,))


def _enqueue(cid, n, max_attempts=3):
    specs = [JobSpec(seed=i, campaign_id=cid).to_dict() for i in range(n)]
    with store.connect() as conn:
        assert store.enqueue(conn, specs, max_attempts=max_attempts) == n
    return specs


def _result(spec, outcome="success"):
    return {"job": spec, "outcome": outcome, "outcome_legacy": outcome, "final_flags": {}, "steps": 1,
            "sim_time_s": 0.1, "wall_time_s": 0.1, "route_completion": 0.0, "distance_m": 0.0,
            "ego_mass_kg": 1250.0, "max_speed_kmh": 0.0, "mean_speed_kmh": 0.0, "max_decel_mps2": 0.0,
            "min_dist_m": None, "traffic_vehicles": 0, "events": [], "telemetry": [], "worker": {},
            "error": "boom" if outcome == "error" else None}


def _status(job_id):
    with store.connect() as conn:
        return conn.execute("SELECT status, attempts, claimed_by FROM jobs WHERE id = %s", (job_id,)).fetchone()


def test_enqueue_is_idempotent(campaign):
    specs = _enqueue(campaign, 2)
    with store.connect() as conn:
        assert store.enqueue(conn, specs) == 0


def test_fifo_and_no_double_claim(campaign):
    specs = _enqueue(campaign, 3)
    a, b = store.connect(), store.connect()
    try:
        # a holds its claim open (uncommitted) while b claims: SKIP LOCKED must give b another job
        first = store.claim_job(a, "wa")
        second = store.claim_job(b, "wb")
        a.commit(), b.commit()
    finally:
        a.close(), b.close()
    assert first["job_id"] == specs[0]["job_id"]
    assert second["job_id"] == specs[1]["job_id"]
    assert _status(first["job_id"]) == ("running", 1, "wa")


def test_finish_success_and_empty_queue(campaign):
    (spec,) = _enqueue(campaign, 1)
    with store.connect() as conn:
        claimed = store.claim_job(conn, "w")
        store.finish_job(conn, "w", _result(claimed))
        assert store.claim_job(conn, "w") is None
    assert _status(spec["job_id"]) == ("done", 1, None)


def test_error_is_retried_then_failed(campaign):
    (spec,) = _enqueue(campaign, 1, max_attempts=2)
    with store.connect() as conn:
        for expected in ("queued", "failed"):
            claimed = store.claim_job(conn, "w")
            assert claimed["job_id"] == spec["job_id"]
            store.finish_job(conn, "w", _result(claimed, "error"))
            conn.commit()
            assert _status(spec["job_id"])[0] == expected
        assert conn.execute("SELECT count(*) FROM runs WHERE job_id = %s", (spec["job_id"],)).fetchone()[0] == 2


def test_expired_lease_is_requeued_and_late_worker_cannot_settle(campaign):
    (spec,) = _enqueue(campaign, 1)
    with store.connect() as conn:
        store.claim_job(conn, "dead", lease_s=0.001)
        conn.commit()
        conn.execute("SELECT pg_sleep(0.05)")
        assert store.requeue_expired(conn) == 1
        conn.commit()
        assert _status(spec["job_id"])[0] == "queued"
        store.claim_job(conn, "alive")
        conn.commit()
        store.finish_job(conn, "dead", _result(spec, "success"))  # late result: stored, status untouched
        conn.commit()
        assert _status(spec["job_id"]) == ("running", 2, "alive")


@pytest.fixture
def no_worker_limit():
    """Run with no active-worker limit and restore the previous one; skipped if workers are connected,
    since they would compete for the slots."""
    with store.connect() as conn:
        online = conn.execute("SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE %s",
                              (store.WORKER_APP_PREFIX + "%",)).fetchone()[0]
        if online:
            pytest.skip("workers connected: they would take the slots")
        previous = store.active_workers(conn)
        store.set_active_workers(conn, None)
    yield
    with store.connect() as conn:
        store.set_active_workers(conn, previous)


def _set_limit(n):
    with store.connect() as conn:
        store.set_active_workers(conn, n)


def test_active_worker_limit(no_worker_limit):
    from iseauto_sim.worker import Worker

    a, b = Worker(), Worker()
    b.worker_id += "-b"
    try:
        assert a._may_work(a._db()) and b._may_work(b._db())  # no limit: everybody works, no slot
        assert a.slot is None and b.slot is None

        _set_limit(1)
        assert a._may_work(a._db()) and a.slot == 0
        assert not b._may_work(b._db()) and b.slot is None  # slot 0 taken: b pauses

        _set_limit(0)
        assert not a._may_work(a._db()) and a.slot is None  # a gives its slot back between episodes

        _set_limit(1)
        assert b._may_work(b._db()) and b.slot == 0
        a._conn.close()
        b._conn.close()  # a closed session frees its slot
        assert a._may_work(a._db()) and a.slot == 0
    finally:
        for w in (a, b):
            if w._conn is not None:
                w._conn.close()
