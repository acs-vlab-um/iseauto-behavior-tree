-- iseauto-fleet-sim relational schema (PostgreSQL 16).
--
--   campaigns 1─* jobs 1─* runs 1─* events
--                               1─* telemetry
--
-- * jobs   : one row per JobSpec (one episode to simulate). Also the work queue:
--            workers claim the oldest queued row with FOR UPDATE SKIP LOCKED and hold it
--            for a lease; the orchestrator re-queues jobs whose lease expired (dead worker).
-- * runs   : one row per execution attempt of a job (a crashed worker may retry).
-- * events : collisions / out-of-road moments inside a run.
-- * telemetry : sampled ego state time series of a run (of every shuttle in multi-shuttle runs).
-- * shuttle_runs : per-shuttle outcome of a multi-shuttle run (jobs.num_shuttles not NULL).
-- Job parameters are stored as typed columns (for SQL analysis) and as the full
-- JobSpec in `spec` (so the exact input can always be re-run).

CREATE TABLE IF NOT EXISTS campaigns (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    description  TEXT,
    generator    JSONB,                       -- how the jobs were generated (grid, random, LLM, ...)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS jobs (
    id               TEXT PRIMARY KEY,         -- JobSpec.job_id
    seq              BIGSERIAL,                -- FIFO order of the queue
    campaign_id      TEXT REFERENCES campaigns(id) ON DELETE CASCADE,
    spec             JSONB NOT NULL,
    seed             INTEGER NOT NULL,
    map              TEXT NOT NULL,            -- block count ("5") or block string ("OXCS")
    traffic_density  REAL NOT NULL,
    accident_prob    REAL NOT NULL,
    passengers       SMALLINT NOT NULL,
    horizon          INTEGER NOT NULL,
    policy           TEXT NOT NULL,
    policy_seed      BIGINT NOT NULL,          -- effective seed (defaults to `seed`)
    profile          TEXT NOT NULL,
    num_shuttles     SMALLINT,                 -- NULL = single-shuttle environment (see fleet.py)
    status           TEXT NOT NULL DEFAULT 'queued'
                     CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
    attempts         SMALLINT NOT NULL DEFAULT 0,
    max_attempts     SMALLINT NOT NULL DEFAULT 3,
    claimed_by       TEXT,                     -- worker id holding the job
    lease_until      TIMESTAMPTZ,              -- claim expires after this instant
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at       TIMESTAMPTZ,
    finished_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS jobs_campaign_idx ON jobs (campaign_id);
CREATE INDEX IF NOT EXISTS jobs_queue_idx ON jobs (seq) WHERE status = 'queued';
CREATE INDEX IF NOT EXISTS jobs_lease_idx ON jobs (lease_until) WHERE status = 'running';

CREATE TABLE IF NOT EXISTS runs (
    id                 BIGSERIAL PRIMARY KEY,
    job_id             TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    outcome            TEXT NOT NULL
                       CHECK (outcome IN ('success', 'collision', 'out_of_road', 'timeout', 'other', 'error')),
    outcome_legacy     TEXT NOT NULL,
    final_flags        JSONB NOT NULL,
    steps              INTEGER NOT NULL,
    sim_time_s         REAL NOT NULL,
    wall_time_s        REAL NOT NULL,
    route_completion   REAL NOT NULL,
    distance_m         REAL NOT NULL,
    ego_mass_kg        REAL NOT NULL,
    max_speed_kmh      REAL NOT NULL,
    mean_speed_kmh     REAL NOT NULL,
    max_decel_mps2     REAL NOT NULL,
    min_dist_m         REAL,
    traffic_vehicles   INTEGER NOT NULL,
    worker_host        TEXT,
    worker_id          TEXT,                   -- host-pid of the worker process
    worker_version     TEXT,
    metadrive_version  TEXT,
    error              TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS runs_job_idx ON runs (job_id);
CREATE INDEX IF NOT EXISTS runs_outcome_idx ON runs (outcome);

CREATE TABLE IF NOT EXISTS events (
    run_id     BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    step       INTEGER NOT NULL,
    t          REAL NOT NULL,
    kind       TEXT NOT NULL,
    x          REAL NOT NULL,
    y          REAL NOT NULL,
    speed_kmh  REAL NOT NULL,
    shuttle    SMALLINT NOT NULL DEFAULT 0,  -- multi-shuttle runs: which shuttle (0 otherwise)
    PRIMARY KEY (run_id, shuttle, step, kind)
);

CREATE TABLE IF NOT EXISTS telemetry (
    run_id          BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    step            INTEGER NOT NULL,
    t               REAL NOT NULL,
    x               REAL NOT NULL,
    y               REAL NOT NULL,
    heading         REAL NOT NULL,
    speed_kmh       REAL NOT NULL,
    steering        REAL NOT NULL,
    throttle_brake  REAL NOT NULL,
    min_dist_m      REAL,
    shuttle         SMALLINT NOT NULL DEFAULT 0,  -- multi-shuttle runs: which shuttle (0 otherwise)
    PRIMARY KEY (run_id, shuttle, step)
);

-- One row per shuttle of a multi-shuttle run (the run row itself describes shuttle 0).
CREATE TABLE IF NOT EXISTS shuttle_runs (
    run_id            BIGINT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    shuttle           SMALLINT NOT NULL,       -- 0 = last of the convoy, at the single-shuttle spawn point
    outcome           TEXT NOT NULL,
    outcome_legacy    TEXT NOT NULL,
    final_flags       JSONB NOT NULL,
    steps             INTEGER NOT NULL,
    route_completion  REAL NOT NULL,
    distance_m        REAL NOT NULL,
    max_speed_kmh     REAL NOT NULL,
    mean_speed_kmh    REAL NOT NULL,
    crash_with        TEXT CHECK (crash_with IN ('shuttle', 'traffic')),
    PRIMARY KEY (run_id, shuttle)
);

-- Latest successful-or-not attempt of every job, with its parameters: the table to analyse.
CREATE OR REPLACE VIEW v_results AS
SELECT DISTINCT ON (j.id)
       j.campaign_id, j.id AS job_id, j.seed, j.map, j.traffic_density, j.accident_prob,
       j.passengers, j.horizon, j.policy, j.policy_seed, j.profile,
       r.id AS run_id, r.outcome, r.outcome_legacy, r.steps, r.sim_time_s, r.wall_time_s,
       r.route_completion, r.distance_m, r.ego_mass_kg, r.max_speed_kmh, r.mean_speed_kmh,
       r.max_decel_mps2, r.min_dist_m, r.traffic_vehicles, r.worker_host, r.created_at,
       j.num_shuttles
FROM jobs j
JOIN runs r ON r.job_id = j.id
ORDER BY j.id, r.created_at DESC, r.id DESC;

-- SR / CR / ORR / TR per campaign, as in the reference theses (errors excluded from the rates).
-- The rates count every shuttle: a multi-shuttle episode adds one outcome per shuttle (shuttle_runs),
-- a single-shuttle episode its own outcome. episodes counts episodes; shuttle_episodes the outcomes
-- behind the rates; all_arrived_rate (multi-shuttle campaigns only) the episodes where every shuttle
-- reached its destination.
CREATE OR REPLACE VIEW v_campaign_summary AS
WITH outcomes AS (
    SELECT v.campaign_id, v.run_id, coalesce(s.outcome, v.outcome) AS outcome
    FROM v_results v
    LEFT JOIN shuttle_runs s ON s.run_id = v.run_id
    WHERE v.outcome <> 'error'
), rates AS (
    SELECT campaign_id,
           count(*)                                                  AS shuttle_episodes,
           round(avg((outcome = 'success')::int) * 100, 1)           AS success_rate,
           round(avg((outcome = 'collision')::int) * 100, 1)         AS collision_rate,
           round(avg((outcome = 'out_of_road')::int) * 100, 1)       AS out_of_road_rate,
           round(avg((outcome = 'timeout')::int) * 100, 1)           AS timeout_rate
    FROM outcomes GROUP BY campaign_id
), arrived AS (
    SELECT campaign_id, round(avg(all_ok::int) * 100, 1) AS all_arrived_rate
    FROM (SELECT campaign_id, run_id, bool_and(outcome = 'success') AS all_ok
          FROM outcomes GROUP BY campaign_id, run_id) per_run
    GROUP BY campaign_id
), episodes AS (
    SELECT campaign_id,
           count(*) FILTER (WHERE outcome <> 'error')                AS episodes,
           count(*) FILTER (WHERE outcome = 'error')                 AS errors,
           round(avg(wall_time_s)::numeric, 2)                       AS mean_wall_s,
           bool_or(num_shuttles IS NOT NULL)                         AS fleet
    FROM v_results GROUP BY campaign_id
)
SELECT e.campaign_id, e.episodes, e.errors, r.success_rate, r.collision_rate, r.out_of_road_rate,
       r.timeout_rate, e.mean_wall_s, coalesce(r.shuttle_episodes, 0) AS shuttle_episodes,
       CASE WHEN e.fleet THEN a.all_arrived_rate END                 AS all_arrived_rate
FROM episodes e
LEFT JOIN rates r USING (campaign_id)
LEFT JOIN arrived a USING (campaign_id);

-- Every shuttle of the latest run of every multi-shuttle job.
CREATE OR REPLACE VIEW v_shuttle_results AS
SELECT v.campaign_id, v.job_id, v.seed, v.map, v.traffic_density, v.accident_prob, v.passengers,
       v.policy, v.profile, v.num_shuttles, v.run_id,
       s.shuttle, s.outcome, s.outcome_legacy, s.steps, s.route_completion, s.distance_m,
       s.max_speed_kmh, s.mean_speed_kmh, s.crash_with
FROM v_results v
JOIN shuttle_runs s ON s.run_id = v.run_id;

-- Runtime settings changed from the dashboard.
-- active_workers: how many of the running workers may take jobs (no row = all of them).
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
