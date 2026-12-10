"""API tests against the real PostgreSQL of docker compose. Test campaigns are deleted afterwards."""
import os
import uuid

import pytest

if not os.environ.get("DATABASE_URL"):
    pytest.skip("DATABASE_URL not set", allow_module_level=True)

from fastapi.testclient import TestClient  # noqa: E402

from iseauto_sim import store  # noqa: E402
from orchestrator.api import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def campaign_id():
    cid = f"apitest-{uuid.uuid4().hex[:8]}"
    yield cid
    with store.connect() as conn:
        conn.execute("DELETE FROM campaigns WHERE id = %s", (cid,))


GRID = {"type": "grid", "seeds": {"start": 0, "count": 3}, "params": {"traffic_density": [0.1, 0.2]}}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_create_and_inspect_campaign(client, campaign_id):
    r = client.post("/campaigns", json={"id": campaign_id, "name": "API test", "generator": GRID})
    assert r.status_code == 201, r.text
    assert r.json() == {"id": campaign_id, "jobs": 6}

    c = client.get(f"/campaigns/{campaign_id}").json()
    assert c["jobs"]["queued"] == 6 and c["total"] == 6 and c["progress_pct"] == 0.0
    assert c["generator"] == GRID and c["summary"] is None
    assert any(x["id"] == campaign_id for x in client.get("/campaigns").json())


def test_duplicate_id_conflicts(client, campaign_id):
    body = {"id": campaign_id, "name": "dup", "generator": GRID}
    assert client.post("/campaigns", json=body).status_code == 201
    assert client.post("/campaigns", json=body).status_code == 409


@pytest.mark.parametrize("gen", [{"type": "grid", "params": {"traffic_density": [5]}}, {"type": "?"}])
def test_invalid_generator_creates_nothing(client, campaign_id, gen):
    r = client.post("/campaigns", json={"id": campaign_id, "name": "bad", "generator": gen})
    assert r.status_code == 422
    assert client.get(f"/campaigns/{campaign_id}").status_code == 404


def test_cancel_and_retry(client, campaign_id):
    client.post("/campaigns", json={"id": campaign_id, "name": "c", "generator": GRID})
    with store.connect() as conn:  # simulate one failed job
        conn.execute("UPDATE jobs SET status = 'failed', attempts = 3 WHERE id = "
                     "(SELECT id FROM jobs WHERE campaign_id = %s LIMIT 1)", (campaign_id,))
    assert client.post(f"/campaigns/{campaign_id}/cancel").json() == {"cancelled": 5}
    assert client.post(f"/campaigns/{campaign_id}/retry-failed").json() == {"requeued": 1}
    jobs = client.get(f"/campaigns/{campaign_id}").json()["jobs"]
    assert jobs["queued"] == 1 and jobs["cancelled"] == 5


def _store_one_run(campaign_id):
    """Finish one job of the campaign with a fake result (other campaigns may be queued: take ours directly)."""
    with store.connect() as conn:
        spec = conn.execute("SELECT spec FROM jobs WHERE campaign_id = %s ORDER BY seq LIMIT 1",
                            (campaign_id,)).fetchone()[0]
        conn.execute("UPDATE jobs SET status = 'running', claimed_by = 'w', attempts = 1, started_at = now() "
                     "WHERE id = %s", (spec["job_id"],))
        return store.finish_job(conn, "w", {
            "job": spec, "outcome": "success", "outcome_legacy": "success", "final_flags": {}, "steps": 10,
            "sim_time_s": 1.0, "wall_time_s": 0.5, "route_completion": 1.0, "distance_m": 10.0,
            "ego_mass_kg": 1250.0, "max_speed_kmh": 20.0, "mean_speed_kmh": 10.0, "max_decel_mps2": 1.0,
            "min_dist_m": None, "traffic_vehicles": 0,
            "events": [{"step": 5, "t": 0.5, "kind": "crash_vehicle", "x": 1.0, "y": 0.0, "speed_kmh": 10.0}],
            "telemetry": [{"step": s, "t": s / 10, "x": float(s), "y": 0.0, "heading": 0.0, "speed_kmh": 10.0,
                           "steering": 0.0, "throttle_brake": 0.1, "min_dist_m": None} for s in (5, 10)],
            "worker": {}})


