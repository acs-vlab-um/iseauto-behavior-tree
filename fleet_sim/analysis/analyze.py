"""Statistical analysis of the stress-test campaigns -> results/analysis/.

    docker compose run --rm analysis            # writes summary.md and fig-*.pdf/png

Reads the latest run of every job (view ``v_results``). Proportions get Wilson 95% intervals.
Paired designs (same scenario seed under different conditions) are compared with McNemar's
exact test; factor effects are estimated with logistic regression, with standard errors
clustered by scenario seed where the same seeds are reused across conditions.
"""
import os
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import psycopg  # noqa: E402
import statsmodels.formula.api as smf  # noqa: E402
from statsmodels.stats.contingency_tables import cochrans_q, mcnemar  # noqa: E402
from statsmodels.stats.proportion import proportion_confint, proportions_ztest  # noqa: E402

OUT = Path(os.environ.get("ANALYSIS_OUT", "/out/analysis"))
DB = os.environ.get("DATABASE_URL", "postgresql://iseauto:iseauto@localhost:5432/iseauto")

CAMPAIGNS = {"stress-baseline": "Baseline", "stress-factorial-v2": "Fattoriale",
             "stress-road-elements": "Elementi stradali", "stress-random-v2": "Random"}
OUTCOMES = ["success", "collision", "out_of_road", "timeout"]
OUTCOME_LABELS = {"success": "successo", "collision": "collisione", "out_of_road": "uscita di strada",
                  "timeout": "timeout"}
MAP_LABELS = {"SSSS": "Rettilinei", "CCCC": "Curve", "TTTT": "Incroci a T", "XXXX": "Incroci a X",
              "OOOO": "Rotonde", "RRRR": "Rampe"}
POLICY_LABELS = {"expert": "Expert (stocastica)", "expert_deterministic": "Expert (deterministica)",
                 "idm": "IDM (a regole)"}
# Reference thesis (La Russa), Tab. 5.1: 1000 episodes, 5 blocks, traffic 0.14, seeds from 10.
LARUSSA = {"success": 0.818, "collision": 0.138, "out_of_road": 0.0, "timeout": 0.044}

# Reference dataviz palette (light mode), categorical slots 1-4 in fixed order.
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100"]
OUTCOME_COLORS = dict(zip(OUTCOMES, SERIES))

md = []  # summary.md lines


# ---------------------------------------------------------------- helpers
def load() -> pd.DataFrame:
    with psycopg.connect(DB) as conn:
        cur = conn.execute(
            "SELECT campaign_id, seed, map, traffic_density, accident_prob, passengers, policy, "
            "outcome, steps, distance_m, max_decel_mps2, min_dist_m FROM v_results "
            "WHERE campaign_id = ANY(%s)", (list(CAMPAIGNS) + ["stress-policies"],))
        df = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    if (df.outcome == "error").any():
        raise SystemExit("error outcomes present: retry or exclude them first")
    df["success"] = (df.outcome == "success").astype(int)
    df["failure"] = 1 - df.success
    return df


def ci(k, n):
    lo, hi = proportion_confint(k, n, alpha=0.05, method="wilson")
    return lo, hi


def pct(k, n):
    lo, hi = ci(k, n)
    return f"{100 * k / n:.1f}% [{100 * lo:.1f}, {100 * hi:.1f}]"


BOOT = 4000  # bootstrap resamples for cluster intervals


def cluster_ci(hit, cluster, rng):
    """95% percentile bootstrap of a share when observations come in clusters (the shuttles of one
    episode share traffic and map): whole clusters are resampled, so the interval accounts for the
    correlation inside an episode, which a Wilson interval over the single shuttles ignores."""
    df = pd.DataFrame({"hit": np.asarray(hit, dtype=float), "c": np.asarray(cluster)})
    agg = df.groupby("c").hit.agg(["sum", "count"])
    k, n = agg["sum"].to_numpy(), agg["count"].to_numpy()
    idx = rng.integers(0, len(agg), size=(BOOT, len(agg)))
    shares = k[idx].sum(axis=1) / n[idx].sum(axis=1)
    return np.percentile(shares, 2.5), np.percentile(shares, 97.5)


def outcome_table(df, by, labels=None, cluster=None):
    """Outcome shares per group with 95% intervals: Wilson, or a bootstrap over `cluster` (column)
    when several rows belong to the same episode."""
    rows = ["| " + by + " | n | " + " | ".join(OUTCOME_LABELS[o] for o in OUTCOMES) + " |",
            "|---|---|" + "---|" * len(OUTCOMES)]
    for key, g in df.groupby(by, sort=False, observed=True):
        name = labels.get(key, key) if labels else key
        cells = []
        for o in OUTCOMES:
            hit = (g.outcome == o)
            if cluster is None:
                cells.append(pct(int(hit.sum()), len(g)))
            else:
                lo, hi = cluster_ci(hit, g[cluster], np.random.default_rng(0))
                cells.append(f"{100 * hit.mean():.1f}% [{100 * lo:.1f}, {100 * hi:.1f}]")
        rows.append(f"| {name} | {len(g)} | " + " | ".join(cells) + " |")
    return rows


def paired_mcnemar(df, factor, a, b, keys):
    """McNemar exact test on success, pairing rows with equal ``keys`` and factor a vs b."""
    left = df[df[factor] == a].set_index(keys).success
    right = df[df[factor] == b].set_index(keys).success
    both = pd.concat([left.rename("a"), right.rename("b")], axis=1, join="inner")
    table = pd.crosstab(both.a, both.b).reindex(index=[0, 1], columns=[0, 1], fill_value=0)
    res = mcnemar(table.values, exact=True)
    only_a = int(table.loc[1, 0])  # success with a, failure with b
    only_b = int(table.loc[0, 1])
    return len(both), only_a, only_b, res.pvalue


def odds_table(fit, names):
    rows = ["| termine | odds ratio | IC 95% | p |", "|---|---|---|---|"]
    conf = fit.conf_int()
    for term, label in names.items():
        orr = np.exp(fit.params[term])
        lo, hi = np.exp(conf.loc[term])
        rows.append(f"| {label} | {orr:.2f} | [{lo:.2f}, {hi:.2f}] | {fit.pvalues[term]:.3g} |")
    return rows


