"""Worker command line: run jobs and write one JSON result per line.

    # one job
    python -m iseauto_sim.cli --job '{"seed": 3, "map": "OXCS", "traffic_density": 0.2}'
    # a batch from a JSON-lines file ("-" = stdin)
    python -m iseauto_sim.cli --jobs jobs.jsonl --out results.jsonl
    # quick sweep over seeds with shared parameters
    python -m iseauto_sim.cli --seeds 0:20 --map 4 --traffic 0.14

Results go to --out (default stdout); a summary goes to stderr.
"""
import argparse
import dataclasses
import json
import sys
import time
from collections import Counter
from typing import Iterator, List

from iseauto_sim.job import JobSpec, JobValidationError


def _parse_seeds(text: str) -> range:
    start, _, stop = text.partition(":")
    return range(int(start), int(stop)) if stop else range(int(start), int(start) + 1)


def _iter_jobs(a: argparse.Namespace) -> Iterator[JobSpec]:
    if a.job:
        yield JobSpec.from_dict(json.loads(a.job))
    if a.jobs:
        stream = sys.stdin if a.jobs == "-" else open(a.jobs, encoding="utf-8")
        with stream:
            for n, line in enumerate(stream, 1):
                if line.strip():
                    try:
                        yield JobSpec.from_dict(json.loads(line))
                    except (json.JSONDecodeError, JobValidationError) as e:
                        raise SystemExit(f"{a.jobs}:{n}: {e}")
    if a.seeds:
        for seed in _parse_seeds(a.seeds):
            yield JobSpec.from_dict(dict(
                seed=seed, map=a.map, traffic_density=a.traffic, accident_prob=a.accident_prob,
                passengers=a.passengers, horizon=a.horizon, telemetry_every=a.telemetry_every,
                policy=a.policy, profile=a.profile, campaign_id=a.campaign,
            ))


def main(argv: List[str] = None) -> int:
    p = argparse.ArgumentParser(prog="iseauto_sim.cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    src = p.add_argument_group("job source (at least one)")
    src.add_argument("--job", help="a single job as a JSON object")
    src.add_argument("--jobs", help="JSON-lines file of jobs, '-' for stdin")
    src.add_argument("--seeds", help="seed range START:STOP (STOP excluded) for a quick sweep")
    sweep = p.add_argument_group("parameters for --seeds")
    sweep.add_argument("--map", default="4")
    sweep.add_argument("--traffic", type=float, default=0.14)
    sweep.add_argument("--accident-prob", type=float, default=0.0)
    sweep.add_argument("--passengers", type=int, default=0)
    sweep.add_argument("--horizon", type=int, default=2000)
    sweep.add_argument("--telemetry-every", type=int, default=5)
    sweep.add_argument("--policy", default="expert", choices=("expert", "expert_deterministic"))
    sweep.add_argument("--profile", default="reference", choices=("reference", "strict"))
    p.add_argument("--campaign", help="campaign id for --seeds jobs and for jobs that have none")
    p.add_argument("--out", help="output JSON-lines file (default stdout)")
    p.add_argument("--summary-only", action="store_true", help="print only outcome and key metrics per job")
    p.add_argument("--db", nargs="?", const="", metavar="URL",
                   help="also store every result in PostgreSQL (URL defaults to $DATABASE_URL)")
    a = p.parse_args(argv)
    if not (a.job or a.jobs or a.seeds):
        p.error("give --job, --jobs or --seeds")

    from iseauto_sim.runner import EpisodeRunner  # imports MetaDrive: keep --help fast

    conn = None
    if a.db is not None:
        from iseauto_sim import store
        conn = store.connect(a.db or None)

    out = open(a.out, "w", encoding="utf-8") if a.out else sys.stdout
    runner, counts, t0, n = EpisodeRunner(), Counter(), time.perf_counter(), 0
    try:
        for spec in _iter_jobs(a):
            if a.campaign and not spec.campaign_id:
                spec = dataclasses.replace(spec, campaign_id=a.campaign)
            r = runner.run(spec)
            n += 1
            counts[r.outcome] += 1
            row = r.to_dict()
            if conn is not None:
                store.insert_result(conn, row)
                conn.commit()
            if a.summary_only:
                row = {k: row[k] for k in ("outcome", "outcome_legacy", "steps", "route_completion",
                                            "min_dist_m", "max_decel_mps2", "wall_time_s")}
                row["seed"] = spec.seed
            out.write(json.dumps(row) + "\n")
            out.flush()
            if r.error:
                print(f"[job {spec.job_id}] error:\n{r.error}", file=sys.stderr)
    finally:
        runner.close()
        if conn is not None:
            conn.close()
        if out is not sys.stdout:
            out.close()
    dt = time.perf_counter() - t0
    print(f"{n} jobs in {dt:.1f}s ({n / dt:.2f} jobs/s, {runner.envs_built} env builds): "
          + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())), file=sys.stderr)
    return 1 if counts.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