def test_results_and_summary(client, campaign_id):
    client.post("/campaigns", json={"id": campaign_id, "name": "r", "generator": GRID})
    _store_one_run(campaign_id)
    c = client.get(f"/campaigns/{campaign_id}").json()
    assert c["jobs"]["done"] == 1 and c["summary"]["success_rate"] == 100.0
    assert c["episodes_per_min"] > 0
    rows = client.get(f"/campaigns/{campaign_id}/results").json()
    assert len(rows) == 1 and rows[0]["outcome"] == "success"
    assert client.get(f"/campaigns/{campaign_id}/results", params={"outcome": "collision"}).json() == []


def test_unknown_campaign_404(client):
    assert client.get("/campaigns/does-not-exist").status_code == 404


def test_preview_counts_without_queueing(client):
    before = client.get("/queue").json()["queued"]
    r = client.post("/campaigns/preview", json=GRID)
    assert r.status_code == 200 and r.json()["jobs"] == 6 and len(r.json()["sample"]) == 3
    assert "job_id" not in r.json()["sample"][0]
    assert client.get("/queue").json()["queued"] == before
    assert client.post("/campaigns/preview", json={"type": "?"}).status_code == 422


def test_recent_and_run_detail(client, campaign_id):
    client.post("/campaigns", json={"id": campaign_id, "name": "d", "generator": GRID})
    run_id = _store_one_run(campaign_id)
    recent = client.get(f"/campaigns/{campaign_id}/recent").json()
    assert [r["run_id"] for r in recent] == [run_id] and recent[0]["outcome"] == "success"
    assert recent[0]["shuttle_outcomes"] == []  # single-shuttle episode
    run = client.get(f"/runs/{run_id}").json()
    assert run["campaign_id"] == campaign_id and [p["step"] for p in run["telemetry"]] == [5, 10]
    assert run["events"][0]["kind"] == "crash_vehicle" and run["shuttles"] == []
    assert {p["shuttle"] for p in run["telemetry"]} == {0} and run["events"][0]["shuttle"] == 0
    assert run["fleet_layout"] == "convoy"
    assert client.get("/runs/999999999").status_code == 404
    assert next(c for c in client.get("/campaigns").json() if c["id"] == campaign_id)["success_rate"] == 100.0


def test_throughput_has_one_row_per_minute(client):
    rows = client.get("/throughput", params={"minutes": 7}).json()
    assert len(rows) == 7 and all(r["episodes"] >= 0 for r in rows)


def test_worker_pool_limit(client):
    previous = client.get("/workers/pool").json()["limit"]
    try:
        assert client.put("/workers/pool", json={"active": 2}).json()["limit"] == 2
        assert client.get("/workers/pool").json()["limit"] == 2
        assert client.put("/workers/pool", json={"active": None}).json()["limit"] is None
        assert client.put("/workers/pool", json={"active": -1}).status_code == 422
    finally:
        client.put("/workers/pool", json={"active": previous})


def test_dashboard_and_templates(client):
    r = client.get("/")
    assert r.status_code == 200 and "iseAuto" in r.text
    names = [t["file"] for t in client.get("/templates").json()]
    assert "01-baseline.json" in names


def test_replay_request(client, campaign_id):
    with store.connect() as conn:
        if store.replay_available(conn):
            pytest.skip("a 3D replay service is running: a request would open its window")
    client.post("/campaigns", json={"id": campaign_id, "name": "r", "generator": GRID})
    run_id = _store_one_run(campaign_id)
    assert client.get("/replay").json()["available"] is False
    assert client.post(f"/runs/{run_id}/replay").status_code == 409  # nobody listening: refused
    assert client.post("/runs/999999999/replay").status_code == 404
    assert client.post(f"/runs/{run_id}/replay?shuttle=2").status_code == 404  # not a fleet episode

    import psycopg
    with psycopg.connect(store.database_url(), autocommit=True, application_name=store.REPLAY_APP) as listener:
        listener.execute(f"LISTEN {store.REPLAY_CHANNEL}")
        assert client.get("/replay").json()["available"] is True
        assert client.post(f"/runs/{run_id}/replay").status_code == 202
        notes = list(listener.notifies(timeout=5, stop_after=1))
    assert [n.payload for n in notes] == [str(run_id)]  # fleet episodes: "run_id:shuttle"
