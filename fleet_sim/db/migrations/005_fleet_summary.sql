-- Campaign outcome rates over every shuttle of multi-shuttle episodes, not only shuttle 0.
--   docker compose exec -T db psql -U iseauto -d iseauto < db/migrations/005_fleet_summary.sql
BEGIN;
DROP VIEW IF EXISTS v_campaign_summary;
-- SR / CR / ORR / TR per campaign, as in the reference theses (errors excluded from the rates).
-- The rates count every shuttle: a multi-shuttle episode adds one outcome per shuttle (shuttle_runs),
-- a single-shuttle episode its own outcome. episodes counts episodes; shuttle_episodes the outcomes
-- behind the rates; all_arrived_rate (multi-shuttle campaigns only) the episodes where every shuttle
-- reached its destination.
CREATE VIEW v_campaign_summary AS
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
COMMIT;