def style(ax, xlabel=None, ylabel=None, grid_axis="y"):
    ax.set_facecolor(SURFACE)
    ax.figure.set_facecolor(SURFACE)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK2, labelsize=9)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    if xlabel:
        ax.set_xlabel(xlabel, color=INK2, fontsize=10)
    if ylabel:
        ax.set_ylabel(ylabel, color=INK2, fontsize=10)


def save(fig, name):
    fig.tight_layout()
    for ext in ("pdf", "png"):
        fig.savefig(OUT / f"fig-{name}.{ext}", dpi=200, facecolor=SURFACE)
    plt.close(fig)


def stacked_outcomes(ax, groups):
    """Horizontal 100% bars; groups = [(label, {outcome: share})], first group on top."""
    labels = [g[0] for g in groups][::-1]
    shares = [g[1] for g in groups][::-1]
    left = np.zeros(len(groups))
    for o in OUTCOMES:
        vals = np.array([100 * s.get(o, 0.0) for s in shares])
        ax.barh(labels, vals, left=left, color=OUTCOME_COLORS[o], edgecolor=SURFACE, linewidth=2,
                height=0.62, label=OUTCOME_LABELS[o])
        for y, (x0, v) in enumerate(zip(left, vals)):
            if v >= 7:
                ax.text(x0 + v / 2, y, f"{v:.0f}%", ha="center", va="center", fontsize=8,
                        color="white" if o in ("success", "collision") else INK)
        left += vals
    ax.set_xlim(0, 100)
    style(ax, xlabel="quota di episodi (%)", grid_axis="x")
    ax.legend(frameon=False, fontsize=9, labelcolor=INK, ncol=4, loc="lower center",
              bbox_to_anchor=(0.5, 1.0))


# ---------------------------------------------------------------- sections
def overview(df):
    md.extend(["## 1. Panoramica delle campagne", "",
               "Esiti con intervallo di confidenza di Wilson al 95%.", ""])
    sub = df[df.campaign_id.isin(CAMPAIGNS)].copy()
    sub["campagna"] = sub.campaign_id.map(CAMPAIGNS)
    sub["campagna"] = pd.Categorical(sub.campagna, list(CAMPAIGNS.values()), ordered=True)
    md.extend(outcome_table(sub.sort_values("campagna"), "campagna"))
    md.append("")
    groups = [("La Russa (riportato)", LARUSSA)]
    for cid, label in CAMPAIGNS.items():
        g = df[df.campaign_id == cid]
        groups.append((label, {o: (g.outcome == o).mean() for o in OUTCOMES}))
    fig, ax = plt.subplots(figsize=(7, 3.4))
    stacked_outcomes(ax, groups)
    save(fig, "outcomes-campaigns")


def baseline(df):
    g = df[df.campaign_id == "stress-baseline"]
    n, k = len(g), int(g.success.sum())
    z, p = proportions_ztest([k, round(LARUSSA["success"] * 1000)], [n, 1000])
    md.extend(["## 2. Baseline e confronto con la tesi di riferimento", "",
               f"Successo: {pct(k, n)} su {n} episodi, contro l'81,8% riportato da La Russa "
               f"(1000 episodi, stessa configurazione dichiarata). Test z per due proporzioni: "
               f"z = {z:.1f}, p = {p:.2g}.", ""])


def factorial(df):
    g = df[df.campaign_id == "stress-factorial-v2"].copy()
    md.extend(["## 3. Disegno fattoriale (traffico x incidenti x passeggeri)", "",
               f"{len(g)} episodi: 36 combinazioni x 25 seed comuni.", ""])
    for factor, label in (("traffic_density", "densità del traffico"), ("accident_prob", "prob. di incidente"),
                          ("passengers", "passeggeri")):
        md.extend([f"### Successo per {label}", "", f"| {label} | n | successo | timeout |", "|---|---|---|---|"])
        for v, h in g.groupby(factor):
            md.append(f"| {v:g} | {len(h)} | {pct(h.success.sum(), len(h))} | "
                      f"{pct((h.outcome == 'timeout').sum(), len(h))} |")
        md.append("")

    g["traffic10"] = g.traffic_density * 10
    g["accident10"] = g.accident_prob * 10
    fit = smf.logit("failure ~ traffic10 + accident10 + passengers", g).fit(
        disp=False, cov_type="cluster", cov_kwds={"groups": g.seed})
    md.extend(["### Regressione logistica del fallimento", "",
               "Fallimento = qualsiasi esito diverso dal successo; errori standard clusterizzati per seed.", ""])
    md.extend(odds_table(fit, {"traffic10": "traffico (+0,1)", "accident10": "prob. incidente (+0,1)",
                               "passengers": "passeggero in più"}))
    fit_i = smf.logit("failure ~ traffic10 * accident10 + passengers", g).fit(
        disp=False, cov_type="cluster", cov_kwds={"groups": g.seed})
    md.extend(["", f"Interazione traffico x incidenti: OR = {np.exp(fit_i.params['traffic10:accident10']):.2f}, "
               f"p = {fit_i.pvalues['traffic10:accident10']:.3g}.", ""])
    fit_t = smf.logit("timeout ~ passengers + traffic10 + accident10",
                      g.assign(timeout=(g.outcome == "timeout").astype(int))).fit(
        disp=False, cov_type="cluster", cov_kwds={"groups": g.seed})
    md.extend([f"Timeout in funzione dei passeggeri (a parità di traffico e incidenti): "
               f"OR per passeggero = {np.exp(fit_t.params['passengers']):.2f}, "
               f"p = {fit_t.pvalues['passengers']:.3g}.", ""])

    md.extend(["### Confronti appaiati (McNemar esatto sul successo)", "",
               "| confronto | coppie | successo solo con A | successo solo con B | p |", "|---|---|---|---|---|"])
    for factor, a, b, keys, label in (
            ("passengers", 0, 6, ["seed", "traffic_density", "accident_prob"], "0 vs 6 passeggeri"),
            ("accident_prob", 0.0, 0.2, ["seed", "traffic_density", "passengers"], "incidenti 0 vs 0,2"),
            ("traffic_density", 0.05, 0.35, ["seed", "accident_prob", "passengers"], "traffico 0,05 vs 0,35")):
        n, only_a, only_b, p = paired_mcnemar(g, factor, a, b, keys)
        md.append(f"| {label} | {n} | {only_a} | {only_b} | {p:.3g} |")
    md.append("")

    fig, ax = plt.subplots(figsize=(6.2, 4))
    levels = sorted(g.traffic_density.unique())
    for i, acc in enumerate(sorted(g.accident_prob.unique())):
        h = g[g.accident_prob == acc].groupby("traffic_density").success.agg(["sum", "count"]).reindex(levels)
        rate = 100 * h["sum"] / h["count"]
        lo, hi = ci(h["sum"].values, h["count"].values)
        x = np.array(levels) + (i - 1) * 0.004  # small dodge so the intervals do not overlap
        ax.errorbar(x, rate, yerr=[rate - 100 * lo, 100 * hi - rate], color=SERIES[i], linewidth=2,
                    marker="o", markersize=6, markeredgecolor=SURFACE, markeredgewidth=2, capsize=3,
                    elinewidth=1, label=f"prob. incidente {acc:g}")
    style(ax, "densità del traffico", "episodi completati con successo (%)")
    ax.set_xticks(levels)
    ax.set_ylim(0, 100)
    ax.legend(frameon=False, fontsize=9, labelcolor=INK)
    save(fig, "factorial-traffic")


