"""Turn a campaign description into a list of validated ``JobSpec``.

Three generator types (the JSON stored in ``campaigns.generator``):

grid   – every combination of the listed values, for every seed::

    {"type": "grid", "seeds": {"start": 0, "count": 50},
     "params": {"traffic_density": [0.1, 0.2, 0.3], "passengers": [0, 6]},
     "fixed": {"map": 5}}

random – ``n`` jobs with parameters sampled from ranges (reproducible via ``rng_seed``)::

    {"type": "random", "n": 500, "rng_seed": 1,
     "params": {"traffic_density": {"min": 0.05, "max": 0.3},
                "passengers": {"int": [0, 6]},
                "map": {"choice": [3, 4, "OXCS"]}},
     "fixed": {"horizon": 2500}}

   The scenario seed is drawn from the pool unless ``params`` or ``fixed`` give one.

list   – explicit jobs (e.g. scenarios proposed by an LLM)::

    {"type": "list", "jobs": [{"seed": 3, "map": "OXCS", "traffic_density": 0.25}, ...],
     "fixed": {"horizon": 2500}, "repeat_seeds": {"start": 0, "count": 50}}

   ``repeat_seeds`` runs every listed job once per seed (the job's own seed is replaced).

``seeds`` may also be an explicit list. Every generated job gets the campaign id.
"""
import itertools
import random
from typing import Any, Dict, List

from iseauto_sim.job import SCENARIO_POOL, JobSpec, JobValidationError

MAX_JOBS = 100_000
CAMPAIGN_FIELDS_FORBIDDEN = {"job_id", "campaign_id"}


class GeneratorError(ValueError):
    pass


def _seeds(spec: Any) -> List[int]:
    if isinstance(spec, list):
        return [int(s) for s in spec]
    if isinstance(spec, dict) and set(spec) <= {"start", "count"} and "count" in spec:
        start = int(spec.get("start", 0))
        return list(range(start, start + int(spec["count"])))
    raise GeneratorError(f"seeds must be a list or {{'start': int, 'count': int}}, got {spec!r}")


def _check_fields(d: Dict[str, Any], where: str) -> None:
    bad = CAMPAIGN_FIELDS_FORBIDDEN & set(d)
    if bad:
        raise GeneratorError(f"{where} may not set {sorted(bad)} (assigned automatically)")


def _sample(rng: random.Random, name: str, dist: Any) -> Any:
    if isinstance(dist, dict) and set(dist) == {"min", "max"}:
        return round(rng.uniform(float(dist["min"]), float(dist["max"])), 4)
    if isinstance(dist, dict) and set(dist) == {"int"}:
        lo, hi = dist["int"]
        return rng.randint(int(lo), int(hi))
    if isinstance(dist, dict) and set(dist) == {"choice"} and dist["choice"]:
        return rng.choice(list(dist["choice"]))
    if isinstance(dist, (int, float, str)):
        return dist
    raise GeneratorError(f"params.{name}: use {{'min','max'}}, {{'int': [lo, hi]}}, {{'choice': [...]}} "
                         f"or a constant, got {dist!r}")


def _raw_jobs(gen: Dict[str, Any]) -> List[Dict[str, Any]]:
    kind = gen.get("type")
    fixed = dict(gen.get("fixed") or {})
    _check_fields(fixed, "fixed")

    if kind == "grid":
        params = gen.get("params") or {}
        _check_fields(params, "params")
        for name, values in params.items():
            if not isinstance(values, list) or not values:
                raise GeneratorError(f"params.{name} must be a non-empty list")
        names = list(params)
        seeds = _seeds(gen.get("seeds", {"start": 0, "count": 1}))
        combos = list(itertools.product(*(params[n] for n in names)))
        _check_size(len(combos) * len(seeds))
        return [{**fixed, **dict(zip(names, combo)), "seed": s} for combo in combos for s in seeds]

    if kind == "random":
        n = int(gen.get("n", 0))
        _check_size(n)
        if n < 1:
            raise GeneratorError("random generator needs n >= 1")
        params = gen.get("params") or {}
        _check_fields(params, "params")
        rng = random.Random(gen.get("rng_seed", 0))
        jobs = []
        for _ in range(n):
            job = dict(fixed)
            for name in sorted(params):  # sorted: same rng_seed -> same jobs regardless of key order
                job[name] = _sample(rng, name, params[name])
            if "seed" not in job:
                job["seed"] = rng.randrange(SCENARIO_POOL)
            jobs.append(job)
        return jobs

    if kind == "list":
        listed = gen.get("jobs")
        if not isinstance(listed, list) or not listed:
            raise GeneratorError("list generator needs a non-empty 'jobs' list")
        for i, job in enumerate(listed):
            _check_fields(job, f"jobs[{i}]")
        if "repeat_seeds" in gen:
            seeds = _seeds(gen["repeat_seeds"])
            _check_size(len(listed) * len(seeds))
            return [{**fixed, **job, "seed": s} for job in listed for s in seeds]
        _check_size(len(listed))
        return [{**fixed, **job} for job in listed]

    raise GeneratorError(f"unknown generator type {kind!r} (grid, random, list)")


def _check_size(n: int) -> None:
    if n > MAX_JOBS:
        raise GeneratorError(f"campaign would create {n} jobs, the limit is {MAX_JOBS}")


def generate(gen: Dict[str, Any], campaign_id: str) -> List[JobSpec]:
    """Expand ``gen`` into validated jobs; raises GeneratorError with the first offending job."""
    if not isinstance(gen, dict):
        raise GeneratorError("generator must be a JSON object")
    specs = []
    for i, raw in enumerate(_raw_jobs(gen)):
        try:
            specs.append(JobSpec.from_dict({**raw, "campaign_id": campaign_id}))
        except JobValidationError as e:
            raise GeneratorError(f"job {i} ({raw}): {e}") from e
    return specs
