"""Scalability benchmark: run the same campaign with 1..N workers and measure speed-up.

Uses only the Python standard library, docker compose and the orchestrator API, so it runs
on the host. The stack (db + orchestrator) must be up: ``docker compose up -d db orchestrator``.

    python bench/scaling.py --workers 1 2 4 8 12 --jobs 60 --reps 3

For every (workers, repetition):
  1. scale workers to 0, create a campaign with the *same* jobs (same seeds and parameters),
  2. scale workers to N, wait until the campaign is finished, sampling `docker stats` meanwhile,
  3. read the per-episode results back from the API and compute the metrics below.

Metrics (episode start = result time - episode wall time):
  makespan_s       first episode start -> last result stored (container start-up excluded)
  episodes_per_min jobs / makespan
  sim_steps_per_s  simulated env steps / makespan (robust to episodes of different length)
  speedup          makespan(1 worker, same repetition) / makespan(N)
  efficiency       speedup / N
  busy_pct         sum of episode wall times / (N * makespan): time workers spent simulating
  mean_episode_s   mean wall time of one episode (grows when workers compete for CPU)
  cpu_pct          mean total CPU of the worker containers (100 = one core)
  deterministic    every job reproduced the outcome and step count of the 1-worker run
"""
import argparse
import csv
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

API = os.environ.get("ORCHESTRATOR_URL", "http://localhost:8000")
COMPOSE = ["docker", "compose"]


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path} -> {e.code}: {e.read().decode()}")


def scale(n):
    subprocess.run(COMPOSE + ["up", "-d", "--no-recreate", "--scale", f"worker={n}", "worker"],
                   check=True, capture_output=True)


def wait_idle_queue():
    while True:
        q = api("GET", "/queue")
        if q["queued"] == 0 and q["running"] == 0:
            return
        time.sleep(2)


class CpuSampler(threading.Thread):
    """Samples total CPU% of worker containers with `docker stats` until stopped."""

    def __init__(self):
        super().__init__(daemon=True)
        self.samples, self._stop = [], threading.Event()

    def run(self):
        while not self._stop.is_set():
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"],
                                 capture_output=True, text=True).stdout
            total = sum(float(line.split()[1].rstrip("%")) for line in out.splitlines()
                        if "-worker-" in line and line.split()[1].rstrip("%").replace(".", "", 1).isdigit())
            if total > 0:
                self.samples.append(total)
            self._stop.wait(5)

    def stop(self):
        self._stop.set()
        self.join()


def ts(s):
    return datetime.fromisoformat(s).timestamp()


def run_level(n, rep, args, tag):
    scale(0)
    wait_idle_queue()
    cid = f"{tag}-w{n:02d}-r{rep}"
    gen = {"type": "grid", "seeds": {"start": args.seed_start, "count": args.jobs},
           "fixed": {"map": args.map, "traffic_density": args.traffic, "telemetry_every": 5}}
    api("POST", "/campaigns", {"id": cid, "name": f"scaling {n} workers rep {rep}", "generator": gen})

    sampler = CpuSampler()
    t0 = time.time()
    scale(n)
    sampler.start()
    while True:
        c = api("GET", f"/campaigns/{cid}")
        if c["jobs"]["queued"] == 0 and c["jobs"]["running"] == 0:
            break
        time.sleep(3)
    wall_incl_startup = time.time() - t0
    sampler.stop()
    scale(0)

    rows = api("GET", f"/campaigns/{cid}/results?limit=10000")
    if len(rows) != args.jobs:
        raise SystemExit(f"{cid}: expected {args.jobs} results, got {len(rows)}")
    starts = [ts(r["created_at"]) - r["wall_time_s"] for r in rows]
    ends = [ts(r["created_at"]) for r in rows]
    makespan = max(ends) - min(starts)
    wall = [r["wall_time_s"] for r in rows]
    return cid, rows, {
        "workers": n, "rep": rep, "campaign": cid, "jobs": len(rows),
        "makespan_s": round(makespan, 1),
        "wall_incl_startup_s": round(wall_incl_startup, 1),
        "episodes_per_min": round(len(rows) / makespan * 60, 2),
        "sim_steps_per_s": round(sum(r["steps"] for r in rows) / makespan, 1),
        "busy_pct": round(100 * sum(wall) / (n * makespan), 1),
        "mean_episode_s": round(statistics.mean(wall), 2),
        "workers_used": len({r["worker_host"] for r in rows}),
        "cpu_pct": round(statistics.mean(sampler.samples), 0) if sampler.samples else None,
        "errors": sum(r["outcome"] == "error" for r in rows),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--workers", type=int, nargs="+", default=[1, 2, 3, 4, 6, 8, 10, 12])
    p.add_argument("--jobs", type=int, default=60)
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--map", default=4)
    p.add_argument("--traffic", type=float, default=0.14)
    p.add_argument("--seed-start", type=int, default=0)
    p.add_argument("--out", default="results/bench")
    p.add_argument("--tag", default=datetime.now().strftime("bench-%Y%m%d-%H%M"))
    a = p.parse_args()
    if 1 not in a.workers:
        a.workers = [1] + a.workers  # speed-up needs the 1-worker baseline
    os.makedirs(a.out, exist_ok=True)
    csv_path = os.path.join(a.out, f"{a.tag}.csv")

    api("GET", "/health")
    print(f"benchmark {a.tag}: workers={a.workers} jobs={a.jobs} reps={a.reps} -> {csv_path}", flush=True)
    fields = None
    with open(csv_path, "w", newline="") as f:
        for rep in range(1, a.reps + 1):
            baseline, reference = None, None
            for n in a.workers:
                cid, rows, m = run_level(n, rep, a, a.tag)
                signature = {r["seed"]: (r["outcome"], r["steps"]) for r in rows}
                if reference is None:
                    reference = signature
                m["deterministic"] = signature == reference
                baseline = baseline or m["makespan_s"]
                m["speedup"] = round(baseline / m["makespan_s"], 2)
                m["efficiency"] = round(m["speedup"] / n, 2)
                if fields is None:
                    fields = list(m)
                    w = csv.DictWriter(f, fieldnames=fields)
                    w.writeheader()
                w.writerow(m)
                f.flush()
                print(json.dumps(m), flush=True)
    print(f"done: {csv_path}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
