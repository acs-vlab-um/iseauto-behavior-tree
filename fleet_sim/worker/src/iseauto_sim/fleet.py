"""Several iseAuto shuttles in the same scene (``JobSpec.num_shuttles``).

Built on MetaDrive's multi-agent environment (``MultiAgentMetaDrive``), with the
procedural map, traffic and accidents of the single-shuttle campaigns:

* The shuttles start as a convoy on lane 0 of the first road, 10 m apart.
  Shuttle 0 starts at the single-shuttle spawn point (last of the convoy);
  shuttle i starts 10*i m ahead of it. All share the destination of the map.
* ``fleet_layout="spread"``: shuttle 0 starts as above; the others enter from the side
  roads of the map (junction arms, roundabout exits, on-ramps: the roads nothing leads
  into), each towards its own exit, so their paths cross. Entries and exits are chosen
  from the map of the seed with a RNG seeded by the job seed (``spread_layout``).
* Every shuttle is driven by its own instance of the job's policy. A shuttle
  leaves the scene when its episode ends (no respawn); the episode ends when no
  shuttle is left.
* With one shuttle this environment does not reproduce the single-shuttle
  environment step for step (its defaults differ), so a fleet campaign runs its
  control condition with ``num_shuttles=1`` here, not with ``None``.

Reproducibility fix. The expert observes the nearest vehicles: MetaDrive collects
them in a ``set`` and sorts it by distance. When two vehicles are at exactly the
same distance their order is the set's, which follows memory addresses and
changes from process to process. With one shuttle in random traffic exact ties
do not happen; in a convoy they do (e.g. a shuttle between two others), and the
same job gave different episodes. ``_deterministic_lidar`` breaks ties by
position during fleet episodes only, so single-shuttle episodes are unchanged.
"""
from __future__ import annotations

import contextlib
import math
import random
import time
from collections import deque
from typing import Dict, List, Optional

import numpy as np

from iseauto_sim import outcome as oc
from iseauto_sim.job import PROFILES, SCENARIO_POOL, EpisodeEvent, EpisodeResult, JobSpec, ShuttleResult, \
    TelemetrySample
from iseauto_sim.vehicle import ISEAUTO_MODEL, IseAutoVehicle, mass_for_passengers

CONVOY_GAP_M = 10.0
FIRST_SPAWN_M = 5.0  # MetaDrive's default spawn longitude of the single agent


def agent_id(i: int) -> str:
    return f"agent{i}"


def build_env(spec: JobSpec, render: bool = False, agent_configs: Optional[Dict[str, dict]] = None):
    from metadrive.component.pgblock.first_block import FirstPGBlock
    from metadrive.envs.marl_envs.multi_agent_metadrive import MultiAgentMetaDrive
    from iseauto_sim.policy import POLICY_CLASSES
    from iseauto_sim.runner import render_config

    if agent_configs is None:
        lane = (FirstPGBlock.NODE_1, FirstPGBlock.NODE_2, 0)
        agent_configs = {agent_id(i): dict(spawn_lane_index=lane, spawn_longitude=FIRST_SPAWN_M + CONVOY_GAP_M * i)
                         for i in range(spec.num_shuttles)}
    return MultiAgentMetaDrive(dict(
        use_render=render,
        map=spec.map,
        traffic_density=spec.traffic_density,
        accident_prob=spec.accident_prob,
        horizon=spec.horizon,
        start_seed=0,
        num_scenarios=SCENARIO_POOL,
        agent_policy=POLICY_CLASSES[spec.policy],
        num_agents=spec.num_shuttles,
        agent_configs=agent_configs,
        force_seed_spawn_manager=True,
        allow_respawn=False,
        delay_done=0,
        crash_done=True,
        out_of_road_done=True,
        vehicle_config=dict(vehicle_model=ISEAUTO_MODEL, mass=mass_for_passengers(spec.passengers)),
        log_level=50,
        **render_config(render),
        **PROFILES[spec.profile],
    ))