def road_elements(df):
    g = df[df.campaign_id == "stress-road-elements"].copy()
    md.extend(["## 4. Elementi stradali", "",
               "Mappe di quattro blocchi dello stesso tipo, 50 seed comuni, traffico 0,14.", ""])
    order = g.groupby("map").success.mean().sort_values().index.tolist()
    g["map"] = pd.Categorical(g["map"], order, ordered=True)
    md.extend(outcome_table(g.sort_values("map"), "map", MAP_LABELS))
    wide = g.pivot_table(index="seed", columns="map", values="success", observed=True)
    q = cochrans_q(wide.values)
    md.extend(["", f"Test Q di Cochran (successo uguale per tutti i tipi, dati appaiati per seed): "
               f"Q = {q.statistic:.1f}, p = {q.pvalue:.2g}.", ""])

    fig, ax = plt.subplots(figsize=(6.2, 3.6))
    stats = g.groupby("map", observed=True).success.agg(["sum", "count"]).reindex(order)
    rate = 100 * stats["sum"] / stats["count"]
    lo, hi = ci(stats["sum"].values, stats["count"].values)
    labels = [MAP_LABELS[m] for m in order]
    ax.barh(labels, rate, color=SERIES[0], height=0.6, edgecolor=SURFACE, linewidth=2)
    ax.errorbar(rate, labels, xerr=[rate - 100 * lo, 100 * hi - rate], fmt="none", ecolor=INK2,
                elinewidth=1, capsize=3)
    for y, v in enumerate(rate):
        ax.text(min(v + 100 * (hi[y] - v / 100) + 2, 104), y, f"{v:.0f}%", va="center", fontsize=8, color=INK)
    ax.set_xlim(0, 110)
    ax.set_xticks(range(0, 101, 20))
    style(ax, xlabel="episodi completati con successo (%)", grid_axis="x")
    save(fig, "road-elements")


def random_campaign(df):
    g = df[df.campaign_id == "stress-random-v2"].copy()
    g["blocks"] = g["map"].astype(int)
    g["traffic10"] = g.traffic_density * 10
    g["accident10"] = g.accident_prob * 10
    fit = smf.logit("failure ~ traffic10 + accident10 + passengers + blocks", g).fit(disp=False)
    md.extend(["## 5. Campionamento casuale: modello del fallimento", "",
               f"{len(g)} scenari indipendenti (seed diversi). Regressione logistica; "
               f"pseudo-R2 di McFadden = {fit.prsquared:.3f}.", ""])
    md.extend(odds_table(fit, {"traffic10": "traffico (+0,1)", "accident10": "prob. incidente (+0,1)",
                               "passengers": "passeggero in più", "blocks": "blocco di mappa in più"}))
    md.append("")

    fig, ax = plt.subplots(figsize=(6.2, 4))
    xs = np.linspace(0.05, 0.35, 61)
    for i, blocks in enumerate((3, 6)):
        new = pd.DataFrame({"traffic10": xs * 10, "accident10": g.accident10.mean(),
                            "passengers": g.passengers.mean(), "blocks": blocks})
        pred = fit.get_prediction(new).summary_frame()
        ax.plot(xs, 100 * (1 - pred["predicted"]), color=SERIES[i], linewidth=2, label=f"modello, {blocks} blocchi")
        ax.fill_between(xs, 100 * (1 - pred["ci_upper"]), 100 * (1 - pred["ci_lower"]), color=SERIES[i],
                        alpha=0.15, linewidth=0)
        h = g[g.blocks == blocks]
        bins = pd.cut(h.traffic_density, np.linspace(0.05, 0.35, 7))
        obs = h.groupby(bins, observed=True).success.mean()
        ax.scatter([b.mid for b in obs.index], 100 * obs.values, color=SERIES[i], s=36, edgecolor=SURFACE,
                   linewidth=1.5, zorder=3, label=f"osservato, {blocks} blocchi")
    style(ax, "densità del traffico", "probabilità di successo (%)")
    ax.set_ylim(0, 100)
    ax.legend(frameon=False, fontsize=9, labelcolor=INK)
    save(fig, "random-model")


def policies(df):
    pol = df[df.campaign_id == "stress-policies"]
    if pol.empty:
        return
    seeds = set(pol.seed)
    exp = df[(df.campaign_id == "stress-baseline") & df.seed.isin(seeds)]
    g = pd.concat([exp, pol])
    g["policy"] = pd.Categorical(g.policy, list(POLICY_LABELS), ordered=True)
    md.extend(["## 6. Politiche di guida", "",
               f"Stessi {len(seeds)} scenari della baseline (seed {min(seeds)}-{max(seeds)}).", ""])
    md.extend(outcome_table(g.sort_values("policy"), "policy", POLICY_LABELS))
    md.extend(["", "| confronto (McNemar) | coppie | successo solo con A | successo solo con B | p |",
               "|---|---|---|---|---|"])
    for a, b in (("expert", "idm"), ("expert", "expert_deterministic")):
        n, only_a, only_b, p = paired_mcnemar(g.astype({"policy": str}), "policy", a, b, ["seed"])
        md.append(f"| {POLICY_LABELS[a]} vs {POLICY_LABELS[b]} | {n} | {only_a} | {only_b} | {p:.3g} |")
    md.append("")
    groups = [("La Russa (riportato)", LARUSSA)]
    for p in POLICY_LABELS:
        h = g[g.policy == p]
        groups.append((POLICY_LABELS[p], {o: (h.outcome == o).mean() for o in OUTCOMES}))
    fig, ax = plt.subplots(figsize=(7, 3.0))
    stacked_outcomes(ax, groups)
    save(fig, "policies")


