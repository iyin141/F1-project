"""Forecast engine, rolling-origin evaluation of the simulator, tuning, and the power check.

forecast()      one race from the races strictly before it: pace fit + bootstrap, hazards, kappa, simulations in three
                modes, Chaos Point with a model-doubt band (spread of the per-bootstrap Chaos Points).
evaluate()      rolling origin: every race of the scored seasons is forecast from its past only and scored
                (log score, RPS) in each mode; paired tests on-vs-off and on-vs-grid. `validated` is the gate the
                review accepted: Chaos Point counts only if chaos-on beats chaos-off.
tune()          picks pace parameters on tuning seasons (default 2022: the rule-change jump is tuned there), so the test
                seasons (2023 on) are never used to choose them.
power_check()   synthetic seasons with a known chaos effect: how often would a backtest of this many races detect it?
                Answers open question (b) before anyone trusts a "not significant" or a "validated".
"""
import itertools
import logging

import numpy as np

from . import history as H
from . import pace as P
from . import scoring as SC
from . import simulate as S

logger = logging.getLogger(__name__)
MODES = ("on", "off", "grid")
GRID_ONLY = P.PaceParams(ridge=1e4)  # abilities pinned at 0: strengths = beta * -log(grid)


def _counts(hist):
    c = H.Counts()
    for r in hist:
        c.update(r)
    return c


def _concat(parts):
    return S.SimResult(parts[0].codes, np.vstack([p.rank for p in parts]), np.vstack([p.finished for p in parts]),
                       np.vstack([p.fpos for p in parts]), np.concatenate([p.neut for p in parts]))


