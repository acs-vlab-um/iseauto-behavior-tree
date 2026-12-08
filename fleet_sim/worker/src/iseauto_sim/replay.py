"""Watch a stored episode in MetaDrive's 3D window.

    python -m iseauto_sim.replay 81234                # run id, as shown in the dashboard
    python -m iseauto_sim.replay 81234 --speed 2      # twice real time
    python -m iseauto_sim.replay 81234 --no-slowmo    # no slow motion before the first incident
    python -m iseauto_sim.replay 81234 --shuttle 2    # fleet episode: camera on shuttle 2
    python -m iseauto_sim.replay --serve              # wait for requests from the dashboard

The episode is simulated again from its stored job (same seed, parameters and policy seed), this
time with rendering on, which does not change the simulation. Run it in the ``replay`` image
(``replay3d.ps1``): physics results differ between operating systems, so only the workers' Linux
build reproduces the stored episode exactly. At the end the replayed outcome is compared with the
stored one.
"""
from __future__ import annotations

import argparse
import sys
import time
from typing import Optional

import psycopg

from iseauto_sim import store
from iseauto_sim.job import JobSpec

OUT_LABEL = {"success": "successo", "collision": "collisione", "out_of_road": "uscita di strada",
             "timeout": "tempo scaduto", "other": "altro", "error": "errore"}
EVENT_LABEL = {"crash_vehicle": "urto con veicolo", "crash_object": "urto con oggetto",
               "crash_sidewalk": "urto marciapiede", "crash_building": "urto edificio",
               "crash_human": "urto pedone", "out_of_road": "uscita di strada"}
SLOWMO_S, SLOWMO_FACTOR = 3.0, 0.25  # last seconds before the first incident shown at quarter speed


def load(run_id: int, shuttle: Optional[int] = None) -> dict:
    """Stored job and outcome; with ``shuttle``, the outcome of that shuttle of a fleet episode."""
    with store.connect() as conn:
        row = conn.execute(
            """SELECT j.spec, r.outcome, r.steps, r.sim_time_s
               FROM runs r JOIN jobs j ON j.id = r.job_id WHERE r.id = %s""", (run_id,)).fetchone()
        if row is None:
            raise LookupError(f"run {run_id} not found")
        spec, outcome, steps, sim_s = row
        dt = sim_s / steps if steps else 0.1
        events = conn.execute("SELECT t, kind FROM events WHERE run_id = %s AND shuttle = %s ORDER BY step",
                              (run_id, shuttle or 0)).fetchall()
        incidents = [(t, k) for t, k in events if k in EVENT_LABEL]
        if shuttle is not None:
            sh = conn.execute("SELECT outcome, steps FROM shuttle_runs WHERE run_id = %s AND shuttle = %s",
                              (run_id, shuttle)).fetchone()
            if sh is None:
                raise LookupError(f"run {run_id} has no shuttle {shuttle}")
            outcome, steps = sh
            if not incidents and outcome in ("collision", "out_of_road"):  # runs recorded before worker 0.6.0
                incidents = [(round(steps * dt, 1), "crash_vehicle" if outcome == "collision" else "out_of_road")]
    return dict(spec=spec, outcome=outcome, steps=steps, sim_s=round(steps * dt, 1), incidents=incidents)