def _reachable(graph, start: str) -> set:
    seen, todo = {start}, deque([start])
    while todo:
        for nxt in graph.get(todo.popleft(), {}):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def spread_layout(graph, num_shuttles: int, seed: int) -> List[dict]:
    """Start road, lane, position and destination of every shuttle for ``fleet_layout="spread"``.

    ``graph`` is the road network of the map (node -> node -> lanes). Entries are the roads nothing
    leads into, except the first road of the map (shuttle 0's) and MetaDrive's decoration roads; exits
    are the dead ends reachable from the entry, except the way back out of the entry itself. Shuttles
    take the entries in a seeded random order (two on the same entry: next lane, then 10 m further) and
    a seeded random exit, preferring exits no other shuttle has.
    """
    from metadrive.component.pgblock.first_block import FirstPGBlock

    rng = random.Random(f"spread:{seed}")  # string seeds are hashed with SHA-512: same on every platform
    incoming = {n for out in graph.values() for n in out}
    entries = sorted(n for n in graph if n not in incoming and n != FirstPGBlock.NODE_1 and "decoration" not in n)
    rng.shuffle(entries)
    layout = [dict(spawn_lane_index=(FirstPGBlock.NODE_1, FirstPGBlock.NODE_2, 0), spawn_longitude=FIRST_SPAWN_M)]
    used: set = set()
    for i in range(1, num_shuttles):
        if not entries:  # map without side roads: convoy positions, own exits
            start, to, lanes, k = FirstPGBlock.NODE_1, FirstPGBlock.NODE_2, 1, i
            pos = dict(spawn_lane_index=(start, to, 0), spawn_longitude=FIRST_SPAWN_M + CONVOY_GAP_M * i)
        else:
            start = entries[(i - 1) % len(entries)]
            to = sorted(graph[start])[0]
            lanes, k = len(graph[start][to]), (i - 1) // len(entries)
            pos = dict(spawn_lane_index=(start, to, k % lanes), spawn_longitude=FIRST_SPAWN_M + CONVOY_GAP_M * (k // lanes))
        exits = sorted(n for n in _reachable(graph, start)
                       if not graph.get(n) and "decoration" not in n and n != start.lstrip("-"))
        if exits:
            free = [n for n in exits if n not in used] or exits
            pos["destination"] = rng.choice(free)
            used.add(pos["destination"])
        layout.append(pos)
    return layout


def _spread_configs(spec: JobSpec) -> Dict[str, dict]:
    """Read the seed's map in a throwaway headless environment, then place the shuttles on it."""
    probe = build_env(spec)
    try:
        probe.reset(seed=spec.seed)
        graph = probe.current_map.road_network.graph
        layout = spread_layout(graph, spec.num_shuttles, spec.seed)
    finally:
        probe.close()
    return {agent_id(i): cfg for i, cfg in enumerate(layout)}


@contextlib.contextmanager
def _deterministic_lidar():
    from metadrive.component.sensors.lidar import Lidar
    from metadrive.component.vehicle.base_vehicle import BaseVehicle

    def sorted_surrounding(detected_objects):
        vehicles = {o for o in detected_objects if isinstance(o, BaseVehicle)}
        return sorted(vehicles, key=lambda v: (float(v.position[0]), float(v.position[1])))

    original = Lidar.__dict__["get_surrounding_vehicles"]
    Lidar.get_surrounding_vehicles = staticmethod(sorted_surrounding)
    try:
        yield
    finally:
        Lidar.get_surrounding_vehicles = original


class _Track:
    """Running statistics of one shuttle."""

    def __init__(self, vehicle) -> None:
        self.vehicle = vehicle
        self.prev_pos = vehicle.position
        self.prev_speed = vehicle.speed
        self.distance = self.speed_sum = self.max_speed = self.max_decel = 0.0
        self.steps = 0
        self.result: ShuttleResult | None = None

    def update(self, dt: float) -> None:
        pos, speed = self.vehicle.position, self.vehicle.speed
        self.distance += math.dist(pos, self.prev_pos)
        self.speed_sum += speed
        self.max_speed = max(self.max_speed, speed)
        self.max_decel = max(self.max_decel, (self.prev_speed - speed) / dt)
        self.prev_pos, self.prev_speed = pos, speed
        self.steps += 1


def run(runner, spec: JobSpec, t_wall: float) -> EpisodeResult:
    """Run a multi-shuttle job. ``runner`` is the EpisodeRunner (owns the environment)."""
    with _deterministic_lidar():
        return _run(runner, spec, t_wall)


def _run(runner, spec: JobSpec, t_wall: float) -> EpisodeResult:
    runner.close()  # one MetaDrive engine per process: the probe of the spread layout needs it free
    configs = _spread_configs(spec) if spec.fleet_layout == "spread" else None
    env = runner._fresh_env(spec, configs)
    env.reset(seed=spec.seed)
    np.random.seed(spec.effective_policy_seed)
    ids = [agent_id(i) for i in range(spec.num_shuttles)]
    agents = dict(env.agents)
    if set(agents) != set(ids) or not all(isinstance(v, IseAutoVehicle) for v in agents.values()):
        raise RuntimeError(f"unexpected agents: { {k: type(v).__name__ for k, v in agents.items()} }")
    mass0 = round(float(agents[ids[0]]._body.getMass()), 1)  # mass seen by the physics engine
    traffic = env.engine.traffic_manager.spawned_objects
    dt = env.config["physics_world_step_size"] * env.config["decision_repeat"]

    tracks = {k: _Track(v) for k, v in agents.items()}
    lead = tracks[ids[0]]
    events, telemetry = [], []
    prev_active = {k: set() for k in ids}  # active events of each shuttle (rising edges are recorded)
    min_dist = math.inf  # closest approach of shuttle 0 (the run row describes shuttle 0)
    max_traffic = len(traffic)
    steps = 0

    while True:
        active = dict(env.agents)
        # positions before the step: used to tell who a shuttle collided with
        before = {k: v.position for k, v in active.items()}
        traffic_before = [v.position for v in traffic.values()]
        # Same call pattern as the single-shuttle runner (the policy is queried again inside step()).
        actions = {k: env.engine.get_policy(v.name).act(v.name) for k, v in active.items()}
        _, _, term, trunc, info = env.step(actions)
        steps += 1
        t = steps * dt
        if runner.on_step:
            runner.on_step(env, steps, t)
        max_traffic = max(max_traffic, len(traffic))

        for k in active:
            tracks[k].update(dt)

        for n, k in enumerate(ids):  # events and telemetry of every shuttle still driving
            if k not in active:
                continue
            v = tracks[k].vehicle
            pos, speed = v.position, v.speed
            step_min = min((math.dist(pos, o.position) for o in traffic.values()), default=None)
            if n == 0 and step_min is not None:
                min_dist = min(min_dist, step_min)
            now_active = set(oc.active_events(info.get(k, {})))
            for kind in sorted(now_active - prev_active[k]):
                events.append(EpisodeEvent(step=steps, t=round(t, 2), kind=kind, x=round(pos[0], 2),
                                           y=round(pos[1], 2), speed_kmh=round(speed * 3.6, 2), shuttle=n))
            prev_active[k] = now_active
            if spec.telemetry_every and (steps % spec.telemetry_every == 0 or term.get(k) or trunc.get(k)):
                telemetry.append(TelemetrySample(
                    step=steps, t=round(t, 2), x=round(pos[0], 3), y=round(pos[1], 3),
                    heading=round(float(v.heading_theta), 4), speed_kmh=round(speed * 3.6, 2),
                    steering=round(float(v.steering), 4), throttle_brake=round(float(v.throttle_brake), 4),
                    min_dist_m=None if step_min is None else round(step_min, 2), shuttle=n,
                ))

        for k in active:
            if not (term.get(k) or trunc.get(k)) or tracks[k].result is not None:
                continue
            i = info.get(k, {})
            crash_with = None
            if i.get("crash_vehicle"):
                d_shuttle = min((math.dist(before[k], p) for o, p in before.items() if o != k), default=math.inf)
                d_traffic = min((math.dist(before[k], p) for p in traffic_before), default=math.inf)
                crash_with = "shuttle" if d_shuttle <= d_traffic else "traffic"
            tr = tracks[k]
            tr.result = ShuttleResult(
                shuttle=ids.index(k), outcome=oc.classify(i, bool(trunc.get(k))),
                outcome_legacy=oc.classify_legacy(i, bool(trunc.get(k))), final_flags=oc.final_flags(i),
                steps=steps, route_completion=round(float(i.get("route_completion", 0.0)), 4),
                distance_m=round(tr.distance, 2), max_speed_kmh=round(tr.max_speed * 3.6, 2),
                mean_speed_kmh=round(tr.speed_sum / max(tr.steps, 1) * 3.6, 2), crash_with=crash_with,
            )

        if term.get("__all__") or trunc.get("__all__") or all(tr.result is not None for tr in tracks.values()):
            break

    if any(tr.result is None for tr in tracks.values()):
        raise RuntimeError("episode ended with shuttles still active")
    r0 = lead.result
    return EpisodeResult(
        job=spec.to_dict(),
        outcome=r0.outcome,
        outcome_legacy=r0.outcome_legacy,
        final_flags=r0.final_flags,
        steps=r0.steps,
        sim_time_s=round(r0.steps * dt, 2),
        wall_time_s=round(time.perf_counter() - t_wall, 3),
        route_completion=r0.route_completion,
        distance_m=r0.distance_m,
        ego_mass_kg=mass0,
        max_speed_kmh=r0.max_speed_kmh,
        mean_speed_kmh=r0.mean_speed_kmh,
        max_decel_mps2=round(lead.max_decel, 2),
        min_dist_m=None if math.isinf(min_dist) else round(min_dist, 2),
        traffic_vehicles=max_traffic,
        events=events,
        telemetry=telemetry,
        worker=runner._info,
        shuttles=[tracks[k].result for k in ids],
    )
