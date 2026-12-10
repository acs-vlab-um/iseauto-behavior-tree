"""Orchestration API: create stress-test campaigns and follow their progress.

Workers never talk to this service: they pull jobs straight from PostgreSQL.
The orchestrator turns a campaign description into queued jobs, re-queues jobs
of dead workers (lease reaper) and reports progress, throughput and results.

Dashboard: http://localhost:8000/   Interactive docs: http://localhost:8000/docs
"""
import json
import logging
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from iseauto_sim import store
from iseauto_sim.generators import GeneratorError, generate

log = logging.getLogger("orchestrator")

STATIC = Path(__file__).parent / "static"  # dashboard (served at /)
TEMPLATES = Path(os.environ.get("CAMPAIGN_TEMPLATES", "/app/campaigns"))
REAPER_INTERVAL_S = 30
THROUGHPUT_WINDOW_MIN = 5
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

pool = ConnectionPool(store.database_url(), min_size=1, max_size=8, open=False,
                      kwargs={"row_factory": dict_row})


def _reaper(stop: threading.Event) -> None:
    while not stop.wait(REAPER_INTERVAL_S):
        try:
            with pool.connection() as conn:
                n = store.requeue_expired(conn)
            if n:
                log.warning("re-queued %d jobs with expired lease", n)
        except Exception:  # keep the reaper alive across transient DB errors
            log.exception("reaper failed")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    pool.open(wait=True)
    stop = threading.Event()
    thread = threading.Thread(target=_reaper, args=(stop,), daemon=True)
    thread.start()
    yield
    stop.set()
    pool.close()


app = FastAPI(title="iseauto-fleet-sim orchestrator", version="0.1.0", lifespan=lifespan,
              description=__doc__)


class CampaignCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    id: Optional[str] = Field(None, description="optional readable id; generated if omitted")
    description: Optional[str] = None
    generator: Dict[str, Any] = Field(..., description="see iseauto_sim.generators")
    max_attempts: int = Field(3, ge=1, le=10)


# ----------------------------------------------------------------------------- helpers

