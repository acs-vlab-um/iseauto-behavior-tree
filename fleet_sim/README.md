# iseauto-fleet-sim

Distributed architecture for parallel stress-testing of the TalTech **iseAuto** autonomous shuttle in the
[MetaDrive](https://github.com/metadriverse/metadrive) simulator.

This folder is self-contained (bachelor's thesis of Salvatore Riccio): it does not use or modify the ROS 2
package at the repository root, and all commands below are run from inside `fleet_sim/`.

## Architecture

```
POST /campaigns ──> orchestrator (FastAPI) ──> PostgreSQL: campaigns, jobs (= queue), runs, events, telemetry
                         │ lease reaper                ▲ claim (FOR UPDATE SKIP LOCKED) / store result
                         ▼                             │
                    progress, results          N × worker containers (headless MetaDrive + iseAuto)
```

* The **orchestrator** expands a campaign description (grid, random sampling, explicit list) into
  validated jobs, reports progress/throughput/results and re-queues jobs whose worker died (lease expiry).
* **Workers** pull jobs straight from PostgreSQL. `SELECT ... FOR UPDATE SKIP LOCKED` gives each job to
  exactly one worker without a separate message broker. Failed episodes are retried up to `max_attempts`.
  On SIGTERM a worker finishes and stores its current episode, so scaling down loses no work.

## Layout

| Path | Content |
|---|---|
| `db/schema.sql` | Tables and analysis views (`v_results`, `v_campaign_summary`) |
| `orchestrator/` | FastAPI service (`orchestrator/api.py`), image built from the repository root |
| `worker/` | Docker image of a simulation worker (headless MetaDrive 0.4.3 + iseAuto) |
| `worker/src/iseauto_sim/vehicle.py` | `IseAutoVehicle`, registered as `vehicle_model="iseauto"` without patching MetaDrive |
| `worker/src/iseauto_sim/job.py` | `JobSpec` (one episode) and `EpisodeResult`; no MetaDrive import |
| `worker/src/iseauto_sim/generators.py` | Campaign generators (grid, random, list); shared with the orchestrator |
| `worker/src/iseauto_sim/store.py` | PostgreSQL access: queue (claim, finish, re-queue) and result storage |
| `worker/src/iseauto_sim/worker.py` | Queue worker loop |
| `worker/src/iseauto_sim/runner.py` | Runs a job in a fresh MetaDrive environment |
| `worker/src/iseauto_sim/outcome.py` | Outcome classification (`outcome` and the reference theses' `outcome_legacy`) |
| `worker/src/iseauto_sim/policy.py` | Driving policies: expert (seeded stochastic, deterministic) and rule-based IDM |
| `worker/src/iseauto_sim/fleet.py` | Several shuttles in the same scene (`num_shuttles`), MetaDrive multi-agent environment |
| `db/migrations/` | Schema changes for databases created before them |
| `worker/src/iseauto_sim/cli.py`, `load.py` | Run jobs without the queue; import result JSONL files |
| `worker/assets/iseauto/` | glTF model of the shuttle |
| `campaigns/` | Stress-test campaign definitions and `submit.py` |
| `bench/` | Scalability benchmark (`scaling.py`) and its report (`report.py`) |
| `analysis/` | Statistical analysis (`analyze.py`, own image) and the reference-thesis integration check |

## Stress-test campaigns

Submit with `python campaigns/submit.py campaigns/0*.json` (stdlib only; campaigns are queued in that order).
`07-llm-terrenzi.json` and `08-random-scenarios.json` are written by `campaigns/make_llm_campaigns.py`
(fixed random draw).

| Campaign | Jobs | Design | Question |
|---|---|---|---|
| `stress-baseline` | 1000 | 5 random blocks, traffic 0.14, seeds 10–1009 | Same setup as the reference thesis: is its success rate reproduced? |
| `stress-factorial-v2` | 900 | traffic {0.05, 0.15, 0.25, 0.35} × accident prob. {0, 0.1, 0.2} × passengers {0, 3, 6}, same 25 seeds per cell | Effect of each factor and their interactions (paired comparison) |
| `stress-road-elements` | 300 | `SSSS`, `CCCC`, `XXXX`, `TTTT`, `OOOO`, `RRRR`, same 50 seeds | Which road element causes failures |
| `stress-random-v2` | 600 | parameters drawn uniformly over the operating envelope | Regression model of failure probability |
| `stress-policies` | 400 | baseline seeds 10–209 with `expert_deterministic` and `idm` | Effect of the driving policy |
| `stress-llm-terrenzi` | 400 | the 4 Gemini scenarios of the Terrenzi thesis, seeds 0–49, horizon 2500, profiles `reference` and `strict` | Are the reported LLM results reproduced? |
| `stress-random-scenarios` | 2500 | 50 scenarios drawn from the parameter space allowed to the LLM, same seeds | Are LLM scenarios more critical than random ones? |
| `stress-fleet` | 300 | baseline seeds 10–109 with 1, 3 and 5 shuttles in the same scene | Feasibility of a fleet in one scene; effect of the other shuttles |

`stress-factorial` and `stress-random` (without `-v2`) were run with worker 0.1.0, where the passenger mass
did not reach the physics (see `vehicle.py`); their passenger effect is not valid and they are kept only for
traceability.

## Analysis

```bash
docker compose run --rm analysis      # -> results/analysis/summary.md and fig-*.pdf/png
```

Wilson 95% intervals for rates, McNemar's exact test for paired comparisons (same seed, one factor
changed), Cochran's Q across road elements, logistic regression of failure (standard errors clustered
by seed in the factorial design).
The telemetry section aligns every failed episode on its last step (impact or road exit) and
compares the last seconds of driving with normal driving in successful episodes; two case studies are
picked automatically as the episodes closest to the median.

`analysis/larussa_integration_check.py` re-applies the reference thesis' in-place `DefaultVehicle` edit
at runtime and checks that it reproduces our episodes seed by seed.

## Quick start

```bash
docker compose up -d --build --scale worker=4          # db + orchestrator + 4 workers
curl -X POST localhost:8000/campaigns -H 'Content-Type: application/json' -d '{
  "name": "density sweep",
  "generator": {"type": "grid", "seeds": {"start": 0, "count": 100},
                "params": {"traffic_density": [0.1, 0.2, 0.3]}, "fixed": {"map": 5}}}'
curl localhost:8000/campaigns/<id>                     # progress, ETA, SR/CR/ORR/TR
curl localhost:8000/workers                            # per-worker throughput
docker compose up -d --scale worker=8                  # scale while running
```

API docs: http://localhost:8000/docs. Generator formats are documented in `generators.py`.

Without the queue (one-off runs, results to a file and optionally to the database):

```bash
docker compose run --rm cli --seeds 0:10 --map 5 --summary-only
docker compose run --rm cli --seeds 0:10 --campaign demo --db --out /out/demo.jsonl
docker compose run --rm --entrypoint python cli -m iseauto_sim.load /out/old.jsonl --campaign old --fill profile=strict
```

Tests (need the `db` service running):

```bash
docker compose run --rm --entrypoint python cli -m pytest -q tests
docker compose exec orchestrator python -m pytest -q tests
```

The schema is only applied when the `pgdata` volume is created. Existing databases are updated with the
scripts in `db/migrations/` (keeps the results), e.g.
`docker compose exec -T db psql -U iseauto -d iseauto < db/migrations/002_multi_shuttle.sql`.

A job is a JSON object, e.g. `{"seed": 3, "map": "OXCS", "traffic_density": 0.2, "passengers": 4}`.
See `JobSpec` for all fields and their validation.

## Backup

All results live in the `pgdata` Docker volume (`docker compose down -v` deletes it). Dump and restore:

```bash
docker compose exec -T db pg_dump -U iseauto -d iseauto -Fc -Z 9 -f /tmp/iseauto.dump
docker compose cp db:/tmp/iseauto.dump results/db/iseauto-$(date +%Y%m%d).dump
docker compose cp results/db/<file>.dump db:/tmp/restore.dump
docker compose exec -T db pg_restore -U iseauto -d iseauto --clean --if-exists /tmp/restore.dump
```

In Git Bash prefix the `exec` commands with `MSYS_NO_PATHCONV=1`.

## Several shuttles in the same scene

`"num_shuttles": n` (1–6) runs n shuttles in one scene with MetaDrive's multi-agent environment and the same
procedural map, traffic and accidents (`fleet.py`). The shuttles start as a convoy on lane 0 of the first road,
10 m apart; shuttle 0 starts at the single-shuttle spawn point. Each shuttle's outcome goes to `shuttle_runs`
(view `v_shuttle_results`), including whether a collision was with another shuttle or with traffic; the run
row, events and telemetry describe shuttle 0. Without `num_shuttles` the single-shuttle environment is used.
With one shuttle the multi-agent environment does not reproduce the single-shuttle one step for step, so a
fleet campaign's control condition is `num_shuttles=1`.

MetaDrive sorts the vehicles the expert observes by distance, starting from a `set`: on exact distance ties
(common in a convoy) their order follows memory addresses and differs between processes. During fleet episodes
ties are broken by position, which makes them reproducible; single-shuttle episodes are not affected.

## Reproducibility

A job always produces the same episode, on any worker:

* MetaDrive's Expert Policy adds Gaussian noise to its actions using numpy's global RNG, unseeded upstream.
  The worker seeds it per episode with `policy_seed` (default: the scenario `seed`).
  `policy="expert_deterministic"` uses the mean action instead.
* Reusing one MetaDrive environment across `reset(seed)` calls is not reproducible in 0.4.3 (state leaks
  between episodes), so every job runs in a freshly built environment (~0.07 s overhead).

## Failure definition

`profile` selects which MetaDrive settings end an episode:

* `reference` (default): settings of `metadrive/examples/drive_in_single_agent_env.py`, the script used by
  the reference theses (leaving the route ends the episode; touching a solid line does not).
* `strict`: `MetaDriveEnv` defaults (touching a solid line already counts as out of road).

`outcome` counts a sidewalk touch as out of road; `outcome_legacy` reproduces the theses' rule, where
MetaDrive's `crash` flag (which includes `crash_sidewalk`) makes it a collision.