# ---------------------------------------------------------------- telemetry
WINDOW_S = 10.0  # seconds before the end of the episode shown in the profiles
LAST_S = 2.0  # seconds before the end used for per-episode summary metrics


def load_telemetry():
    """Telemetry (one sample every 0.5 s) and events of the valid stress-test campaigns."""
    camp = list(CAMPAIGNS)
    with psycopg.connect(DB) as conn:
        runs = pd.DataFrame(conn.execute(
            "SELECT run_id, campaign_id, seed, outcome, route_completion FROM v_results "
            "WHERE campaign_id = ANY(%s)", (camp,)).fetchall(),
            columns=["run_id", "campaign_id", "seed", "outcome", "route_completion"])
        tel = pd.DataFrame(conn.execute(
            "SELECT t.run_id, t.step, t.t, t.heading, t.speed_kmh, t.steering, t.throttle_brake, t.min_dist_m "
            "FROM telemetry t JOIN v_results v ON v.run_id = t.run_id WHERE t.shuttle = 0 AND v.campaign_id = ANY(%s)",
            (camp,)).fetchall(),
            columns=["run_id", "step", "t", "heading", "speed", "steering", "throttle_brake", "min_dist"])
        ev = pd.DataFrame(conn.execute(
            "SELECT e.run_id, e.step, e.kind, e.speed_kmh FROM events e JOIN v_results v ON v.run_id = e.run_id "
            "WHERE e.shuttle = 0 AND v.campaign_id = ANY(%s) ORDER BY e.run_id, e.step", (camp,)).fetchall(),
            columns=["run_id", "step", "kind", "speed"])
    tel = tel.merge(runs[["run_id", "outcome"]], on="run_id").sort_values(["run_id", "step"])
    tel["tau"] = tel.t - tel.groupby("run_id").t.transform("max")  # 0 = last step (impact, exit, arrival)
    dh = tel.groupby("run_id").heading.diff()
    dh = (dh + np.pi) % (2 * np.pi) - np.pi
    tel["yaw_rate"] = np.degrees(np.abs(dh / tel.groupby("run_id").t.diff()))  # deg/s
    return runs, tel, ev


def episode_metrics(tel):
    """One row per episode: behaviour in the last LAST_S seconds, and over the whole episode."""
    last = tel[tel.tau >= -LAST_S].groupby("run_id").agg(
        outcome=("outcome", "first"), speed_last=("speed", "mean"), brake_last=("throttle_brake", "mean"),
        yaw_last=("yaw_rate", "median"), speed_end=("speed", "last"))
    whole = tel.groupby("run_id").agg(speed_all=("speed", "median"), yaw_all=("yaw_rate", "median"),
                                      dist_all=("min_dist", "median"))
    return last.join(whole)


def mann_whitney(a, b):
    from scipy.stats import mannwhitneyu
    return mannwhitneyu(a.dropna(), b.dropna(), alternative="two-sided").pvalue


