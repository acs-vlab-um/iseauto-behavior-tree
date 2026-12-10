"""PostgreSQL integration tests. Need $DATABASE_URL (docker compose sets it for the worker).

Every test runs in a transaction that is rolled back, so the database is left untouched.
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
def conn():
    c = store.connect()
    try:
        yield c
    finally:
        c.rollback()
        c.close()


def _result(outcome="collision", campaign="test-campaign", **job):
    spec = JobSpec(seed=job.pop("seed", 3), campaign_id=campaign, **job).to_dict()
    return {
        "job": spec, "outcome": outcome, "outcome_legacy": outcome,
        "final_flags": {"crash_vehicle": outcome == "collision"},
        "steps": 120, "sim_time_s": 12.0, "wall_time_s": 1.5, "route_completion": 0.4,
        "distance_m": 80.0, "ego_mass_kg": 1250.0, "max_speed_kmh": 30.0, "mean_speed_kmh": 20.0,
        "max_decel_mps2": 6.5, "min_dist_m": 0.0 if outcome == "collision" else 5.0, "traffic_vehicles": 7,
        "events": [{"step": 120, "t": 12.0, "kind": "crash_vehicle", "x": 1.0, "y": 2.0, "speed_kmh": 25.0}]
        if outcome == "collision" else [],
        "telemetry": [{"step": s, "t": s / 10, "x": s, "y": 0.0, "heading": 0.0, "speed_kmh": 20.0,
                       "steering": 0.0, "throttle_brake": 0.5, "min_dist_m": None if s == 5 else 9.0}
                      for s in range(5, 121, 5)],
        "worker": {"host": "test", "worker_version": "0", "metadrive_version": "0"},
        "error": "Traceback ..." if outcome == "error" else None,
    }


def test_insert_result_writes_all_tables(conn):
    r = _result()
    run_id = store.insert_result(conn, r)
    job = conn.execute("SELECT status, seed, policy_seed, map FROM jobs WHERE id = %s",
                       (r["job"]["job_id"],)).fetchone()
    assert job == ("done", 3, 3, "4")
    assert conn.execute("SELECT count(*) FROM telemetry WHERE run_id = %s", (run_id,)).fetchone()[0] == 24
    assert conn.execute("SELECT kind FROM events WHERE run_id = %s", (run_id,)).fetchall() == [("crash_vehicle",)]
    assert conn.execute("SELECT name FROM campaigns WHERE id = 'test-campaign'").fetchone() == ("test-campaign",)


def test_error_result_marks_job_failed(conn):
    r = _result(outcome="error")
    store.insert_result(conn, r)
    status = conn.execute("SELECT status FROM jobs WHERE id = %s", (r["job"]["job_id"],)).fetchone()[0]
    assert status == "failed"


def test_retry_keeps_latest_run_in_view(conn):
    r = _result(outcome="error")
    store.insert_result(conn, r)
    retry = dict(_result(outcome="success"), job=r["job"])
    store.insert_result(conn, retry)
    rows = conn.execute("SELECT outcome FROM v_results WHERE job_id = %s", (r["job"]["job_id"],)).fetchall()
    assert rows == [("success",)]


def test_campaign_summary_rates(conn):
    campaign = f"c-{uuid.uuid4().hex[:8]}"
    for i, outcome in enumerate(["success", "success", "collision", "out_of_road", "error"]):
        store.insert_result(conn, _result(outcome=outcome, campaign=campaign, seed=i))
    row = conn.execute(
        """SELECT episodes, errors, success_rate, collision_rate, out_of_road_rate, timeout_rate
           FROM v_campaign_summary WHERE campaign_id = %s""", (campaign,)).fetchone()
    assert row[:2] == (4, 1)
    assert [float(x) for x in row[2:]] == [50.0, 25.0, 25.0, 0.0]
    extra = conn.execute("SELECT shuttle_episodes, all_arrived_rate FROM v_campaign_summary WHERE campaign_id = %s",
                         (campaign,)).fetchone()
    assert extra == (4, None)  # single-shuttle campaign: one outcome per episode, no "all arrived"


def test_campaign_summary_counts_every_shuttle(conn):
    """A fleet episode adds one outcome per shuttle, not only shuttle 0's."""
    campaign = f"c-{uuid.uuid4().hex[:8]}"
    for seed, outcomes in enumerate([("collision", "success", "success"), ("success", "success", "success")]):
        r = _result(outcome=outcomes[0], campaign=campaign, seed=seed, num_shuttles=3)
        r["shuttles"] = [
            {"shuttle": i, "outcome": o, "outcome_legacy": o, "final_flags": {}, "steps": 100,
             "route_completion": 1.0, "distance_m": 70.0, "max_speed_kmh": 30.0, "mean_speed_kmh": 20.0,
             "crash_with": "traffic" if o == "collision" else None}
            for i, o in enumerate(outcomes)]
        store.insert_result(conn, r)
    row = conn.execute(
        """SELECT episodes, shuttle_episodes, success_rate, collision_rate, all_arrived_rate
           FROM v_campaign_summary WHERE campaign_id = %s""", (campaign,)).fetchone()
    assert row[:2] == (2, 6)
    assert [float(x) for x in row[2:]] == [83.3, 16.7, 50.0]


