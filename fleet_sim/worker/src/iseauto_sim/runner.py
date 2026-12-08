"""Run one ``JobSpec`` in MetaDrive and collect outcome, events and telemetry.

Every job gets a freshly built environment. Reusing one environment with
``reset(seed)`` is *not* reproducible in MetaDrive 0.4.3: state survives across
resets, so the same job gives slightly different trajectories depending on what
ran before it in that process. A fresh environment always gives the same
episode, and rebuilding costs ~0.07 s per job, negligible next to an episode.
This also makes a job's result independent of which worker ran it.
"""
from __future__ import annotations

import math
import platform
import socket
import time
import traceback

import numpy as np

from iseauto_sim import outcome as oc
from iseauto_sim.job import PROFILES, SCENARIO_POOL, EpisodeEvent, EpisodeResult, JobSpec, TelemetrySample
from iseauto_sim.vehicle import ISEAUTO_MODEL, IseAutoVehicle, mass_for_passengers, register

register()  # make vehicle_model="iseauto" available to MetaDrive

WORKER_VERSION = "0.6.0"  # 0.3.0: multi-shuttle jobs; 0.5.0: fleet_layout "spread"; 0.6.0: series of every shuttle


def _worker_info() -> dict:
    from metadrive.version import VERSION as MD_VERSION

    return {
        "host": socket.gethostname(),
        "worker_version": WORKER_VERSION,
        "metadrive_version": MD_VERSION,
        "python": platform.python_version(),
    }


def render_config(render: bool) -> dict:
    """Window settings for the 3D replay (display only, the physics is the same)."""
    return dict(window_size=(1100, 680)) if render else {}