def telemetry_section():
    runs, tel, ev = load_telemetry()
    m = episode_metrics(tel)
    col, oor, tmo, suc = (m[m.outcome == o] for o in ("collision", "out_of_road", "timeout", "success"))
    impact = ev[ev.kind == "crash_vehicle"].groupby("run_id").first()
    impact = impact[impact.index.isin(col.index)]
    # share of LAST_S-long windows with net braking during normal driving (successful episodes)
    win = int(LAST_S / 0.5) + 1
    typical_brake = (tel[tel.outcome == "success"].groupby("run_id").throttle_brake
                     .rolling(win).mean().dropna() < 0).mean()
    first_kind = ev[ev.run_id.isin(col.index) & ev.kind.str.startswith("crash")].groupby("run_id").kind.first()

    md.extend([
        "## 7. Telemetria: come avvengono i fallimenti", "",
        f"{len(m)} episodi delle quattro campagne valide; un campione ogni 0,5 s ({len(tel)} campioni). "
        f"Metriche per episodio sugli ultimi {LAST_S:g} s prima della fine; per gli episodi riusciti si usa "
        "la guida tipica (mediana sull'intero episodio). `throttle_brake` > 0 = accelerazione, < 0 = frenata. "
        "La distanza minima è tra i centri dei veicoli (lo shuttle è lungo 3,6 m).", "",
        "### Collisioni", "",
        f"Tipo del primo urto: " + ", ".join(f"{k} {v}" for k, v in first_kind.value_counts().items()) + ".", "",
        f"- Velocità all'impatto con un veicolo: mediana {impact.speed.median():.1f} km/h "
        f"(quartili {impact.speed.quantile(.25):.1f}-{impact.speed.quantile(.75):.1f}); "
        f"{100 * (impact.speed < 10).mean():.0f}% sotto 10 km/h, {100 * (impact.speed < 5).mean():.0f}% sotto 5 km/h.",
        f"- Comando medio negli ultimi {LAST_S:g} s: {col.brake_last.mean():+.2f}: nell'"
        f"{100 * (col.brake_last >= 0).mean():.0f}% degli urti lo shuttle sta ancora accelerando in media "
        f"(nella guida normale degli episodi riusciti il {100 * typical_brake:.0f}% delle finestre di "
        f"{LAST_S:g} s è in frenata).",
    ])
    prof = tel[(tel.outcome == "collision") & (tel.tau >= -WINDOW_S)].copy()
    prof["tau_r"] = (prof.tau * 2).round() / 2
    d = prof.groupby("tau_r").min_dist.median()
    md.extend([
        f"- Distanza mediana dal veicolo più vicino: {d.loc[-5.0]:.1f} m a 5 s dall'urto, "
        f"{d.loc[-2.0]:.1f} m a 2 s, {d.loc[-1.0]:.1f} m a 1 s "
        f"(guida tipica negli episodi riusciti: {suc.dist_all.median():.1f} m).",
        f"- Avanzamento sul percorso al momento dell'urto: mediana "
        f"{100 * runs[runs.outcome == 'collision'].route_completion.median():.0f}% "
        "(gli urti avvengono lungo tutto il percorso, non solo alla partenza).", "",
        "### Uscite di strada", "",
        f"- Velocità negli ultimi {LAST_S:g} s: mediana {oor.speed_last.median():.1f} km/h contro "
        f"{suc.speed_all.median():.1f} km/h di guida tipica (Mann-Whitney p = {mann_whitney(oor.speed_last, suc.speed_all):.2g}).",
        f"- Velocità di imbardata (quanto sta curvando): mediana {oor.yaw_last.median():.1f} gradi/s contro "
        f"{suc.yaw_all.median():.1f} gradi/s (p = {mann_whitney(oor.yaw_last, suc.yaw_all):.2g}).",
        f"- Frenata media prima dell'uscita: solo {100 * (oor.brake_last < 0).mean():.0f}% degli episodi.", "",
        "### Timeout", "",
        f"- Velocità finale mediana {tmo.speed_end.median():.1f} km/h; {100 * (tmo.brake_last < 0).mean():.0f}% "
        "in frenata: lo shuttle resta fermo (bloccato dal traffico o da un ostacolo) fino allo scadere del tempo.", "",
    ])

    # ---- figure: profiles before the event
    fig, axes = plt.subplots(3, 1, figsize=(6.4, 7.2), sharex=True)
    specs = [("speed", "velocità (km/h)", suc.speed_all.median()),
             ("throttle_brake", "comando (+ gas / - freno)", None),
             ("min_dist", "distanza dal veicolo\npiù vicino (m)", suc.dist_all.median())]
    for ax, (var, label, ref) in zip(axes, specs):
        for o in ("collision", "out_of_road"):
            s = tel[(tel.outcome == o) & (tel.tau >= -WINDOW_S)].copy()
            s["tau_r"] = (s.tau * 2).round() / 2  # 0.5 s bins: samples are 0.5 s apart
            g = s.groupby("tau_r")[var]
            if var == "throttle_brake":
                mid, lo, hi = g.mean(), None, None
            else:
                mid, lo, hi = g.median(), g.quantile(.25), g.quantile(.75)
            ax.plot(mid.index, mid.values, color=OUTCOME_COLORS[o], linewidth=2, label=OUTCOME_LABELS[o])
            if lo is not None:
                ax.fill_between(mid.index, lo.values, hi.values, color=OUTCOME_COLORS[o], alpha=0.15, linewidth=0)
        if ref is not None:
            ax.axhline(ref, color=INK2, linestyle="--", linewidth=1)
            ax.text(-WINDOW_S, ref, " guida tipica (episodi riusciti)", color=INK2, fontsize=8, va="bottom")
        if var == "throttle_brake":
            ax.axhline(0, color=INK2, linewidth=0.8)
        style(ax, ylabel=label)
    axes[0].legend(frameon=False, fontsize=9, labelcolor=INK, loc="lower left")
    axes[-1].set_xlabel("secondi prima dell'evento (0 = urto o uscita di strada)", color=INK2, fontsize=10)
    axes[-1].set_xlim(-WINDOW_S, 0)
    save(fig, "telemetry-profiles")

    # ---- figure: impact speed distribution
    fig, ax = plt.subplots(figsize=(6.2, 3.6))
    ax.hist(impact.speed, bins=np.arange(0, 42, 2), color=OUTCOME_COLORS["collision"], edgecolor=SURFACE,
            linewidth=2)
    ax.axvline(impact.speed.median(), color=INK, linestyle="--", linewidth=1)
    ax.text(impact.speed.median(), ax.get_ylim()[1] * 0.95, f" mediana {impact.speed.median():.0f} km/h",
            color=INK, fontsize=9, va="top")
    style(ax, "velocità dello shuttle all'impatto (km/h)", "collisioni con veicoli")
    save(fig, "impact-speed")

    # ---- figure: two representative case studies (closest to the median on the key metrics)
    def representative(sub, cols, min_len):
        long_enough = tel.groupby("run_id").tau.min() <= -min_len
        sub = sub[sub.index.isin(long_enough[long_enough].index)].dropna(subset=cols)
        z = ((sub[cols] - sub[cols].median()) / sub[cols].std()).abs().sum(axis=1)
        return z.idxmin()

    col_case = col.join(impact.speed.rename("impact"), how="inner")
    cases = [("collision", representative(col_case, ["impact", "brake_last", "speed_last"], 15)),
             ("out_of_road", representative(oor, ["speed_last", "yaw_last", "brake_last"], 15))]
    fig, axes = plt.subplots(4, 2, figsize=(8, 7.6), sharex=True)
    rows = [("speed", "velocità\n(km/h)"), ("throttle_brake", "comando\n(+ gas / - freno)"),
            ("steering", "sterzo"), ("min_dist", "distanza dal\nveicolo più\nvicino (m)")]
    md.extend(["### Casi di studio", "",
               "Scelti automaticamente come gli episodi più vicini alla mediana sulle metriche sopra.", ""])
    for j, (o, run_id) in enumerate(cases):
        s = tel[(tel.run_id == run_id) & (tel.tau >= -15)]
        info = runs.set_index("run_id").loc[run_id]
        md.append(f"- {OUTCOME_LABELS[o]}: campagna `{info.campaign_id}`, seed {info.seed}, run {run_id}.")
        for i, (var, label) in enumerate(rows):
            ax = axes[i, j]
            ax.plot(s.tau, s[var], color=OUTCOME_COLORS[o], linewidth=1.6, marker="o", markersize=3)
            if var in ("throttle_brake", "steering"):
                ax.axhline(0, color=INK2, linewidth=0.8)
            style(ax, ylabel=label if j == 0 else None)
        axes[0, j].set_title(f"{OUTCOME_LABELS[o]} (seed {info.seed})", color=INK, fontsize=10)
        axes[-1, j].set_xlabel("secondi prima dell'evento", color=INK2, fontsize=10)
    md.append("")
    save(fig, "telemetry-cases")


# ---------------------------------------------------------------- fleet
FLEET = "stress-fleet"
FLEETS = (FLEET, "stress-fleet-more")  # 1/3/5 shuttles on seeds 10-109, 1/5 on 110-309


