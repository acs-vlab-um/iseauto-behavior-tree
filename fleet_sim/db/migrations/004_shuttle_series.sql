-- Events and telemetry of every shuttle of a multi-shuttle run (worker 0.6.0). Apply to a database
-- created before this change:
--   docker compose exec -T db psql -U iseauto -d iseauto < db/migrations/004_shuttle_series.sql
-- New databases get the same columns from db/schema.sql. Existing rows belong to shuttle 0 (the only
-- shuttle recorded before, and the only one of single-shuttle runs).
BEGIN;
ALTER TABLE events ADD COLUMN IF NOT EXISTS shuttle SMALLINT NOT NULL DEFAULT 0;
ALTER TABLE events DROP CONSTRAINT IF EXISTS events_pkey;
ALTER TABLE events ADD PRIMARY KEY (run_id, shuttle, step, kind);
ALTER TABLE telemetry ADD COLUMN IF NOT EXISTS shuttle SMALLINT NOT NULL DEFAULT 0;
ALTER TABLE telemetry DROP CONSTRAINT IF EXISTS telemetry_pkey;
ALTER TABLE telemetry ADD PRIMARY KEY (run_id, shuttle, step);
COMMIT;