def forecast(hist, target, params=P.PaceParams(), n_boot=10, n_sims=S.N_SIMS, seed=0, modes=MODES, kappa=None) -> dict:
    """Needs a grid on `target` (post-qualifying or a finished race). Returns sims per mode and the Chaos Point."""
    if not S.has_grid(target):
        return {"status": "awaiting_grid"}
    counts = _counts(hist)
    base = P.fit(hist, params)
    fits = P.bootstrap(hist, params, n_boot, seed, base)
    hz = S.fit_hazards(hist)
    if kappa is None:
        hz.kappa = S.fit_kappa(hist, {H.race_key(r): base.strengths(r) for r in hist}, hz)
    else:
        hz.kappa = kappa
    rates = S.driver_rates(counts, target)
    laps = counts.scheduled_laps(target["circuit"]) or target.get("total_laps")
    per = max(50, n_sims // len(fits))
    sims, cps = {}, []
    for mode in modes:
        if mode == "grid":
            g = P.fit(hist, GRID_ONLY)
            sims[mode] = S.simulate(target, S.grid_strengths(target, g.beta), hz, mode="grid", n=n_sims, seed=seed, total_laps=laps)
            continue
        parts = [S.simulate(target, f.strengths(target), hz, rates, mode=mode, n=per, seed=seed + i, total_laps=laps)
                 for i, f in enumerate(fits)]
        sims[mode] = _concat(parts)
        sims[f"_{mode}_parts"] = parts
    if "on" in sims and "off" in sims:
        cps = [a.spread() - b.spread() for a, b in zip(sims["_on_parts"], sims["_off_parts"])]
    for k in [k for k in sims if k.startswith("_")]:
        sims.pop(k)
    out = {"status": "ok", "sims": sims, "hazards": hz, "pace": base, "scheduled_laps": laps}
    if cps:
        cp = sims["on"].spread() - sims["off"].spread()
        out["chaos_point"] = {"value": round(cp, 3), "p10": round(float(np.percentile(cps, 10)), 3),
                              "p90": round(float(np.percentile(cps, 90)), 3),
                              "spread_on": round(sims["on"].spread(), 3), "spread_off": round(sims["off"].spread(), 3),
                              "unit": "positions of extra spread in the finishing order, chaos on minus chaos off"}
    return out


def evaluate(races, seasons, params=P.PaceParams(), n_boot=3, n_sims=1500, seed=0, min_history=20) -> dict:
    """Rolling origin over every race of `seasons`. Each race is forecast from races strictly before it."""
    rows = []
    for i, r in enumerate(races):
        if r["year"] not in seasons or i < min_history:
            continue
        fc = forecast(races[:i], r, params, n_boot=n_boot, n_sims=n_sims, seed=seed + i)
        if fc["status"] != "ok":
            continue
        row = {"year": r["year"], "round": r["round"], "chaos_point": fc["chaos_point"]["value"]}
        for mode in MODES:
            sc = SC.race_scores(fc["sims"][mode].position_dist(), r)
            if sc is None:
                break
            row[mode] = sc
        else:
            rows.append(row)
    return summarize(rows)


def summarize(rows) -> dict:
    out = {"races": len(rows), "rows": rows}
    if not rows:
        out.update({"validated": False, "verdict": "no races scored"})
        return out
    for mode in MODES:
        out[f"mean_log_score_{mode}"] = round(float(np.mean([r[mode]["log_score"] for r in rows])), 5)
        out[f"mean_rps_{mode}"] = round(float(np.mean([r[mode]["rps"] for r in rows])), 5)
    ls = {m: [r[m]["log_score"] for r in rows] for m in MODES}
    out["on_vs_off"] = SC.dm_test(ls["on"], ls["off"])
    out["on_vs_grid"] = SC.dm_test(ls["on"], ls["grid"])
    out["off_vs_grid"] = SC.dm_test(ls["off"], ls["grid"])
    t = out["on_vs_off"]
    out["validated"] = bool(t["p_one_sided"] is not None and t["mean_diff"] > 0 and t["p_one_sided"] < 0.05)
    out["verdict"] = (f"chaos on beat chaos off in {t.get('wins', 0)} of {t['n']} races; mean log-score gain "
                      f"{t['mean_diff']:.4f} per driver, one-sided p = {t['p_one_sided']}"
                      if t["p_one_sided"] is not None else "too few races for a paired test")
    return out


TUNE_GRID = {"half_life": (20.0, 40.0, 80.0), "jump_sd": (0.5, 1.0, 2.0)}


def tune(races, tune_seasons=(2022,), grid=None, **kw) -> tuple[P.PaceParams, list]:
    """Best pace parameters by chaos-on mean log score over `tune_seasons` (rolling origin inside them)."""
    grid = grid or TUNE_GRID
    tried = []
    for hl, js in itertools.product(grid["half_life"], grid["jump_sd"]):
        p = P.PaceParams(half_life=hl, jump_sd=js)
        res = evaluate(races, set(tune_seasons), p, **kw)
        tried.append({"params": p.as_dict(), "mean_log_score_on": res.get("mean_log_score_on"), "races": res["races"]})
    scored = [t for t in tried if t["mean_log_score_on"] is not None]
    if not scored:
        return P.PaceParams(), tried
    best = max(scored, key=lambda t: t["mean_log_score_on"])
    return P.PaceParams(**best["params"]), tried


# ---- power check --------------------------------------------------------------------------------------------------

def _synthetic_race(rng, D, year=2024):
    return {"year": year, "round": 1, "circuit": "synthetic", "total_laps": 60,
            "drivers": {f"D{j:02d}": {"team": f"T{j // 2}", "cid": f"t{j // 2}", "grid": j + 1} for j in range(D)}}


def power_check(n_races=180, D=20, kappa=0.75, n_bar=1.3, bg=0.8, q=0.5, field_dnf=0.09, rate_spread=3.0,
                reps=30, n_sims=800, seed=0) -> dict:
    """Plant a known chaos effect (kappa, heterogeneous retirement rates) in `n_races` synthetic races, score the true
    chaos-on model against chaos-off with the same pace, and count how often the paired test finds it (p < 0.05).
    `rate_spread` widens the gap between the most and least reliable cars."""
    rng = np.random.default_rng(seed)
    hz = S.Hazards(field_dnf=field_dnf, lap1={b: (2.0, 60.0) for *_, b in S.BANDS}, lap1_share=0.3, q=q,
                   bg_rate={"synthetic": bg, "": bg}, n_bar=n_bar, kappa=kappa)
    detected, gains = 0, []
    for rep in range(reps):
        on_ls, off_ls = [], []
        for k in range(n_races):
            race = _synthetic_race(rng, D)
            strengths = {c: float(x) for c, x in zip(race["drivers"], np.sort(rng.normal(0, 1, D))[::-1])}
            mech = np.clip(rng.lognormal(np.log(field_dnf * 0.6), np.log(rate_spread) / 2, D), 0.005, 0.5)
            rates = {c: {"mech": (m * 200, (1 - m) * 200), "inc": (0.03 * 200, 0.97 * 200)} for c, m in zip(race["drivers"], mech)}
            truth = S.simulate(race, strengths, hz, rates, mode="on", n=1, seed=int(rng.integers(1 << 30)))
            for j, c in enumerate(truth.codes):
                d = race["drivers"][c]
                d["outcome"] = "finish" if truth.finished[0, j] else "dnf"
                d["finish"] = int(truth.fpos[0, j]) if truth.finished[0, j] else None
                d["laps"] = 60 if truth.finished[0, j] else 0
            s_on = S.simulate(race, strengths, hz, rates, mode="on", n=n_sims, seed=k)
            s_off = S.simulate(race, strengths, hz, rates, mode="off", n=n_sims, seed=k)
            on_ls.append(SC.race_scores(s_on.position_dist(), race)["log_score"])
            off_ls.append(SC.race_scores(s_off.position_dist(), race)["log_score"])
        t = SC.dm_test(on_ls, off_ls)
        gains.append(t["mean_diff"])
        detected += int(t["p_one_sided"] is not None and t["mean_diff"] > 0 and t["p_one_sided"] < 0.05)
    return {"n_races": n_races, "reps": reps, "power": detected / reps, "mean_gain": float(np.mean(gains)),
            "settings": {"kappa": kappa, "n_bar": n_bar, "bg": bg, "q": q, "field_dnf": field_dnf, "rate_spread": rate_spread}}


def power_settings_from_history(races) -> dict:
    """The real data's chaos strength, for power_check: kappa, mean neutralisations, background rate, q, field DNF."""
    if len(races) < 20:
        return {}
    hz = S.fit_hazards(races)
    base = P.fit(races)
    kappa = S.fit_kappa(races, {H.race_key(r): base.strengths(r) for r in races}, hz)
    return {"kappa": round(kappa, 3), "n_bar": round(hz.n_bar, 3), "bg": round(hz.bg_rate.get("", 0.0), 3),
            "q": round(hz.q, 3), "field_dnf": round(hz.field_dnf, 3)}