class EpisodeRunner:
    """Runs jobs headless. ``render=True`` opens MetaDrive's 3D window (see ``iseauto_sim.replay``) and
    ``on_step(env, step, t)`` is called after every env step; neither changes the simulated episode."""

    def __init__(self, render: bool = False, on_step=None) -> None:
        self.render, self.on_step = render, on_step
        self._env = None
        self._info = _worker_info()
        self.envs_built = 0

    # ------------------------------------------------------------------ env
    def _build_env(self, spec: JobSpec, agent_configs=None):
        if spec.num_shuttles is not None:
            from iseauto_sim import fleet
            return fleet.build_env(spec, self.render, agent_configs)
        from metadrive.envs.metadrive_env import MetaDriveEnv
        from iseauto_sim.policy import POLICY_CLASSES

        return MetaDriveEnv(dict(
            use_render=self.render,
            map=spec.map,
            traffic_density=spec.traffic_density,
            accident_prob=spec.accident_prob,
            horizon=spec.horizon,
            start_seed=0,
            num_scenarios=SCENARIO_POOL,
            agent_policy=POLICY_CLASSES[spec.policy],
            vehicle_config=dict(vehicle_model=ISEAUTO_MODEL, mass=mass_for_passengers(spec.passengers)),
            log_level=50,
            **render_config(self.render),
            **PROFILES[spec.profile],
        ))

    def _fresh_env(self, spec: JobSpec, agent_configs=None):
        self.close()
        self._env = self._build_env(spec, agent_configs)
        self.envs_built += 1
        return self._env

    def close(self) -> None:
        if self._env is not None:
            try:
                self._env.close()
            finally:
                self._env = None

    # -------------------------------------------------------------- episode
    def run(self, spec: JobSpec) -> EpisodeResult:
        t_wall = time.perf_counter()
        try:
            return self._run(spec, t_wall)
        except Exception:  # an episode must never take the worker down
            self.close()  # engine state is unknown: rebuild on the next job
            return EpisodeResult(
                job=spec.to_dict(), outcome=oc.ERROR, outcome_legacy=oc.ERROR, final_flags={},
                steps=0, sim_time_s=0.0, wall_time_s=round(time.perf_counter() - t_wall, 3),
                route_completion=0.0, distance_m=0.0, ego_mass_kg=mass_for_passengers(spec.passengers),
                max_speed_kmh=0.0, mean_speed_kmh=0.0, max_decel_mps2=0.0, min_dist_m=None,
                traffic_vehicles=0, worker=self._info, error=traceback.format_exc(),
            )

    def _run(self, spec: JobSpec, t_wall: float) -> EpisodeResult:
        if spec.num_shuttles is not None:
            from iseauto_sim import fleet
            return fleet.run(self, spec, t_wall)
        env = self._fresh_env(spec)
        env.reset(seed=spec.seed)
        # The expert's action noise uses numpy's global RNG: seed it so the episode is reproducible.
        np.random.seed(spec.effective_policy_seed)
        ego = env.agent
        if not isinstance(ego, IseAutoVehicle):
            raise RuntimeError(f"ego vehicle is {type(ego).__name__}, expected IseAutoVehicle")
        policy = env.engine.get_policy(ego.name)
        traffic = env.engine.traffic_manager.spawned_objects
        dt = env.config["physics_world_step_size"] * env.config["decision_repeat"]

        events, telemetry = [], []
        prev_active: set = set()
        prev_pos = ego.position
        prev_speed = ego.speed  # m/s
        distance = speed_sum = max_speed = max_decel = 0.0
        min_dist = math.inf
        max_traffic = len(traffic)
        steps, info, terminated, truncated = 0, {}, False, False

        while not (terminated or truncated):
            # MetaDrive calls the agent policy again inside env.step() and applies that action, so the
            # stochastic expert draws its noise twice per step. Harmless (draws are i.i.d.), but part of
            # the episode definition: changing this call changes every stored episode.
            _, _, terminated, truncated, info = env.step(policy.act(ego.name))
            steps += 1
            t = steps * dt
            if self.on_step:
                self.on_step(env, steps, t)
            pos, speed = ego.position, ego.speed

            distance += math.dist(pos, prev_pos)
            speed_sum += speed
            max_speed = max(max_speed, speed)
            max_decel = max(max_decel, (prev_speed - speed) / dt)
            prev_pos, prev_speed = pos, speed

            max_traffic = max(max_traffic, len(traffic))
            step_min = min((math.dist(pos, v.position) for v in traffic.values()), default=None)
            if step_min is not None:
                min_dist = min(min_dist, step_min)

            active = set(oc.active_events(info))
            for kind in sorted(active - prev_active):  # rising edges only
                events.append(EpisodeEvent(step=steps, t=round(t, 2), kind=kind,
                                           x=round(pos[0], 2), y=round(pos[1], 2),
                                           speed_kmh=round(speed * 3.6, 2)))
            prev_active = active

            if spec.telemetry_every and (steps % spec.telemetry_every == 0 or terminated or truncated):
                telemetry.append(TelemetrySample(
                    step=steps, t=round(t, 2), x=round(pos[0], 3), y=round(pos[1], 3),
                    heading=round(float(ego.heading_theta), 4), speed_kmh=round(speed * 3.6, 2),
                    steering=round(float(ego.steering), 4), throttle_brake=round(float(ego.throttle_brake), 4),
                    min_dist_m=None if step_min is None else round(step_min, 2),
                ))

        return EpisodeResult(
            job=spec.to_dict(),
            outcome=oc.classify(info, truncated),
            outcome_legacy=oc.classify_legacy(info, truncated),
            final_flags=oc.final_flags(info),
            steps=steps,
            sim_time_s=round(steps * dt, 2),
            wall_time_s=round(time.perf_counter() - t_wall, 3),
            route_completion=round(float(info.get("route_completion", 0.0)), 4),
            distance_m=round(distance, 2),
            ego_mass_kg=round(float(ego._body.getMass()), 1),  # mass seen by the physics engine
            max_speed_kmh=round(max_speed * 3.6, 2),
            mean_speed_kmh=round(speed_sum / max(steps, 1) * 3.6, 2),
            max_decel_mps2=round(max_decel, 2),
            min_dist_m=None if math.isinf(min_dist) else round(min_dist, 2),
            traffic_vehicles=max_traffic,
            events=events,
            telemetry=telemetry,
            worker=self._info,
        )