def fleet_section():
    """Several shuttles in the same scene (fleet.py): every shuttle's outcome, from v_shuttle_results."""
    with psycopg.connect(DB) as conn:
        cur = conn.execute("SELECT seed, num_shuttles, shuttle, outcome, steps, crash_with "
                           "FROM v_shuttle_results WHERE campaign_id = ANY(%s)", (list(FLEETS),))
        sh = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    if sh.empty:
        return
    if (sh.outcome == "error").any():
        raise SystemExit("error outcomes in the fleet campaign: retry or exclude them first")
    sh["success"] = (sh.outcome == "success").astype(int)
    sizes = sorted(sh.num_shuttles.unique())
    seeds = sorted(sh.seed.unique())
    per_size = {n: sh[sh.num_shuttles == n].seed for n in sizes}
    md.extend(["## 8. Più shuttle nella stessa scena", "",
               "Scenari della baseline (5 blocchi, traffico 0,14) con "
               + ", ".join(f"{n} shuttle ({s.nunique()} seed, {s.min()}-{s.max()})" for n, s in per_size.items())
               + " in colonna (ambiente multi-agente di MetaDrive; la condizione con 1 shuttle usa lo stesso "
               "ambiente).", "",
               "### Esito di tutti gli shuttle", "",
               "Gli shuttle dello stesso episodio condividono traffico e mappa, quindi non sono indipendenti: "
               f"gli intervalli sono bootstrap per episodio ({BOOT} ricampionamenti degli episodi interi).", ""])
    sh["flotta"] = sh.num_shuttles.map(lambda n: f"{n} shuttle")
    md.extend(outcome_table(sh.sort_values(["num_shuttles", "seed", "shuttle"]), "flotta", cluster="seed"))

    md.extend(["", "### Collisioni con un veicolo: con chi", "",
               "Veicolo più vicino nel passo precedente l'urto.", "",
               "| flotta | collisioni con veicoli | con un altro shuttle | con il traffico |", "|---|---|---|---|"])
    for n in sizes:
        c = sh[(sh.num_shuttles == n) & sh.crash_with.notna()]
        k = int((c.crash_with == "shuttle").sum())
        md.append(f"| {n} shuttle | {len(c)} | {k} | {len(c) - k} |")

    md.extend(["", "### Episodi in cui tutti gli shuttle arrivano", "", "| flotta | episodi | tutti arrivati |",
               "|---|---|---|"])
    for n in sizes:
        e = sh[sh.num_shuttles == n].groupby("seed").success.min()
        md.append(f"| {n} shuttle | {len(e)} | {pct(int(e.sum()), len(e))} |")

    md.extend(["", "### Successo per posizione nella colonna", "",
               "Shuttle 0 è l'ultimo della colonna; quello con l'indice più alto è in testa.", "",
               "| flotta | shuttle | successo | collisione | urti con un altro shuttle |", "|---|---|---|---|---|"])
    for (n, i), g in sh.groupby(["num_shuttles", "shuttle"]):
        md.append(f"| {n} shuttle | {i}{' (testa)' if i == n - 1 and n > 1 else ''} | "
                  f"{pct(int(g.success.sum()), len(g))} | {100 * (g.outcome == 'collision').mean():.0f}% | "
                  f"{int((g.crash_with == 'shuttle').sum())} |")

    # Shuttle 0 starts at the same point in every condition: a paired comparison over the same seeds.
    s0 = sh[sh.shuttle == 0]
    md.extend(["", "### Shuttle 0 (stessa partenza in ogni condizione): confronto appaiato", "",
               "| confronto (McNemar) | coppie | successo solo con A | successo solo con B | p |",
               "|---|---|---|---|---|"])
    for n in sizes[1:]:
        k, only_a, only_b, p = paired_mcnemar(s0, "num_shuttles", sizes[0], n, ["seed"])
        md.append(f"| {sizes[0]} vs {n} shuttle | {k} | {only_a} | {only_b} | {p:.3g} |")
    md.append("")

    groups = []
    for n in sizes:
        g = sh[sh.num_shuttles == n]
        groups.append((f"{n} shuttle (tutti)", {o: (g.outcome == o).mean() for o in OUTCOMES}))
    for n in sizes:
        g = s0[s0.num_shuttles == n]
        groups.append((f"{n} shuttle (shuttle 0)", {o: (g.outcome == o).mean() for o in OUTCOMES}))
    fig, ax = plt.subplots(figsize=(7, 3.6))
    stacked_outcomes(ax, groups)
    save(fig, "fleet")


# ---------------------------------------------------------------- fleet: convoy vs spread layout
SPREAD = "stress-fleet-spread"
SPREADS = (SPREAD, "stress-fleet-spread-more")
LAYOUT_LABEL = {"convoy": "colonna", "spread": "partenze diverse"}


