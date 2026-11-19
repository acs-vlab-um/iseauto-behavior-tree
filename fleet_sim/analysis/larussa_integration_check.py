"""Does the reference thesis' integration give the same episodes as ours?

The reference thesis (La Russa) integrated the shuttle by editing the class attributes of
MetaDrive's ``DefaultVehicle`` in place; we register a separate ``IseAutoVehicle``. This script
applies the same edit at runtime (no file is modified), runs the baseline scenarios with the
default vehicle model and compares every episode with the stored ``stress-baseline`` run of the
same seed (outcome and step count). Runs in the worker image:

    docker compose run --rm --entrypoint python -v ./analysis:/analysis cli \
        /analysis/larussa_integration_check.py --seeds 10:110
"""
import argparse
import json

import numpy as np
from metadrive.component.vehicle.vehicle_type import DefaultVehicle
from metadrive.envs.metadrive_env import MetaDriveEnv
from metadrive.policy.expert_policy import ExpertPolicy

from iseauto_sim import outcome as oc
from iseauto_sim import store
from iseauto_sim.job import PROFILES, SCENARIO_POOL

# Values listed in the reference thesis (section "Parametri Dimensionali e di Massa" ff.)
PATCH = dict(DEFAULT_LENGTH=3.60, DEFAULT_WIDTH=1.50, DEFAULT_HEIGHT=2.40, MASS=1250,
             TIRE_RADIUS=0.30, TIRE_WIDTH=0.17, FRONT_WHEELBASE=1.275, REAR_WHEELBASE=1.275,
             LATERAL_TIRE_TO_CENTER=0.68)


def patch_default_vehicle():
    for k, v in PATCH.items():
        setattr(DefaultVehicle, k, v)
    # DefaultVehicle exposes LENGTH/WIDTH/HEIGHT as properties returning the DEFAULT_* values
    for k in ("LENGTH", "WIDTH", "HEIGHT"):
        setattr(DefaultVehicle, k, property(lambda self, k=k: getattr(type(self), "DEFAULT_" + k)))


def run(seed):
    env = MetaDriveEnv(dict(use_render=False, map=5, traffic_density=0.14, horizon=2000, start_seed=0,
                            num_scenarios=SCENARIO_POOL, agent_policy=ExpertPolicy, log_level=50,
                            **PROFILES["reference"]))
    try:
        env.reset(seed=seed)
        np.random.seed(seed)  # same policy-noise seeding as the worker
        ego = env.agent
        assert type(ego) is DefaultVehicle and ego.MASS == 1250 and ego.WIDTH == 1.5, type(ego)
        policy = env.engine.get_policy(ego.name)
        steps, info, tr = 0, {}, False
        while True:
            # same call pattern as the worker (it consumes the policy's noise RNG identically)
            _, _, tm, tr, info = env.step(policy.act(ego.name))
            steps += 1
            if tm or tr:
                break
        return oc.classify(info, tr), steps
    finally:
        env.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seeds", default="10:110")
    a = p.parse_args()
    lo, hi = map(int, a.seeds.split(":"))
    patch_default_vehicle()
    with store.connect() as conn:
        ours = {s: (o, n) for s, o, n in conn.execute(
            "SELECT seed, outcome, steps FROM v_results WHERE campaign_id = 'stress-baseline' "
            "AND seed >= %s AND seed < %s", (lo, hi))}
    same = 0
    for seed in range(lo, hi):
        theirs = run(seed)
        same += theirs == ours[seed]
        print(json.dumps({"seed": seed, "patched_default": theirs, "iseauto_class": ours[seed],
                          "identical": theirs == ours[seed]}), flush=True)
    print(f"identical episodes: {same}/{hi - lo}")


if __name__ == "__main__":
    main()
