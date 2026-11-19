"""Integration tests: run short episodes in MetaDrive (inside the worker image)."""
import pytest

pytest.importorskip("metadrive")

from iseauto_sim.job import JobSpec  # noqa: E402
from iseauto_sim.runner import EpisodeRunner  # noqa: E402
from iseauto_sim.vehicle import IseAutoVehicle  # noqa: E402


@pytest.fixture(scope="module")
def runner():
    r = EpisodeRunner()
    yield r
    r.close()


def _strip_volatile(result):
    d = result.to_dict()
    for k in ("wall_time_s", "job", "worker"):
        d.pop(k)
    return d


@pytest.mark.parametrize("policy", ["expert", "expert_deterministic", "idm"])
def test_episode_is_reproducible(runner, policy):
    spec = JobSpec(seed=7, horizon=300, traffic_density=0.2, policy=policy)
    first, second = runner.run(spec), runner.run(spec)
    assert first.error is None, first.error
    assert _strip_volatile(first) == _strip_volatile(second)


def test_reproducible_in_a_fresh_environment():
    spec = JobSpec(seed=7, horizon=300, traffic_density=0.2)
    results = []
    for _ in range(2):
        r = EpisodeRunner()
        try:
            results.append(_strip_volatile(r.run(spec)))
        finally:
            r.close()
    assert results[0] == results[1]


def test_policy_seed_changes_stochastic_rollout(runner):
    a = runner.run(JobSpec(seed=7, horizon=300, traffic_density=0.2, policy_seed=1))
    b = runner.run(JobSpec(seed=7, horizon=300, traffic_density=0.2, policy_seed=2))
    assert _strip_volatile(a) != _strip_volatile(b)


def test_result_does_not_depend_on_previous_jobs(runner):
    spec = JobSpec(seed=7, horizon=300, traffic_density=0.2)
    alone = runner.run(spec)
    runner.run(JobSpec(seed=3, horizon=200, traffic_density=0.3, passengers=6))
    after_other = runner.run(spec)
    assert _strip_volatile(alone) == _strip_volatile(after_other)


def test_passengers_change_mass(runner):
    r = runner.run(JobSpec(seed=1, horizon=20, passengers=4))
    assert r.ego_mass_kg == 1250 + 4 * 75  # read back from the Bullet rigid body


def test_passengers_change_dynamics(runner):
    # the extra mass must reach the physics: same scenario and policy noise, different trajectory
    empty = runner.run(JobSpec(seed=7, horizon=300, traffic_density=0.0, passengers=0))
    full = runner.run(JobSpec(seed=7, horizon=300, traffic_density=0.0, passengers=6))
    assert empty.distance_m != full.distance_m


def test_traffic_is_not_iseauto(runner):
    runner.run(JobSpec(seed=5, horizon=200, traffic_density=0.3))
    traffic = runner._env.engine.traffic_manager.spawned_objects.values()
    assert traffic, "expected some traffic with density 0.3"
    assert not any(isinstance(v, IseAutoVehicle) for v in traffic)


def test_telemetry_sampling(runner):
    r = runner.run(JobSpec(seed=3, horizon=40, telemetry_every=10))
    assert [s.step for s in r.telemetry][:4] == [10, 20, 30, 40][: len(r.telemetry)]
    assert r.telemetry[-1].step == r.steps


def test_block_string_map(runner):
    r = runner.run(JobSpec(seed=0, map="SCS", horizon=100))
    assert r.error is None, r.error
