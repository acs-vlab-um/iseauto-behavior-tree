import pytest

from iseauto_sim.generators import GeneratorError, generate


def test_grid_is_cartesian_product_times_seeds():
    jobs = generate({"type": "grid", "seeds": {"start": 10, "count": 3},
                     "params": {"traffic_density": [0.1, 0.2], "passengers": [0, 3, 6]},
                     "fixed": {"map": 5}}, "c1")
    assert len(jobs) == 2 * 3 * 3
    assert {j.seed for j in jobs} == {10, 11, 12}
    assert {(j.traffic_density, j.passengers) for j in jobs} == {(d, p) for d in (0.1, 0.2) for p in (0, 3, 6)}
    assert all(j.map == 5 and j.campaign_id == "c1" for j in jobs)
    assert len({j.job_id for j in jobs}) == len(jobs)


def test_random_is_reproducible_and_in_range():
    gen = {"type": "random", "n": 200, "rng_seed": 7,
           "params": {"traffic_density": {"min": 0.05, "max": 0.3}, "passengers": {"int": [0, 6]},
                      "map": {"choice": [3, "OXCS"]}}}
    a, b = generate(gen, "c"), generate(gen, "c")
    key = lambda js: [(j.seed, j.traffic_density, j.passengers, j.map) for j in js]  # noqa: E731
    assert key(a) == key(b)
    assert all(0.05 <= j.traffic_density <= 0.3 and 0 <= j.passengers <= 6 for j in a)
    assert {j.map for j in a} == {3, "OXCS"}
    assert key(generate({**gen, "rng_seed": 8}, "c")) != key(a)


def test_list_with_repeated_seeds():
    jobs = generate({"type": "list", "jobs": [{"seed": 0, "map": "OXCS"}, {"seed": 0, "map": "CCSS"}],
                     "repeat_seeds": [1, 2], "fixed": {"horizon": 2500}}, "c")
    assert [(j.map, j.seed) for j in jobs] == [("OXCS", 1), ("OXCS", 2), ("CCSS", 1), ("CCSS", 2)]
    assert all(j.horizon == 2500 for j in jobs)


@pytest.mark.parametrize("gen", [
    {"type": "nope"},
    {"type": "grid", "params": {"traffic_density": []}},
    {"type": "grid", "params": {"traffic_density": [2.0]}},  # invalid JobSpec value
    {"type": "grid", "fixed": {"job_id": "x"}},
    {"type": "random", "n": 0},
    {"type": "random", "n": 5, "params": {"traffic_density": {"mean": 1}}},
    {"type": "list", "jobs": []},
    {"type": "grid", "seeds": {"start": 0, "count": 200_000}},
])
def test_rejects_bad_generators(gen):
    with pytest.raises(GeneratorError):
        generate(gen, "c")
