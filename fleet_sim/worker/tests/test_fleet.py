"""Multi-shuttle episodes (fleet.py), inside the worker image."""
import pytest

pytest.importorskip("metadrive")

from iseauto_sim.job import JobSpec  # noqa: E402
from iseauto_sim.runner import EpisodeRunner  # noqa: E402

from test_runner import _strip_volatile  # noqa: E402


@pytest.fixture(scope="module")
def runner():
    r = EpisodeRunner()
    yield r
    r.close()


def test_every_shuttle_gets_a_result(runner):
    r = runner.run(JobSpec(seed=11, map=3, horizon=400, num_shuttles=3, passengers=4))
    assert r.error is None, r.error
    assert [s.shuttle for s in r.shuttles] == [0, 1, 2]
    assert r.outcome == r.shuttles[0].outcome and r.steps == r.shuttles[0].steps
    assert r.ego_mass_kg == pytest.approx(1250 + 4 * 75, abs=1)
    for s in r.shuttles:
        assert s.crash_with in (None, "shuttle", "traffic")
        assert (s.crash_with is not None) == bool(s.final_flags["crash_vehicle"])


def test_fleet_episode_is_reproducible_in_fresh_runners():
    # Shuttle 1 is equidistant from shuttles 0 and 2 at the start: without the tie-break in
    # fleet._deterministic_lidar this depends on memory layout.
    spec = JobSpec(seed=10, map=3, horizon=300, num_shuttles=3)
    results = []
    for _ in range(2):
        r = EpisodeRunner()
        try:
            results.append(_strip_volatile(r.run(spec)))
        finally:
            r.close()
    assert results[0] == results[1]


def test_single_shuttle_episode_unchanged_after_fleet_episode(runner):
    spec = JobSpec(seed=7, horizon=300, traffic_density=0.2)
    before = runner.run(spec)
    runner.run(JobSpec(seed=10, map=3, horizon=100, num_shuttles=3))
    after = runner.run(spec)
    assert not after.shuttles
    assert _strip_volatile(before) == _strip_volatile(after)
