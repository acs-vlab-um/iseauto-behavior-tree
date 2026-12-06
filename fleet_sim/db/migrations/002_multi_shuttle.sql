-- Multi-shuttle jobs (worker 0.3.0). Apply to a database created before this change:
--   docker compose exec -T db psql -U iseauto -d iseauto < db/migrations/002_multi_shuttle.sql
-- New databases get the same objects from db/schema.sql.

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS num_shuttles SMALLINT;  -- NULL = single-shuttle environment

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

-- Every shuttle of the latest run of every multi-shuttle job.
CREATE OR REPLACE VIEW v_shuttle_results AS
SELECT v.campaign_id, v.job_id, v.seed, v.map, v.traffic_density, v.accident_prob, v.passengers,
       v.policy, v.profile, v.num_shuttles, v.run_id,
       s.shuttle, s.outcome, s.outcome_legacy, s.steps, s.route_completion, s.distance_m,
       s.max_speed_kmh, s.mean_speed_kmh, s.crash_with
FROM v_results v
JOIN shuttle_runs s ON s.run_id = v.run_id;