def test_upsert_job_is_idempotent(conn):
    spec = JobSpec(seed=1, campaign_id="test-campaign").to_dict()
    store.upsert_job(conn, spec)
    store.upsert_job(conn, spec)
    assert conn.execute("SELECT count(*) FROM jobs WHERE id = %s", (spec["job_id"],)).fetchone()[0] == 1


def test_real_episode_roundtrip(conn):
    pytest.importorskip("metadrive")
    from iseauto_sim.runner import EpisodeRunner

    runner = EpisodeRunner()
    try:
        result = runner.run(JobSpec(seed=2, horizon=60, campaign_id="test-campaign"))
    finally:
        runner.close()
    run_id = store.insert_result(conn, result.to_dict())
    steps, n_tel = conn.execute(
        "SELECT r.steps, (SELECT count(*) FROM telemetry t WHERE t.run_id = r.id) FROM runs r WHERE r.id = %s",
        (run_id,)).fetchone()
    assert steps == result.steps and n_tel == len(result.telemetry)


def test_loader_rejects_missing_fields_and_fills_them(tmp_path):
    import json

    from iseauto_sim import load

    campaign = f"load-{uuid.uuid4().hex[:8]}"
    row = _result(campaign=None)
    del row["job"]["profile"]
    path = tmp_path / "old.jsonl"
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")

    assert load.main([str(path), "--campaign", campaign]) == 1
    assert load.main([str(path), "--campaign", campaign, "--fill", "profile=strict"]) == 0
    with store.connect() as c:
        try:
            assert c.execute("SELECT profile FROM jobs WHERE campaign_id = %s", (campaign,)).fetchall() == [("strict",)]
        finally:
            c.execute("DELETE FROM campaigns WHERE id = %s", (campaign,))
            c.commit()


def test_multi_shuttle_result_writes_shuttle_runs(conn):
    r = _result(num_shuttles=2)
    r["shuttles"] = [
        {"shuttle": i, "outcome": o, "outcome_legacy": o, "final_flags": {"crash_vehicle": o == "collision"},
         "steps": 100 + i, "route_completion": 0.5, "distance_m": 70.0, "max_speed_kmh": 30.0,
         "mean_speed_kmh": 20.0, "crash_with": w}
        for i, (o, w) in enumerate([("collision", "shuttle"), ("success", None)])]
    run_id = store.insert_result(conn, r)
    assert conn.execute("SELECT num_shuttles FROM jobs WHERE id = %s", (r["job"]["job_id"],)).fetchone() == (2,)
    rows = conn.execute("SELECT shuttle, outcome, crash_with FROM v_shuttle_results WHERE run_id = %s "
                        "ORDER BY shuttle", (run_id,)).fetchall()
    assert rows == [(0, "collision", "shuttle"), (1, "success", None)]


def test_series_of_every_shuttle(conn):
    r = _result(num_shuttles=2)
    r["telemetry"] += [dict(p, shuttle=1, y=3.0) for p in r["telemetry"]]
    r["events"] += [dict(r["events"][0], shuttle=1)]  # same step and kind, other shuttle
    run_id = store.insert_result(conn, r)
    assert conn.execute("SELECT shuttle, count(*) FROM telemetry WHERE run_id = %s GROUP BY 1 ORDER BY 1",
                        (run_id,)).fetchall() == [(0, 24), (1, 24)]
    assert conn.execute("SELECT shuttle FROM events WHERE run_id = %s ORDER BY 1", (run_id,)).fetchall() == [(0,), (1,)]


def test_single_shuttle_job_has_no_num_shuttles(conn):
    r = _result()
    run_id = store.insert_result(conn, r)
    assert conn.execute("SELECT num_shuttles FROM v_results WHERE run_id = %s", (run_id,)).fetchone() == (None,)
    assert conn.execute("SELECT count(*) FROM shuttle_runs WHERE run_id = %s", (run_id,)).fetchone()[0] == 0
