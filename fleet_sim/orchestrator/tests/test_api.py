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


def test_results_and_summary(client, campaign_id):
    client.post("/campaigns", json={"id": campaign_id, "name": "r", "generator": GRID})
    with store.connect() as conn:  # other campaigns may be queued: take a job of ours directly
        spec = conn.execute("SELECT spec FROM jobs WHERE campaign_id = %s ORDER BY seq LIMIT 1",
                            (campaign_id,)).fetchone()[0]
        conn.execute("UPDATE jobs SET status = 'running', claimed_by = 'w', attempts = 1 WHERE id = %s",
                     (spec["job_id"],))
        store.finish_job(conn, "w", {
            "job": spec, "outcome": "success", "outcome_legacy": "success", "final_flags": {}, "steps": 10,
            "sim_time_s": 1.0, "wall_time_s": 0.5, "route_completion": 1.0, "distance_m": 10.0,
            "ego_mass_kg": 1250.0, "max_speed_kmh": 20.0, "mean_speed_kmh": 10.0, "max_decel_mps2": 1.0,
            "min_dist_m": None, "traffic_vehicles": 0, "events": [], "telemetry": [], "worker": {}})
    c = client.get(f"/campaigns/{campaign_id}").json()
    assert c["jobs"]["done"] == 1 and c["summary"]["success_rate"] == 100.0
    assert c["episodes_per_min"] > 0
    rows = client.get(f"/campaigns/{campaign_id}/results").json()
    assert len(rows) == 1 and rows[0]["outcome"] == "success"
    assert client.get(f"/campaigns/{campaign_id}/results", params={"outcome": "collision"}).json() == []


def test_unknown_campaign_404(client):
    assert client.get("/campaigns/does-not-exist").status_code == 404
