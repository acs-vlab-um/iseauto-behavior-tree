"""PostgreSQL persistence of jobs and episode results (schema: db/schema.sql).

Functions take an open ``psycopg.Connection`` and never commit: the caller
decides the transaction boundary (one result = one transaction in the worker,
a rolled-back transaction in tests). Results are handled as plain dicts
(``EpisodeResult.to_dict()`` or a line of a results JSONL file), so this module
does not import MetaDrive.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, Optional

import psycopg
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

DEFAULT_URL = "postgresql://iseauto:iseauto@localhost:5432/iseauto"

TELEMETRY_COLUMNS = ("step", "t", "x", "y", "heading", "speed_kmh", "steering", "throttle_brake", "min_dist_m",
                     "shuttle")


def database_url(url: Optional[str] = None) -> str:
    return url or os.environ.get("DATABASE_URL", DEFAULT_URL)


def connect(url: Optional[str] = None, application_name: Optional[str] = None) -> psycopg.Connection:
    kwargs = {"application_name": application_name} if application_name else {}
    return psycopg.connect(database_url(url), **kwargs)


# ----------------------------------------------------------------------------- active workers
# The dashboard limits how many of the running workers take jobs (settings.active_workers), so the
# degree of parallelism can be changed live without access to Docker. A worker may take jobs only
# while it holds one of the slots 0..limit-1, a session-level advisory lock: a slot is freed when the
# worker gives it back or when its connection closes (worker stopped or crashed).
# Workers name their connection WORKER_APP_PREFIX + worker id, so they are visible in pg_stat_activity.

WORKER_APP_PREFIX = "iseauto-worker "
SLOT_LOCK_CLASS = 7331  # first key of the slots' advisory locks (second key = slot number)


def _scalar(conn: psycopg.Connection, sql: str, args=()) -> Any:
    """First column of the first row (or None), whatever the connection's row factory."""
    with conn.cursor(row_factory=tuple_row) as cur:
        row = cur.execute(sql, args).fetchone()
    return None if row is None else row[0]


def active_workers(conn: psycopg.Connection) -> Optional[int]:
    """Configured limit of active workers; None = no limit."""
    value = _scalar(conn, "SELECT value FROM settings WHERE key = 'active_workers'")
    return None if value is None else int(value)