def play(run_id: int, speed: float = 1.0, slowmo: bool = True, hold: float = 8.0,
         shuttle: Optional[int] = None) -> int:
    stored = load(run_id, shuttle)
    spec = JobSpec.from_dict(stored["spec"])
    first = stored["incidents"][0] if stored["incidents"] else None
    print(f"episode #{run_id}: seed {spec.seed}, map {spec.map}, traffic {spec.traffic_density}, "
          f"accidents {spec.accident_prob}, policy {spec.policy}; stored outcome: {stored['outcome']}"
          + (f" ({EVENT_LABEL[first[1]]} at t = {first[0]:.1f} s)" if first else "")
          + ("" if shuttle is None else f"; camera on shuttle {shuttle}"), flush=True)

    from iseauto_sim.runner import EpisodeRunner  # imports MetaDrive

    stored_label = OUT_LABEL.get(stored["outcome"], stored["outcome"])
    clock = {"wall": time.perf_counter(), "t": 0.0}

    def on_step(env, step, t):
        slow = first is not None and slowmo and first[0] - SLOWMO_S <= t <= first[0] + 0.5
        rate = speed * (SLOWMO_FACTOR if slow else 1.0)
        agents = env.agents  # one shuttle, or the fleet's shuttles still driving
        if shuttle is None:
            ego = next(iter(agents.values()), None)
        else:
            ego = agents.get(f"agent{shuttle}")
            camera = env.engine.main_camera
            if ego is not None and camera.current_track_agent is not ego:
                camera.track(ego)
        env.render(text={
            "Episodio": f"#{run_id} (seed {spec.seed})" + ("" if shuttle is None else f", shuttle {shuttle}"),
            "Tempo": f"{t:5.1f} s" + (" (rallentato)" if slow else ""),
            "Velocita": "arrivato / fermo" if ego is None else f"{ego.speed_km_h:4.1f} km/h",
            "Esito": stored_label + (f" a {first[0]:.1f} s" if first else ""),
        })
        # pace the simulation: sim time advances at `rate` x wall time
        clock["wall"] += (t - clock["t"]) / rate
        clock["t"] = t
        delay = clock["wall"] - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        else:
            clock["wall"] = time.perf_counter()  # rendering is slower than requested: do not catch up

    runner = EpisodeRunner(render=True, on_step=on_step)
    try:
        result = runner.run(spec)
        if result.outcome == "error":
            print(result.error, flush=True)
            return 1
        replayed = result if shuttle is None else result.shuttles[shuttle]
        same = replayed.outcome == stored["outcome"] and replayed.steps == stored["steps"]
        print(f"replayed: {replayed.outcome} after {replayed.steps} steps "
              f"(stored: {stored['outcome']} after {stored['steps']} steps)"
              + ("" if same else "  -- differs from the stored episode"), flush=True)
        end = time.perf_counter() + hold
        while time.perf_counter() < end and runner._env is not None:
            runner._env.engine.taskMgr.step()  # keep the window alive on the last frame
            time.sleep(1 / 30)
    finally:
        runner.close()
    return 0


def serve(speed: float, slowmo: bool, hold: float) -> int:
    """Replay every run id the dashboard sends (store.request_replay), one after the other."""
    while True:
        try:
            with psycopg.connect(store.database_url(), autocommit=True, application_name=store.REPLAY_APP) as conn:
                conn.execute(f"LISTEN {store.REPLAY_CHANNEL}")
                print("replay service ready: waiting for requests from the dashboard", flush=True)
                for note in conn.notifies():
                    try:
                        run_id, _, shuttle = note.payload.partition(":")  # "81234" or "81234:2"
                        play(int(run_id), speed, slowmo, hold, int(shuttle) if shuttle else None)
                    except (LookupError, ValueError) as e:
                        print(f"request {note.payload!r} ignored: {e}", flush=True)
        except psycopg.OperationalError as e:
            print(f"database unavailable ({e.__class__.__name__}), retrying in 5 s", flush=True)
            time.sleep(5)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="iseauto_sim.replay", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("run_id", type=int, nargs="?", help="episode (run) id, as shown in the dashboard")
    p.add_argument("--serve", action="store_true", help="wait for replay requests from the dashboard")
    p.add_argument("--shuttle", type=int, help="fleet episode: shuttle the camera follows (default 0)")
    p.add_argument("--speed", type=float, default=1.0, help="playback speed (1 = real time)")
    p.add_argument("--no-slowmo", action="store_true", help="no slow motion before the first incident")
    p.add_argument("--hold", type=float, default=8.0, help="seconds the window stays open at the end")
    a = p.parse_args(argv)
    if a.serve:
        return serve(a.speed, not a.no_slowmo, a.hold)
    if a.run_id is None:
        p.error("give a run id, or --serve")
    try:
        return play(a.run_id, a.speed, not a.no_slowmo, a.hold, a.shuttle)
    except LookupError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    sys.exit(main())
