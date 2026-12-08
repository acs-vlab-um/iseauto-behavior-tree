"""Unit tests that do not need MetaDrive."""
import pytest

from iseauto_sim import outcome as oc
from iseauto_sim.job import JobSpec, JobValidationError


class TestJobSpec:
    def test_defaults_and_roundtrip(self):
        spec = JobSpec(seed=3)
        again = JobSpec.from_dict(spec.to_dict())
        assert again == spec

    def test_numeric_map_string_becomes_block_count(self):
        assert JobSpec.from_dict({"seed": 0, "map": "4"}).map == 4

    def test_block_string_map(self):
        assert JobSpec.from_dict({"seed": 0, "map": "OXCS"}).map == "OXCS"

    @pytest.mark.parametrize("bad", [
        {"seed": -1},
        {"seed": 10_000},
        {"seed": 0, "map": "OXQ"},
        {"seed": 0, "map": 0},
        {"seed": 0, "map": True},
        {"seed": 0, "traffic_density": 1.5},
        {"seed": 0, "accident_prob": -0.1},
        {"seed": 0, "passengers": 7},
        {"seed": 0, "horizon": 0},
        {"seed": 0, "telemetry_every": -1},
        {"seed": 0, "colour": "red"},
        {"seed": 0, "policy": "human"},
        {"seed": 0, "policy_seed": -1},
        {"seed": 0, "profile": "lenient"},
        {"seed": 0, "num_shuttles": 0},
        {"seed": 0, "num_shuttles": 7},
        {"seed": 0, "num_shuttles": True},
        {},
    ])
    def test_rejects_invalid(self, bad):
        with pytest.raises(JobValidationError):
            JobSpec.from_dict(bad)

    def test_policy_seed_defaults_to_seed(self):
        assert JobSpec(seed=5).effective_policy_seed == 5
        assert JobSpec(seed=5, policy_seed=42).effective_policy_seed == 42


class TestOutcome:
    def test_success_wins(self):
        assert oc.classify({"arrive_dest": True, "crash_vehicle": True}, False) == oc.SUCCESS

    def test_vehicle_crash(self):
        info = {"crash": True, "crash_vehicle": True}
        assert oc.classify(info, False) == oc.COLLISION
        assert oc.classify_legacy(info, False) == oc.COLLISION

    def test_sidewalk_is_out_of_road_but_legacy_calls_it_collision(self):
        info = {"crash": True, "crash_sidewalk": True, "out_of_road": True}
        assert oc.classify(info, False) == oc.OUT_OF_ROAD
        assert oc.classify_legacy(info, False) == oc.COLLISION

    def test_timeout(self):
        assert oc.classify({"max_step": True}, True) == oc.TIMEOUT
        assert oc.classify({}, True) == oc.TIMEOUT

    def test_other(self):
        assert oc.classify({}, False) == oc.OTHER

    def test_final_flags_are_booleans(self):
        flags = oc.final_flags({"crash_object": 1})
        assert flags["crash_object"] is True and flags["arrive_dest"] is False

    def test_active_events(self):
        assert oc.active_events({"crash_vehicle": True, "out_of_road": False}) == ["crash_vehicle"]


def test_fleet_layout_validation():
    assert JobSpec(seed=1).fleet_layout == "convoy"
    assert JobSpec(seed=1, num_shuttles=3, fleet_layout="spread").fleet_layout == "spread"
    with pytest.raises(JobValidationError):
        JobSpec(seed=1, num_shuttles=3, fleet_layout="circle")
    with pytest.raises(JobValidationError):
        JobSpec(seed=1, fleet_layout="spread")  # needs num_shuttles
    assert JobSpec.from_dict({"seed": 1}).fleet_layout == "convoy"  # specs stored before the field existed