def _campaign_or_404(conn, campaign_id: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM campaigns WHERE id = %s", (campaign_id,)).fetchone()
    if row is None:
        raise HTTPException(404, f"campaign {campaign_id!r} not found")
    return row


def _progress(conn, campaign_id: str) -> Dict[str, Any]:
    counts = {s: 0 for s in ("queued", "running", "done", "failed", "cancelled")}
    for r in conn.execute("SELECT status, count(*) AS n FROM jobs WHERE campaign_id = %s GROUP BY status",
                          (campaign_id,)):
        counts[r["status"]] = r["n"]
    total = sum(counts.values())
    finished = counts["done"] + counts["failed"] + counts["cancelled"]
    # Episodes per minute over the last THROUGHPUT_WINDOW_MIN minutes, or since the first of these
    # episodes started if that is more recent (a campaign that just started is not averaged over idle time).
    w = conn.execute(
        """SELECT count(*) AS n,
                  extract(epoch FROM now() - greatest(min(j.started_at), now() - make_interval(mins => %s))) AS s
           FROM runs r JOIN jobs j ON j.id = r.job_id
           WHERE j.campaign_id = %s AND r.created_at > now() - make_interval(mins => %s)""",
        (THROUGHPUT_WINDOW_MIN, campaign_id, THROUGHPUT_WINDOW_MIN)).fetchone()
    rate = w["n"] / max(float(w["s"] or 0) / 60, 0.25) if w["n"] else 0.0
    remaining = counts["queued"] + counts["running"]
    return {
        "jobs": counts, "total": total,
        "progress_pct": round(100 * finished / total, 1) if total else 0.0,
        "episodes_per_min": round(rate, 2),
        "eta_min": round(remaining / rate, 1) if rate and remaining else None,
    }


def _summary(conn, campaign_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM v_campaign_summary WHERE campaign_id = %s", (campaign_id,)).fetchone()
    if row is None:
        return None
    row.pop("campaign_id")
    return {k: (float(v) if v is not None and not isinstance(v, int) else v) for k, v in row.items()}


# ----------------------------------------------------------------------------- endpoints

@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok"}


@app.post("/campaigns", status_code=201)
def create_campaign(body: CampaignCreate):
    campaign_id = body.id or f"{re.sub(r'[^A-Za-z0-9]+', '-', body.name).strip('-').lower()[:40]}-{uuid.uuid4().hex[:6]}"
    if not _ID_RE.match(campaign_id):
        raise HTTPException(422, "id may contain letters, digits, '_', '.', '-' (max 64 chars)")
    try:
        specs = generate(body.generator, campaign_id)
    except GeneratorError as e:
        raise HTTPException(422, str(e))
    with pool.connection() as conn:  # one transaction: campaign and all its jobs, or nothing
        exists = conn.execute("SELECT 1 FROM campaigns WHERE id = %s", (campaign_id,)).fetchone()
        if exists:
            raise HTTPException(409, f"campaign {campaign_id!r} already exists")
        conn.execute("INSERT INTO campaigns (id, name, description, generator) VALUES (%s, %s, %s, %s)",
                     (campaign_id, body.name, body.description, Jsonb(body.generator)))
        n = store.enqueue(conn, (s.to_dict() for s in specs), max_attempts=body.max_attempts)
    return {"id": campaign_id, "jobs": n}


@app.get("/campaigns")
def list_campaigns():
    with pool.connection() as conn:
        rows = conn.execute("SELECT id, name, created_at FROM campaigns ORDER BY created_at DESC").fetchall()
        sr = {r["campaign_id"]: r["success_rate"] for r in
              conn.execute("SELECT campaign_id, success_rate FROM v_campaign_summary")}
        return [{**r, **_progress(conn, r["id"]),
                 "success_rate": None if sr.get(r["id"]) is None else float(sr[r["id"]])} for r in rows]


@app.get("/campaigns/{campaign_id}")
def get_campaign(campaign_id: str):
    with pool.connection() as conn:
        c = _campaign_or_404(conn, campaign_id)
        return {**c, **_progress(conn, campaign_id), "summary": _summary(conn, campaign_id)}


@app.get("/campaigns/{campaign_id}/results")
def campaign_results(campaign_id: str, limit: int = Query(100, ge=1, le=10_000), offset: int = Query(0, ge=0),
                     outcome: Optional[str] = None):
    with pool.connection() as conn:
        _campaign_or_404(conn, campaign_id)
        sql = "SELECT * FROM v_results WHERE campaign_id = %s"
        args: list = [campaign_id]
        if outcome:
            sql += " AND outcome = %s"
            args.append(outcome)
        sql += " ORDER BY seed, job_id LIMIT %s OFFSET %s"
        return conn.execute(sql, args + [limit, offset]).fetchall()


@app.post("/campaigns/{campaign_id}/retry-failed")
def retry_failed(campaign_id: str):
    with pool.connection() as conn:
        _campaign_or_404(conn, campaign_id)
        cur = conn.execute("""UPDATE jobs SET status = 'queued', attempts = 0, finished_at = NULL
                              WHERE campaign_id = %s AND status = 'failed'""", (campaign_id,))
        return {"requeued": cur.rowcount}


@app.post("/campaigns/{campaign_id}/cancel")
def cancel(campaign_id: str):
    """Cancel queued jobs. Running episodes finish normally."""
    with pool.connection() as conn:
        _campaign_or_404(conn, campaign_id)
        cur = conn.execute("""UPDATE jobs SET status = 'cancelled', finished_at = now()
                              WHERE campaign_id = %s AND status = 'queued'""", (campaign_id,))
        return {"cancelled": cur.rowcount}


@app.post("/campaigns/preview")
def preview_campaign(body: Dict[str, Any] = Body(..., examples=[{"type": "grid", "seeds": {"start": 0, "count": 10}}])):
    """Validate a generator and count its jobs without queueing anything."""
    try:
        specs = generate(body, "preview")
    except GeneratorError as e:
        raise HTTPException(422, str(e))
    sample = [{k: v for k, v in s.to_dict().items() if k not in ("job_id", "campaign_id")} for s in specs[:3]]
    return {"jobs": len(specs), "sample": sample}


@app.get("/campaigns/{campaign_id}/recent")
def recent_runs(campaign_id: str, limit: int = Query(20, ge=1, le=200)):
    """Latest stored episodes of a campaign, newest first."""
    with pool.connection() as conn:
        _campaign_or_404(conn, campaign_id)
        return conn.execute(
            """SELECT r.id AS run_id, r.created_at, j.seed, j.map, j.traffic_density, j.accident_prob,
                      j.passengers, j.policy, j.num_shuttles, r.outcome, r.route_completion,
                      r.wall_time_s, r.worker_id,
                      ARRAY(SELECT s.outcome FROM shuttle_runs s WHERE s.run_id = r.id
                            ORDER BY s.shuttle) AS shuttle_outcomes
               FROM runs r JOIN jobs j ON j.id = r.job_id
               WHERE j.campaign_id = %s ORDER BY r.created_at DESC, r.id DESC LIMIT %s""",
            (campaign_id, limit)).fetchall()


REPLAY_HINT = "docker compose --profile replay up -d replay"


@app.get("/replay")
def replay_status():
    """Whether a 3D replay service is listening (see iseauto_sim.replay --serve)."""
    with pool.connection() as conn:
        return {"available": store.replay_available(conn), "start_with": REPLAY_HINT}


@app.post("/runs/{run_id}/replay", status_code=202)
def replay_run(run_id: int, shuttle: Optional[int] = Query(None, ge=0, description="fleet episode: shuttle to follow")):
    """Open the episode in MetaDrive's 3D window on the machine running the replay service."""
    with pool.connection() as conn:
        if conn.execute("SELECT 1 FROM runs WHERE id = %s", (run_id,)).fetchone() is None:
            raise HTTPException(404, f"run {run_id} not found")
        if shuttle is not None and conn.execute("SELECT 1 FROM shuttle_runs WHERE run_id = %s AND shuttle = %s",
                                                (run_id, shuttle)).fetchone() is None:
            raise HTTPException(404, f"run {run_id} has no shuttle {shuttle}")
        if not store.replay_available(conn):
            raise HTTPException(409, f"no 3D replay service is running; start it with: {REPLAY_HINT}")
        store.request_replay(conn, run_id, shuttle)
    return {"requested": run_id, "shuttle": shuttle}


@app.get("/runs/{run_id}")
def get_run(run_id: int):
    """One episode: outcome and metrics, job parameters, events, telemetry and (fleet runs) every shuttle."""
    with pool.connection() as conn:
        run = conn.execute(
            """SELECT r.*, j.campaign_id, j.seed, j.map, j.traffic_density, j.accident_prob, j.passengers,
                      j.horizon, j.policy, j.profile, j.num_shuttles,
                      coalesce(j.spec->>'fleet_layout', 'convoy') AS fleet_layout
               FROM runs r JOIN jobs j ON j.id = r.job_id WHERE r.id = %s""", (run_id,)).fetchone()
        if run is None:
            raise HTTPException(404, f"run {run_id} not found")
        run["events"] = conn.execute("SELECT shuttle, step, t, kind, x, y, speed_kmh FROM events WHERE run_id = %s "
                                     "ORDER BY shuttle, step", (run_id,)).fetchall()
        run["telemetry"] = conn.execute(
            "SELECT shuttle, step, t, x, y, heading, speed_kmh, steering, throttle_brake, min_dist_m FROM telemetry "
            "WHERE run_id = %s ORDER BY shuttle, step", (run_id,)).fetchall()
        run["shuttles"] = conn.execute("SELECT * FROM shuttle_runs WHERE run_id = %s ORDER BY shuttle",
                                       (run_id,)).fetchall()
        return run


@app.get("/throughput")
def throughput(minutes: int = Query(30, ge=1, le=1440)):
    """Episodes stored per minute over the last ``minutes`` (all campaigns), oldest first."""
    with pool.connection() as conn:
        return conn.execute(
            """SELECT m AS minute, count(r.id) AS episodes
               FROM generate_series(date_trunc('minute', now()) - make_interval(mins => %s - 1),
                                    date_trunc('minute', now()), interval '1 minute') AS m
               LEFT JOIN runs r ON date_trunc('minute', r.created_at) = m
               GROUP BY m ORDER BY m""", (minutes,)).fetchall()


class PoolUpdate(BaseModel):
    active: Optional[int] = Field(..., ge=0, le=256, description="active-worker limit; null = no limit")


def _pool_state(conn) -> Dict[str, Any]:
    limit = store.active_workers(conn)
    rows = conn.execute(
        """SELECT substr(a.application_name, %s) AS worker_id, a.backend_start AS connected_since,
                  l.objid::int AS slot
           FROM pg_stat_activity a
           LEFT JOIN pg_locks l ON l.pid = a.pid AND l.locktype = 'advisory' AND l.granted
                                AND l.classid = %s AND l.objsubid = 2
           WHERE a.application_name LIKE %s
           ORDER BY a.application_name""",
        (len(store.WORKER_APP_PREFIX) + 1, store.SLOT_LOCK_CLASS, store.WORKER_APP_PREFIX + "%")).fetchall()
    jobs = {r["claimed_by"]: r for r in conn.execute(
        """SELECT claimed_by, campaign_id, seed, map, started_at FROM jobs WHERE status = 'running'""")}
    stats = {r["worker_id"]: r for r in conn.execute(
        """SELECT worker_id, count(*) AS episodes, round(avg(wall_time_s)::numeric, 1) AS mean_episode_s
           FROM runs WHERE created_at > now() - interval '10 minutes' GROUP BY worker_id""")}
    workers = []
    for r in rows:
        wid = r["worker_id"]
        job, st = jobs.get(wid), stats.get(wid, {})
        workers.append({**r, "active": limit is None or r["slot"] is not None,
                        "current_job": None if job is None else {k: job[k] for k in ("campaign_id", "seed", "map",
                                                                                      "started_at")},
                        "episodes_10min": st.get("episodes", 0), "mean_episode_s": st.get("mean_episode_s")})
    return {"limit": limit, "online": len(workers), "active": sum(w["active"] for w in workers),
            "workers": workers}


@app.get("/workers/pool")
def get_pool():
    """Connected workers, which of them may take jobs, and the active-worker limit."""
    with pool.connection() as conn:
        return _pool_state(conn)


@app.put("/workers/pool")
def set_pool(body: PoolUpdate):
    """Set how many of the running workers take jobs (null: all). Workers above the limit finish
    their current episode, then pause. Starting more worker containers is done with Docker."""
    with pool.connection() as conn:
        store.set_active_workers(conn, body.active)
    with pool.connection() as conn:
        return _pool_state(conn)


@app.get("/templates")
def templates():
    """Campaign definitions shipped in campaigns/*.json, to start from in the dashboard."""
    out = []
    for f in sorted(TEMPLATES.glob("*.json")):
        try:
            body = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"file": f.name, "name": body.get("name", f.stem), "description": body.get("description"),
                    "generator": body.get("generator")})
    return out


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})  # new dashboard after a rebuild


@app.get("/workers")
def workers(minutes: int = Query(10, ge=1, le=1440)):
    """Workers that stored a result in the last ``minutes``, with their throughput."""
    with pool.connection() as conn:
        return conn.execute(
            """SELECT worker_id, worker_host, count(*) AS episodes, max(created_at) AS last_seen,
                      round(avg(wall_time_s)::numeric, 2) AS mean_episode_s
               FROM runs WHERE worker_id IS NOT NULL AND created_at > now() - make_interval(mins => %s)
               GROUP BY worker_id, worker_host ORDER BY worker_id""", (minutes,)).fetchall()


@app.get("/queue")
def queue():
    with pool.connection() as conn:
        return conn.execute(
            """SELECT count(*) FILTER (WHERE status = 'queued')  AS queued,
                      count(*) FILTER (WHERE status = 'running') AS running,
                      count(*) FILTER (WHERE status = 'running' AND lease_until < now()) AS expired_leases
               FROM jobs""").fetchone()