def set_active_workers(conn: psycopg.Connection, limit: Optional[int]) -> None:
    if limit is None:
        conn.execute("DELETE FROM settings WHERE key = 'active_workers'")
    else:
        conn.execute("""INSERT INTO settings (key, value) VALUES ('active_workers', %s)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                     (Jsonb(int(limit)),))


def try_slot(conn: psycopg.Connection, slot: int) -> bool:
    return bool(_scalar(conn, "SELECT pg_try_advisory_lock(%s, %s)", (SLOT_LOCK_CLASS, slot)))


def release_slot(conn: psycopg.Connection, slot: int) -> None:
    conn.execute("SELECT pg_advisory_unlock(%s, %s)", (SLOT_LOCK_CLASS, slot))


# ----------------------------------------------------------------------------- 3D replay requests
# The dashboard asks for a 3D replay with a NOTIFY on REPLAY_CHANNEL (payload: run id); the replay service
# (python -m iseauto_sim.replay --serve, on the desktop machine) LISTENs and names its connection
# REPLAY_APP, so the dashboard can tell whether anyone is listening. Nothing is stored: a request made
# while no replay service runs is refused, not queued.

REPLAY_APP = "iseauto-replay"
REPLAY_CHANNEL = "iseauto_replay"


def replay_available(conn: psycopg.Connection) -> bool:
    return bool(_scalar(conn, "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s", (REPLAY_APP,)))


def request_replay(conn: psycopg.Connection, run_id: int, shuttle: Optional[int] = None) -> None:
    """Delivered when the transaction commits. Payload "run_id" or, for a fleet episode, "run_id:shuttle"."""
    conn.execute("SELECT pg_notify(%s, %s)", (REPLAY_CHANNEL, str(run_id) if shuttle is None else f"{run_id}:{shuttle}"))


def ensure_campaign(conn: psycopg.Connection, campaign_id: str, name: Optional[str] = None,
                    description: Optional[str] = None, generator: Optional[Dict[str, Any]] = None) -> None:
    conn.execute(
        """INSERT INTO campaigns (id, name, description, generator) VALUES (%s, %s, %s, %s)
           ON CONFLICT (id) DO NOTHING""",
        (campaign_id, name or campaign_id, description, Jsonb(generator) if generator is not None else None),
    )


def upsert_job(conn: psycopg.Connection, spec: Dict[str, Any], status: str = "queued") -> None:
    """Insert a job (no-op if it exists). Creates a placeholder campaign if needed."""
    if spec.get("campaign_id"):
        ensure_campaign(conn, spec["campaign_id"])
    policy_seed = spec["seed"] if spec.get("policy_seed") is None else spec["policy_seed"]
    conn.execute(
        """INSERT INTO jobs (id, campaign_id, spec, seed, map, traffic_density, accident_prob,
                             passengers, horizon, policy, policy_seed, profile, num_shuttles, status)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO NOTHING""",
        (spec["job_id"], spec.get("campaign_id"), Jsonb(spec), spec["seed"], str(spec["map"]),
         spec["traffic_density"], spec["accident_prob"], spec["passengers"], spec["horizon"],
         spec["policy"], policy_seed, spec["profile"], spec.get("num_shuttles"), status),
    )


def insert_result(conn: psycopg.Connection, result: Dict[str, Any]) -> int:
    """Store a result produced outside the queue (CLI ``--db``, loader). Returns the run id."""
    spec = result["job"]
    upsert_job(conn, spec)
    run_id = _insert_run(conn, result)
    conn.execute(
        """UPDATE jobs SET status = %s, finished_at = now(), started_at = coalesce(started_at, now()),
                          attempts = attempts + 1
           WHERE id = %s""",
        ("failed" if result["outcome"] == "error" else "done", spec["job_id"]),
    )
    return run_id


# ----------------------------------------------------------------------------- queue

def enqueue(conn: psycopg.Connection, specs: Iterable[Dict[str, Any]], max_attempts: int = 3) -> int:
    """Insert jobs as 'queued' (existing ids are left untouched). Returns the number of new jobs."""
    rows = []
    for spec in specs:
        policy_seed = spec["seed"] if spec.get("policy_seed") is None else spec["policy_seed"]
        rows.append((spec["job_id"], spec.get("campaign_id"), Jsonb(spec), spec["seed"], str(spec["map"]),
                     spec["traffic_density"], spec["accident_prob"], spec["passengers"], spec["horizon"],
                     spec["policy"], policy_seed, spec["profile"], spec.get("num_shuttles"), max_attempts))
    with conn.cursor() as cur:
        cur.executemany(
            """INSERT INTO jobs (id, campaign_id, spec, seed, map, traffic_density, accident_prob, passengers,
                                 horizon, policy, policy_seed, profile, num_shuttles, max_attempts)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (id) DO NOTHING""",
            rows,
        )
        return cur.rowcount if cur.rowcount >= 0 else len(rows)


def claim_job(conn: psycopg.Connection, worker_id: str, lease_s: float = 900) -> Optional[Dict[str, Any]]:
    """Atomically take the oldest queued job. Commit right after, so other workers see it as running.

    ``FOR UPDATE SKIP LOCKED`` lets many workers poll concurrently without blocking each other
    or ever receiving the same job.
    """
    row = conn.execute(
        """UPDATE jobs SET status = 'running', claimed_by = %s, attempts = attempts + 1,
                          started_at = now(), lease_until = now() + make_interval(secs => %s)
           WHERE id = (SELECT id FROM jobs WHERE status = 'queued'
                       ORDER BY seq FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING spec""",
        (worker_id, lease_s),
    ).fetchone()
    return row[0] if row else None


def finish_job(conn: psycopg.Connection, worker_id: str, result: Dict[str, Any]) -> int:
    """Store the result of a claimed job and settle its status. Returns the run id.

    A run is always stored (even if the lease was lost meanwhile: the data is valid). Errors are
    re-queued until ``max_attempts`` is reached. The status only changes while this worker still
    holds the job, so a late worker cannot overwrite a newer attempt.
    """
    run_id = _insert_run(conn, result, worker_id)
    conn.execute(
        """UPDATE jobs SET
               status = CASE WHEN %(error)s AND attempts < max_attempts THEN 'queued'
                             WHEN %(error)s THEN 'failed' ELSE 'done' END,
               finished_at = CASE WHEN %(error)s AND attempts < max_attempts THEN NULL ELSE now() END,
               claimed_by = NULL, lease_until = NULL
           WHERE id = %(id)s AND status = 'running' AND claimed_by = %(worker)s""",
        {"error": result["outcome"] == "error", "id": result["job"]["job_id"], "worker": worker_id},
    )
    return run_id


def requeue_expired(conn: psycopg.Connection) -> int:
    """Return jobs whose lease expired (worker died or hung) to the queue, or fail them."""
    cur = conn.execute(
        """UPDATE jobs SET status = CASE WHEN attempts < max_attempts THEN 'queued' ELSE 'failed' END,
                          finished_at = CASE WHEN attempts < max_attempts THEN NULL ELSE now() END,
                          claimed_by = NULL, lease_until = NULL
           WHERE status = 'running' AND lease_until < now()"""
    )
    return cur.rowcount


def _insert_run(conn: psycopg.Connection, result: Dict[str, Any], worker_id: Optional[str] = None) -> int:
    spec = result["job"]
    worker = result.get("worker") or {}
    run_id = conn.execute(
        """INSERT INTO runs (job_id, outcome, outcome_legacy, final_flags, steps, sim_time_s, wall_time_s,
                             route_completion, distance_m, ego_mass_kg, max_speed_kmh, mean_speed_kmh,
                             max_decel_mps2, min_dist_m, traffic_vehicles, worker_host, worker_id,
                             worker_version, metadrive_version, error)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           RETURNING id""",
        (spec["job_id"], result["outcome"], result["outcome_legacy"], Jsonb(result["final_flags"]),
         result["steps"], result["sim_time_s"], result["wall_time_s"], result["route_completion"],
         result["distance_m"], result["ego_mass_kg"], result["max_speed_kmh"], result["mean_speed_kmh"],
         result["max_decel_mps2"], result["min_dist_m"], result["traffic_vehicles"], worker.get("host"),
         worker_id, worker.get("worker_version"), worker.get("metadrive_version"), result.get("error")),
    ).fetchone()[0]

    events = result.get("events") or []
    if events:
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO events (run_id, step, t, kind, x, y, speed_kmh, shuttle)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                [(run_id, e["step"], e["t"], e["kind"], e["x"], e["y"], e["speed_kmh"], e.get("shuttle", 0))
                 for e in events],
            )
    _copy_telemetry(conn, run_id, result.get("telemetry") or [])

    shuttles = result.get("shuttles") or []
    if shuttles:
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO shuttle_runs (run_id, shuttle, outcome, outcome_legacy, final_flags, steps,
                                             route_completion, distance_m, max_speed_kmh, mean_speed_kmh,
                                             crash_with)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [(run_id, s["shuttle"], s["outcome"], s["outcome_legacy"], Jsonb(s["final_flags"]), s["steps"],
                  s["route_completion"], s["distance_m"], s["max_speed_kmh"], s["mean_speed_kmh"],
                  s.get("crash_with")) for s in shuttles],
            )
    return run_id


def _copy_telemetry(conn: psycopg.Connection, run_id: int, samples: Iterable[Dict[str, Any]]) -> None:
    """Bulk-load the time series with COPY (much faster than row INSERTs)."""
    cols = ", ".join(("run_id",) + TELEMETRY_COLUMNS)
    with conn.cursor() as cur, cur.copy(f"COPY telemetry ({cols}) FROM STDIN") as copy:
        for s in samples:
            copy.write_row((run_id,) + tuple(s.get(c, 0) if c == "shuttle" else s[c] for c in TELEMETRY_COLUMNS))
