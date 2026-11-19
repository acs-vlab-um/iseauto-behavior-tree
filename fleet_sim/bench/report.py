"""Aggregate a scaling benchmark CSV (bench/scaling.py) into a table and thesis figures.

Runs in the worker image, which already ships matplotlib:

    docker compose run --rm --entrypoint python -v ./bench:/bench cli /bench/report.py /out/bench/scaling-v1.csv

Writes next to the CSV: <name>-summary.md and <name>-{speedup,throughput,episode}.{pdf,png}.
"""
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Reference palette (dataviz skill, light mode); validated: slot 1 blue, slot 2 orange.
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
BLUE, ORANGE = "#2a78d6", "#eb6834"

METRICS = ["makespan_s", "episodes_per_min", "sim_steps_per_s", "speedup", "efficiency",
           "busy_pct", "mean_episode_s", "cpu_pct"]


def load(path):
    by_n = defaultdict(list)
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            by_n[int(row["workers"])].append(row)
    return dict(sorted(by_n.items()))


def agg(rows, key):
    vals = [float(r[key]) for r in rows if r.get(key) not in (None, "", "None")]
    if not vals:
        return None, None
    return statistics.mean(vals), (statistics.stdev(vals) if len(vals) > 1 else 0.0)


def style(ax, xlabel, ylabel, ns):
    ax.set_facecolor(SURFACE)
    ax.figure.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=9)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_xticks(ns)
    ax.set_xlabel(xlabel, color=INK2, fontsize=10)
    ax.set_ylabel(ylabel, color=INK2, fontsize=10)


def core_markers(ax, ymax):
    for x, label in ((8, "8 core fisici"), (12, "12 thread")):
        ax.axvline(x, color=INK2, linewidth=0.8, linestyle=":", zorder=1)
        ax.text(x, ymax, f" {label}", color=INK2, fontsize=8, va="top", ha="left" if x < 12 else "right")


def line_chart(ns, means, stds, color, label, ax):
    ax.errorbar(ns, means, yerr=stds, color=color, linewidth=2, marker="o", markersize=6,
                markeredgecolor=SURFACE, markeredgewidth=2, capsize=3, elinewidth=1, label=label, zorder=3)


def main(csv_path):
    path = Path(csv_path)
    data = load(path)
    ns = list(data)
    # Speed-up against the pooled 1-worker baseline (mean over repetitions) rather than the
    # same repetition's baseline: one disturbed baseline would otherwise inflate a whole repetition.
    base = statistics.mean(float(r["makespan_s"]) for r in data[1])
    base_runs = [float(r["makespan_s"]) for r in data[1]]
    for n, rows in data.items():
        for r in rows:
            r["speedup"] = base / float(r["makespan_s"])
            r["efficiency"] = r["speedup"] / n
    stats = {m: [agg(data[n], m) for n in ns] for m in METRICS}
    reps = max(len(v) for v in data.values())
    stem = path.with_suffix("")

    # --- table
    jobs = data[ns[0]][0]["jobs"]
    lines = [f"# Scaling benchmark `{path.stem}`", "",
             f"{jobs} identical jobs per run, {reps} repetitions per level. Values: mean ± std.",
             f"Speed-up = mean 1-worker makespan ({base:.1f} s; runs: "
             + ", ".join(f"{b:.1f}" for b in base_runs) + " s) / makespan.", "",
             "| workers | makespan (s) | episodes/min | sim steps/s | speed-up | efficiency | busy % | "
             "episode (s) | CPU % | deterministic |", "|" + "---|" * 10]
    for i, n in enumerate(ns):
        cells = []
        for m in METRICS:
            mean, sd = stats[m][i]
            cells.append("–" if mean is None else (f"{mean:.2f} ± {sd:.2f}" if mean < 100 else f"{mean:.0f} ± {sd:.0f}"))
        det = all(r["deterministic"] == "True" for r in data[n])
        lines.append(f"| {n} | " + " | ".join(cells) + f" | {'yes' if det else 'NO'} |")
    Path(f"{stem}-summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def save(fig, name):
        fig.tight_layout()
        for ext in ("pdf", "png"):
            fig.savefig(f"{stem}-{name}.{ext}", dpi=200, facecolor=SURFACE)
        plt.close(fig)

    # --- speed-up vs ideal
    fig, ax = plt.subplots(figsize=(6.2, 4))
    sp = [m for m, _ in stats["speedup"]]
    ax.plot(ns, ns, color=INK2, linewidth=1.2, linestyle="--", label="ideale (lineare)", zorder=2)
    line_chart(ns, sp, [s for _, s in stats["speedup"]], BLUE, "misurato", ax)
    style(ax, "worker in parallelo", "speed-up rispetto a 1 worker", ns)
    ax.set_ylim(0, max(ns) + 0.5)
    core_markers(ax, max(ns) + 0.4)
    ax.annotate(f"{sp[-1]:.1f}×", (ns[-1], sp[-1]), textcoords="offset points", xytext=(0, 10),
                color=INK, fontsize=9, ha="center")
    ax.legend(frameon=False, fontsize=9, labelcolor=INK, loc="upper left")
    save(fig, "speedup")

    # --- throughput
    fig, ax = plt.subplots(figsize=(6.2, 4))
    tp = stats["episodes_per_min"]
    line_chart(ns, [m for m, _ in tp], [s for _, s in tp], BLUE, "episodi/min", ax)
    style(ax, "worker in parallelo", "episodi completati al minuto", ns)
    top = max(m + s for m, s in tp) * 1.15
    ax.set_ylim(0, top)
    core_markers(ax, top * 0.98)
    save(fig, "throughput")

    # --- episode duration (CPU contention)
    fig, ax = plt.subplots(figsize=(6.2, 4))
    ep = stats["mean_episode_s"]
    line_chart(ns, [m for m, _ in ep], [s for _, s in ep], ORANGE, "durata media episodio", ax)
    style(ax, "worker in parallelo", "durata media di un episodio (s)", ns)
    top = max(m + s for m, s in ep) * 1.15
    ax.set_ylim(0, top)
    core_markers(ax, top * 0.98)
    save(fig, "episode")

    print(Path(f"{stem}-summary.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main(sys.argv[1])
