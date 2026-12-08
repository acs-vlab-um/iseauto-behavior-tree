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
    # telemetry and events of every shuttle (worker 0.6.0)
    for s in r.shuttles:
        tel = [p for p in r.telemetry if p.shuttle == s.shuttle]
        assert tel and tel[-1].step == s.steps  # sampled up to the shuttle's own last step
        if s.outcome == "collision":
            assert any(e.shuttle == s.shuttle and e.kind.startswith("crash") for e in r.events)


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


# ----------------------------------------------------------------------------- fleet_layout="spread"

# Road network of a small map: first road ">" -> ">>", a T junction with one side arm "3T1" (both
# directions) and the map's end "4C0_1_"; "decoration" roads are scenery.
GRAPH = {
    ">": {">>": [0, 1]}, ">>": {"3T0_0_": [0]}, "3T0_0_": {"3T1_0_": [0], "4C0_0_": [0]},
    "3T1_0_": {"3T1_1_": [0, 1]}, "-3T1_1_": {"-3T1_0_": [0, 1]}, "-3T1_0_": {"4C0_0_": [0], "->>": [0]},
    "4C0_0_": {"4C0_1_": [0]}, "->>": {"->": [0]}, "decoration": {"decoration_": [0]},
}


def test_spread_layout_uses_side_entries_and_own_exits():
    from iseauto_sim.fleet import spread_layout

    layout = spread_layout(GRAPH, 4, seed=7)
    assert layout[0] == {"spawn_lane_index": (">", ">>", 0), "spawn_longitude": 5.0}  # as in the convoy
    assert [c["spawn_lane_index"] for c in layout[1:]] == [("-3T1_1_", "-3T1_0_", 0), ("-3T1_1_", "-3T1_0_", 1),
                                                           ("-3T1_1_", "-3T1_0_", 0)]  # one entry: lanes, then further
    assert [c["spawn_longitude"] for c in layout[1:]] == [5.0, 5.0, 15.0]
    for c in layout[1:]:
        assert c["destination"] in ("4C0_1_", "->")  # reachable, not back out of the entry, not scenery
    assert {layout[1]["destination"], layout[2]["destination"]} == {"4C0_1_", "->"}  # different exits first
    assert spread_layout(GRAPH, 4, seed=7) == layout  # seeded


def test_spread_layout_without_side_roads_falls_back_to_convoy_positions():
    from iseauto_sim.fleet import spread_layout

    graph = {">": {">>": [0]}, ">>": {"1S0_0_": [0]}, "1S0_0_": {"1S0_1_": [0]}}
    layout = spread_layout(graph, 3, seed=1)
    assert [c["spawn_longitude"] for c in layout] == [5.0, 15.0, 25.0]


def test_spread_episode_is_reproducible(runner):
    # one MetaDrive engine per process: reuse the module's runner (it closes its environment
    # before the throwaway one that reads the map)
    spec = dict(seed=12, map=5, horizon=300, num_shuttles=3, fleet_layout="spread", telemetry_every=0)
    a, b = runner.run(JobSpec(**spec)), runner.run(JobSpec(**spec))
    assert a.error is None, a.error
    assert [(s.outcome, s.steps, s.distance_m) for s in a.shuttles] ==            [(s.outcome, s.steps, s.distance_m) for s in b.shuttles]
