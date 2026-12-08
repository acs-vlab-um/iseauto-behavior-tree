-- Runtime settings changed from the dashboard (worker 0.4.0). Apply to a database created before this change:
--   docker compose exec -T db psql -U iseauto -d iseauto < db/migrations/003_settings.sql
-- New databases get the same objects from db/schema.sql.

-- active_workers: how many of the running workers may take jobs (no row = all of them).
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
