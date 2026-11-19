"""Load result JSON-lines files (from ``iseauto_sim.cli --out``) into PostgreSQL.

    python -m iseauto_sim.load results/phase1_reference.jsonl --campaign phase1-reference
    # files written before a JobSpec field existed: say what value was actually used
    python -m iseauto_sim.load results/phase1_sample.jsonl --campaign phase1-strict --fill profile=strict

Every job is re-validated through ``JobSpec``; a file is loaded in one
transaction, so a bad line leaves nothing half-imported.
"""
import argparse
import json
import sys

from iseauto_sim import store
from iseauto_sim.job import JobSpec, JobValidationError

# Fields that change the simulated episode (ids and telemetry sampling excluded).
REQUIRED_FIELDS = {"seed", "map", "traffic_density", "accident_prob", "passengers", "horizon",
                   "policy", "profile"}


def _parse_fill(items):
    fill = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise SystemExit(f"--fill expects KEY=VALUE, got {item!r}")
        try:
            fill[key] = json.loads(value)
        except json.JSONDecodeError:
            fill[key] = value  # bare string, e.g. profile=strict
    return fill


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="iseauto_sim.load", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+")
    p.add_argument("--campaign", help="campaign id for results that have none")
    p.add_argument("--fill", action="append", metavar="KEY=VALUE",
                   help="value for a JobSpec field missing from old files (repeatable)")
    p.add_argument("--db", help="database URL (default: $DATABASE_URL)")
    a = p.parse_args(argv)
    fill = _parse_fill(a.fill)

    total = 0
    with store.connect(a.db) as conn:
        for path in a.files:
            n = 0
            with open(path, encoding="utf-8") as f:
                for lineno, line in enumerate(f, 1):
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    # A missing field must be stated with --fill: silently using today's default
                    # could mislabel how the episode was actually run.
                    missing = sorted(REQUIRED_FIELDS - set(row["job"]) - set(fill))
                    if missing:
                        conn.rollback()
                        print(f"{path}:{lineno}: job lacks {missing}; pass --fill FIELD=VALUE with the value "
                              f"that was used (nothing loaded from this file)", file=sys.stderr)
                        return 1
                    job = {**fill, **row["job"]}
                    if a.campaign and not job.get("campaign_id"):
                        job["campaign_id"] = a.campaign
                    try:
                        row["job"] = JobSpec.from_dict(job).to_dict()
                    except JobValidationError as e:
                        conn.rollback()
                        print(f"{path}:{lineno}: {e} (nothing loaded from this file)", file=sys.stderr)
                        return 1
                    store.insert_result(conn, row)
                    n += 1
            conn.commit()
            print(f"{path}: loaded {n} results", file=sys.stderr)
            total += n
    print(f"total: {total}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
