"""Data contracts between the orchestrator and a simulation worker.

A ``JobSpec`` fully describes one episode: the same spec always yields the same
episode (MetaDrive is deterministic for a given seed and config). An
``EpisodeResult`` is what the worker sends back. Both are plain JSON-friendly
dataclasses and do not import MetaDrive, so they can be shared with the
orchestrator.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional, Union

MAP_BLOCKS = "SCXTOR"  # Straight, Curve, X-intersection, T-intersection, rOundabout, Ramp
_MAP_RE = re.compile(rf"^[{MAP_BLOCKS}]+$")

# Seeds are drawn from a fixed pool so that seed N always means the same map/traffic layout.
SCENARIO_POOL = 10_000

POLICIES = ("expert", "expert_deterministic", "idm")

MAX_SHUTTLES = 6  # convoy on the first road of the map, 10 m apart (see fleet.py)
# How the shuttles of a fleet job are placed (num_shuttles set): "convoy" = all on the first road,
# 10 m apart, towards the map's destination; "spread" = shuttle 0 as in the convoy, the others enter
# from the side roads of junctions, roundabouts and ramps, each towards its own exit (see fleet.py).
FLEET_LAYOUTS = ("convoy", "spread")

# Environment profiles: which MetaDrive settings decide when an episode fails.
#  "reference": the settings of metadrive/examples/drive_in_single_agent_env.py, the script in the
#               supervisor's instructions and used by the reference theses (leaving the planned route
#               ends the episode; touching a solid lane line does not; random lane width/count).
#  "strict":    MetaDriveEnv defaults (touching a solid lane line already counts as out of road).
PROFILES = {
    "reference": dict(on_continuous_line_done=False, out_of_route_done=True,
                      random_lane_width=True, random_lane_num=True),
    "strict": dict(on_continuous_line_done=True, out_of_route_done=False,
                   random_lane_width=False, random_lane_num=False),
}


class JobValidationError(ValueError):
    pass


@dataclass(frozen=True)
class JobSpec:
    seed: int
    map: Union[int, str] = 4  # number of random blocks, or a block string such as "OXCS"
    traffic_density: float = 0.14
    accident_prob: float = 0.0
    passengers: int = 0
    horizon: int = 2000
    telemetry_every: int = 5  # sample ego state every N env steps (0 = no time series)
    # "expert": MetaDrive Expert Policy as used in the reference theses (Gaussian action noise);
    # "expert_deterministic": same network, mean action only.
    # "idm": MetaDrive's rule-based IDM driver (non-learned baseline).
    policy: str = "expert"
    # Seed of the policy's action noise; None = use ``seed``. Varying it repeats the same
    # scenario with different stochastic rollouts.
    policy_seed: Optional[int] = None
    profile: str = "reference"  # see PROFILES
    # None: the single-shuttle environment used by all stress-test campaigns.
    # 1..MAX_SHUTTLES: that many shuttles share the scene, in MetaDrive's multi-agent environment
    # (1 is the control condition of a fleet campaign: same environment, no other shuttle). See fleet.py.
    num_shuttles: Optional[int] = None
    fleet_layout: str = "convoy"  # see FLEET_LAYOUTS
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    campaign_id: Optional[str] = None

    def __post_init__(self) -> None:
        if not 0 <= self.seed < SCENARIO_POOL:
            raise JobValidationError(f"seed must be in [0, {SCENARIO_POOL}), got {self.seed}")
        if isinstance(self.map, bool) or not isinstance(self.map, (int, str)):
            raise JobValidationError(f"map must be an int or a block string, got {self.map!r}")
        if isinstance(self.map, int) and not 1 <= self.map <= 20:
            raise JobValidationError(f"map block count must be in [1, 20], got {self.map}")
        if isinstance(self.map, str) and not _MAP_RE.match(self.map):
            raise JobValidationError(f"map string may only contain {MAP_BLOCKS}, got {self.map!r}")
        if not 0.0 <= self.traffic_density <= 1.0:
            raise JobValidationError(f"traffic_density must be in [0, 1], got {self.traffic_density}")
        if not 0.0 <= self.accident_prob <= 1.0:
            raise JobValidationError(f"accident_prob must be in [0, 1], got {self.accident_prob}")
        if not 0 <= self.passengers <= 6:
            raise JobValidationError(f"passengers must be in [0, 6], got {self.passengers}")
        if self.horizon < 1:
            raise JobValidationError(f"horizon must be positive, got {self.horizon}")
        if self.telemetry_every < 0:
            raise JobValidationError(f"telemetry_every must be >= 0, got {self.telemetry_every}")
        if self.policy not in POLICIES:
            raise JobValidationError(f"policy must be one of {POLICIES}, got {self.policy!r}")
        if self.policy_seed is not None and not 0 <= self.policy_seed < 2**32:
            raise JobValidationError(f"policy_seed must be in [0, 2**32), got {self.policy_seed}")
        if self.num_shuttles is not None and (isinstance(self.num_shuttles, bool)
                                              or not 1 <= self.num_shuttles <= MAX_SHUTTLES):
            raise JobValidationError(f"num_shuttles must be None or in [1, {MAX_SHUTTLES}], got {self.num_shuttles!r}")
        if self.fleet_layout not in FLEET_LAYOUTS:
            raise JobValidationError(f"fleet_layout must be one of {FLEET_LAYOUTS}, got {self.fleet_layout!r}")
        if self.fleet_layout != "convoy" and self.num_shuttles is None:
            raise JobValidationError("fleet_layout needs num_shuttles")
        if self.profile not in PROFILES:
            raise JobValidationError(f"profile must be one of {tuple(PROFILES)}, got {self.profile!r}")

    @property
    def effective_policy_seed(self) -> int:
        return self.seed if self.policy_seed is None else self.policy_seed

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "JobSpec":
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise JobValidationError(f"unknown job fields: {sorted(unknown)}")
        data = dict(data)
        # "4" from JSON/CLI means a block count, not a map string.
        if isinstance(data.get("map"), str) and data["map"].isdigit():
            data["map"] = int(data["map"])
        try:
            return cls(**data)
        except TypeError as e:  # missing required field
            raise JobValidationError(str(e)) from e

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TelemetrySample:
    step: int
    t: float  # simulated seconds since episode start
    x: float
    y: float
    heading: float  # rad
    speed_kmh: float
    steering: float  # normalised [-1, 1]
    throttle_brake: float  # normalised [-1, 1], negative = braking
    min_dist_m: Optional[float]  # centre-to-centre distance to the nearest traffic vehicle
    shuttle: int = 0  # multi-shuttle runs: which shuttle


@dataclass
class EpisodeEvent:
    step: int
    t: float
    kind: str  # e.g. crash_vehicle, crash_object, out_of_road
    x: float
    y: float
    speed_kmh: float
    shuttle: int = 0  # multi-shuttle runs: which shuttle


@dataclass
class ShuttleResult:
    """Outcome of one shuttle of a multi-shuttle episode."""
    shuttle: int  # 0 = starts at the single-shuttle spawn point (last of the convoy)
    outcome: str
    outcome_legacy: str
    final_flags: Dict[str, bool]
    steps: int  # step at which this shuttle's episode ended
    route_completion: float
    distance_m: float
    max_speed_kmh: float
    mean_speed_kmh: float
    crash_with: Optional[str] = None  # collisions with a vehicle: "shuttle" or "traffic" (nearest at impact)


@dataclass
class EpisodeResult:
    job: Dict[str, Any]
    outcome: str  # success | collision | out_of_road | timeout | other | error
    outcome_legacy: str  # same episode classified with the reference theses' rule
    final_flags: Dict[str, bool]
    steps: int
    sim_time_s: float
    wall_time_s: float
    route_completion: float
    distance_m: float
    ego_mass_kg: float
    max_speed_kmh: float
    mean_speed_kmh: float
    max_decel_mps2: float  # strongest deceleration between consecutive env steps
    min_dist_m: Optional[float]  # closest approach to any traffic vehicle during the episode
    traffic_vehicles: int
    events: List[EpisodeEvent] = field(default_factory=list)
    telemetry: List[TelemetrySample] = field(default_factory=list)
    worker: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    # Multi-shuttle episodes only: one entry per shuttle. The fields above then describe shuttle 0.
    shuttles: List[ShuttleResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