def fleet_spread_section():
    """stress-fleet-spread (fleet_layout "spread") against the convoy runs of stress-fleet on the same seeds."""
    with psycopg.connect(DB) as conn:
        cur = conn.execute("SELECT campaign_id, seed, num_shuttles, shuttle, outcome, crash_with "
                           "FROM v_shuttle_results WHERE campaign_id = ANY(%s)", (list(FLEETS + SPREADS),))
        sh = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    sh["layout"] = np.where(sh.campaign_id.isin(SPREADS), "spread", "convoy")
    sp = sh[sh.layout == "spread"]
    if sp.empty:
        return
    if (sp.outcome == "error").any():
        raise SystemExit("error outcomes in the spread fleet campaign: retry or exclude them first")
    seeds = sorted(sp.seed.unique())
    sh = sh[sh.seed.isin(seeds)].copy()
    sh["success"] = (sh.outcome == "success").astype(int)
    sizes = sorted(sp.num_shuttles.unique())
    md.extend(["", "### Partenze e destinazioni diverse", "",
               "Stessi scenari in colonna e con partenze e destinazioni diverse: "
               + ", ".join(f"{n} shuttle su {sp[sp.num_shuttles == n].seed.nunique()} seed" for n in sizes)
               + ". Lo shuttle 0 ha la stessa partenza e la stessa destinazione nelle due disposizioni; gli altri "
               "entrano dalle strade laterali. Intervalli bootstrap per episodio.", ""])
    # each size on the seeds where it has both layouts
    both = {n: set(sp[sp.num_shuttles == n].seed) & set(sh[(sh.num_shuttles == n) & (sh.layout == "convoy")].seed)
            for n in sizes}
    sub = sh[[n in both and s in both[n] for n, s in zip(sh.num_shuttles, sh.seed)]].copy()
    sub["gruppo"] = sub.num_shuttles.astype(str) + " shuttle, " + sub.layout.map(LAYOUT_LABEL)
    sub = sub.sort_values(["num_shuttles", "layout", "seed", "shuttle"])
    sub["episode"] = sub.gruppo + ":" + sub.seed.astype(str)
    md.extend(["Esito di tutti gli shuttle:", ""] + outcome_table(sub, "gruppo", cluster="episode"))
    md.extend(["", "| flotta | disposizione | collisioni con veicoli | con un altro shuttle | episodi con tutti arrivati |",
               "|---|---|---|---|---|"])
    for n in sizes:
        for lay in ("convoy", "spread"):
            g = sub[(sub.num_shuttles == n) & (sub.layout == lay)]
            c = g[g.crash_with.notna()]
            e = g.groupby("seed").success.min()
            md.append(f"| {n} shuttle | {LAYOUT_LABEL[lay]} | {len(c)} | {int((c.crash_with == 'shuttle').sum())} | "
                      f"{pct(int(e.sum()), len(e))} |")
    s0 = sh[sh.shuttle == 0].copy()
    s0["cond"] = s0.num_shuttles.astype(str) + "-" + s0.layout
    md.extend(["", "Shuttle 0, confronto appaiato sugli stessi seed (McNemar esatto):", "",
               "| confronto | coppie | successo solo con A | successo solo con B | p |", "|---|---|---|---|---|"])
    for n in sizes:
        k, a, b, p = paired_mcnemar(s0, "cond", f"{n}-convoy", f"{n}-spread", ["seed"])
        md.append(f"| {n} shuttle: colonna (A) vs partenze diverse (B) | {k} | {a} | {b} | {p:.3g} |")
        k, a, b, p = paired_mcnemar(s0, "cond", "1-convoy", f"{n}-spread", ["seed"])
        md.append(f"| da solo (A) vs {n} shuttle con partenze diverse (B) | {k} | {a} | {b} | {p:.3g} |")
    md.append("")

    groups = []
    for n in sizes:
        for lay in ("convoy", "spread"):
            g = sub[(sub.num_shuttles == n) & (sub.layout == lay)]
            groups.append((f"{n} shuttle, {LAYOUT_LABEL[lay]}", {o: (g.outcome == o).mean() for o in OUTCOMES}))
    fig, ax = plt.subplots(figsize=(7, 3.2))
    stacked_outcomes(ax, groups)
    save(fig, "fleet-spread")


# ---------------------------------------------------------------- LLM scenarios vs random sampling
LLM, RANDOM_SC = "stress-llm-terrenzi", "stress-random-scenarios"
# Terrenzi thesis, Tab. 5.1/5.2: SR, CR, ORR, TR (%) of the 4 Gemini scenarios, 50 episodes each.
TERRENZI = {"OXCS": (12, 82, 6, 0), "OXCT": (14, 78, 8, 0), "CCSS": (24, 64, 6, 6), "TTRR": (50, 46, 2, 2)}
BLOCKS = "SCXTOR"


def scenario_key(df):
    return (df["map"] + " t" + df.traffic_density.round(2).astype(str) + " a" + df.accident_prob.round(2).astype(str)
            + " p" + df.passengers.astype(str))


