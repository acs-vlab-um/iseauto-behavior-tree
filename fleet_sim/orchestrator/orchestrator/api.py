"""Orchestration API: create stress-test campaigns and follow their progress.

Workers never talk to this service: they pull jobs straight from PostgreSQL.
The orchestrator turns a campaign description into queued jobs, re-queues jobs
of dead workers (lease reaper) and reports progress, throughput and results.

Interactive docs: http://localhost:8000/docs
"""
import logging
import re
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from iseauto_sim import store
from iseauto_sim.generators import GeneratorError, generate

log = logging.getLogger("orchestrator")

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
    rate = conn.execute(
        """SELECT count(*) AS n FROM runs r JOIN jobs j ON j.id = r.job_id
           WHERE j.campaign_id = %s AND r.created_at > now() - make_interval(mins => %s)""",
        (campaign_id, THROUGHPUT_WINDOW_MIN)).fetchone()["n"] / THROUGHPUT_WINDOW_MIN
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
        return [{**r, **_progress(conn, r["id"])} for r in rows]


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