def llm_section():
    with psycopg.connect(DB) as conn:
        cur = conn.execute(
            "SELECT campaign_id, seed, map, traffic_density, accident_prob, passengers, profile, outcome, "
            "outcome_legacy FROM v_results WHERE campaign_id = ANY(%s)", ([LLM, RANDOM_SC],))
        d = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])
    if d.empty or not (d.campaign_id == RANDOM_SC).any():
        return
    if (d.outcome == "error").any():
        raise SystemExit("error outcomes in the LLM campaigns: retry or exclude them first")
    d["success"] = (d.outcome == "success").astype(int)
    d["scenario"] = scenario_key(d)
    llm = d[d.campaign_id == LLM]
    rnd = d[d.campaign_id == RANDOM_SC]
    n_seeds = rnd.seed.nunique()

    md.extend(["## 9. Scenari generati da LLM e campionamento casuale", "",
               f"I 4 scenari generati da Gemini nella tesi di Terrenzi e {rnd.scenario.nunique()} scenari estratti "
               "a caso nello stesso spazio di parametri concesso all'LLM (mappa di 4 blocchi qualsiasi, traffico "
               "0,15-0,25, ostacoli 0-0,2, passeggeri 0-6). Ogni scenario gira sugli stessi "
               f"{n_seeds} seed, orizzonte 2500.", "",
               "### Replica degli scenari LLM", "",
               "`strict` corrisponde all'ambiente dello script di Terrenzi (valori predefiniti di MetaDriveEnv); "
               "`legacy` è la sua classificazione (il contatto con il marciapiede conta come collisione).", "",
               "| scenario | Terrenzi SR / CR / ORR / TR | reference: SR / CR / ORR / TR | strict: SR / CR / ORR / TR "
               "| strict, legacy: SR / CR |", "|---|---|---|---|---|"])

    def rates(g, col="outcome"):
        return [100 * (g[col] == o).mean() for o in OUTCOMES]

    for m, ref in TERRENZI.items():
        row = [f"| {m} | " + " / ".join(f"{v:.0f}" for v in ref)]
        for prof in ("reference", "strict"):
            g = llm[(llm["map"] == m) & (llm.profile == prof)]
            row.append(" / ".join(f"{v:.0f}" for v in rates(g)))
        g = llm[(llm["map"] == m) & (llm.profile == "strict")]
        lg = rates(g, "outcome_legacy")
        row.append(f"{lg[0]:.0f} / {lg[1]:.0f}")
        md.append(" | ".join(row) + " |")

    # Per-scenario success rate, reference profile (same as the random scenarios).
    llm_ref = llm[llm.profile == "reference"]
    sr_llm = llm_ref.groupby("map").success.mean()
    sr_rnd = rnd.groupby("scenario").success.mean().sort_values()
    md.extend(["", "### Gli scenari LLM nella distribuzione degli scenari casuali", "",
               f"Successo per scenario ({n_seeds} episodi ciascuno). Scenari casuali: mediana "
               f"{100 * sr_rnd.median():.0f}%, quartili {100 * sr_rnd.quantile(.25):.0f}-{100 * sr_rnd.quantile(.75):.0f}%, "
               f"minimo {100 * sr_rnd.min():.0f}%; critici (successo < 50%): {(sr_rnd < .5).sum()} su {len(sr_rnd)}.", "",
               "| scenario LLM | successo | scenari casuali con successo minore o uguale |", "|---|---|---|"])
    for m, v in sr_llm.sort_values().items():
        md.append(f"| {m} | {pct(int(llm_ref[llm_ref['map'] == m].success.sum()), n_seeds)} | "
                  f"{(sr_rnd <= v + 1e-9).sum()} su {len(sr_rnd)} |")

    # How likely are 4 random scenarios to be, on average, as critical as the 4 LLM ones?
    rng = np.random.default_rng(0)
    vals = sr_rnd.values
    draws = np.array([vals[rng.choice(len(vals), 4, replace=False)].mean() for _ in range(100_000)])
    p_mean = (draws <= sr_llm.mean() + 1e-9).mean()
    crit = np.array([(vals[rng.choice(len(vals), 4, replace=False)] < .5).sum() for _ in range(100_000)])
    k_llm = int((sr_llm < .5).sum())

    def p_str(x, n=len(draws)):
        return f"< {1 / n:.0e}" if x == 0 else f"= {x:.3g}"

    md.extend(["", f"Successo medio dei 4 scenari LLM: {100 * sr_llm.mean():.1f}%; dei {len(vals)} scenari casuali: "
               f"{100 * vals.mean():.1f}%. Probabilità che 4 scenari casuali (estratti dai {len(vals)}) abbiano un "
               f"successo medio non superiore: p {p_str(p_mean)}. Scenari critici: {k_llm} su 4 per l'LLM; "
               f"P(almeno {k_llm} su 4 a caso) {p_str((crit >= k_llm).mean())}.", ""])

    md.extend(["| campione | episodi | fallimenti |", "|---|---|---|",
               f"| scenari LLM | {len(llm_ref)} | {pct(int((1 - llm_ref.success).sum()), len(llm_ref))} |",
               f"| scenari casuali | {len(rnd)} | {pct(int((1 - rnd.success).sum()), len(rnd))} |", ""])

    # Do the parameters explain it? Model failure on the random scenarios, predict the LLM ones.
    def features(g):
        f = g.copy()
        for b in BLOCKS:
            f[f"n_{b}"] = f["map"].str.count(b)
        f["failure"] = 1 - f.success
        return f
    fr = features(rnd)
    terms = "I(traffic_density * 10) + I(accident_prob * 10) + passengers + n_C + n_X + n_T + n_O + n_R"
    fit = smf.logit(f"failure ~ {terms}", fr).fit(disp=False, cov_type="cluster",
                                                     cov_kwds={"groups": fr.scenario.astype("category").cat.codes})
    names = {"I(traffic_density * 10)": "traffico (+0,1)", "I(accident_prob * 10)": "prob. incidente (+0,1)",
             "passengers": "passeggero in più", "n_C": "curva (vs rettilineo)", "n_X": "incrocio a X",
             "n_T": "incrocio a T", "n_O": "rotonda", "n_R": "rampa"}
    md.extend(["### Quanto contano i parametri", "",
               "Regressione logistica del fallimento sugli scenari casuali (errori standard raggruppati per "
               f"scenario; pseudo-R2 di McFadden = {fit.prsquared:.3f}). I blocchi sono contati rispetto al rettilineo.", ""])
    md.extend(odds_table(fit, names))
    fl = features(llm_ref).drop_duplicates("map")
    pred = fit.predict(fl)
    md.extend(["", "| scenario LLM | successo osservato | successo previsto dal modello |", "|---|---|---|"])
    for (_, row), pf in zip(fl.iterrows(), pred):
        md.append(f"| {row['map']} | {100 * sr_llm[row['map']]:.0f}% | {100 * (1 - pf):.0f}% |")
    md.append("")

    # Figure: random scenarios sorted by success, LLM scenarios marked.
    fig, ax = plt.subplots(figsize=(7, 3.4))
    x = np.arange(len(sr_rnd))
    ax.scatter(x, 100 * sr_rnd.values, s=22, color=SERIES[0], label="scenari casuali", zorder=3)
    # scenarios with the same success rate share one marker and one label
    groups = sr_llm.groupby(sr_llm).groups
    for i, (v, maps) in enumerate(sorted(groups.items())):
        pos = np.searchsorted(sr_rnd.values, v) - 0.5
        ax.scatter([pos], [100 * v], s=70, marker="D", color=SERIES[1], edgecolor=SURFACE, linewidth=1.5,
                   zorder=4, label="scenari LLM (Terrenzi)" if i == 0 else None)
        # labels above the points, staggered so that close points do not overlap
        ax.annotate(", ".join(sorted(maps)), (pos, 100 * v), textcoords="offset points",
                    xytext=(0, 22 + 14 * (i % 2)), ha="center", fontsize=8, color=INK,
                    arrowprops=dict(arrowstyle="-", color=INK2, linewidth=0.6, shrinkA=1, shrinkB=5))
    ax.axhline(50, color=INK2, linewidth=0.8, linestyle="--")
    ax.set_ylim(0, 100)
    ax.set_xticks([])
    style(ax, xlabel=f"scenari ordinati per successo ({n_seeds} episodi ciascuno)", ylabel="successo (%)")
    ax.legend(frameon=False, fontsize=9, labelcolor=INK, loc="upper left")
    save(fig, "llm-vs-random")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    df = load()
    md.extend(["# Analisi statistica delle campagne di stress test", "",
               f"Episodi analizzati: {len(df)}. Generato da `analysis/analyze.py`.", ""])
    overview(df)
    baseline(df)
    factorial(df)
    road_elements(df)
    random_campaign(df)
    policies(df)
    telemetry_section()
    fleet_section()
    fleet_spread_section()
    llm_section()
    (OUT / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
