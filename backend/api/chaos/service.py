"""Payload builders for the chaos endpoints (no HTTP here). All numbers come from stored ModelRuns / ChaosPredictions
and stored labels; nothing is computed live except cheap comparisons against the history.

payload_version 2 (2026-12-22 rebuild): every race payload says when its forecast was made (`forecast.stage`) and
carries a `chaos_point` block from the race simulator. `chaos_index` keeps its v1 meaning (expected disruptive events)
so existing clients keep working; Chaos Point is the new headline, in positions, with a percentile and a `validated`
flag that is false until the rolling backtest shows chaos-on beating chaos-off."""
import os
from types import SimpleNamespace

from scipy.stats import beta as beta_dist

from api.models import RaceResultData

from . import history as H
from .models import CircuitProfile, ChaosPrediction, ModelRun

WINDOW = 5
AUTO, KUMO_CAL, KUMO_RAW, BASELINE = "auto", "kumo_calibrated", "kumo", "baseline"
MODEL_CHOICES = {AUTO: None, KUMO_CAL: "kumo_tabular_calibrated", KUMO_RAW: "kumo_tabular", BASELINE: "beta_binomial"}
PAYLOAD_VERSION = 2
SIM_MODEL, ROLLING_MODEL = "chaos_sim", "chaos_rolling"


def auto_order() -> tuple:
    """Kumo is no longer served by default (its backtest was not the served model, and it never calibrated).
    CHAOS_SERVE_KUMO=1 restores v1's order as a rollback switch. Raw Kumo is only ever served when asked for."""
    if os.environ.get("CHAOS_SERVE_KUMO", "").strip().lower() in ("1", "true", "yes", "on"):
        return ("kumo_tabular_calibrated", "beta_binomial")
    return ("beta_binomial",)
INDEX_TARGETS = ("sc_vsc_red", "dnf_mechanical", "dnf_incident")  # "disruptive": slow and unlucky stops are shown, not summed
LABELS = {"sc_vsc_red": "Safety car, VSC or red flag", "dnf_mechanical": "Mechanical retirement",
          "dnf_incident": "Accident or collision retirement", "slow_stop": "Slow pit stop", "unlucky_stop": "Unlucky pit stop (stop then SC/VSC)"}


class ParamError(ValueError):
    pass


class NotFound(LookupError):
    pass


# ---- params -------------------------------------------------------------------------------------------------------------

def parse_race(year, rnd):
    if not 1950 <= year <= 2100 or not 1 <= rnd <= 40:
        raise ParamError("year must be 1950-2100 and round 1-40")
    return year, rnd


def parse_model(raw) -> str:
    v = (raw or AUTO).strip().lower()
    if v not in MODEL_CHOICES:
        raise ParamError(f"model must be one of {', '.join(MODEL_CHOICES)}")
    return v


def parse_target(raw, allowed) -> str:
    v = (raw or allowed[0]).strip().lower()
    if v not in allowed:
        raise ParamError(f"target must be one of {', '.join(allowed)}")
    return v


def parse_driver(code) -> str:
    c = (code or "").strip().upper()
    if len(c) != 3 or not c.isalpha():
        raise ParamError("driver code must be 3 letters")
    return c


# ---- run selection --------------------------------------------------------------------------------------------------------

def has_history(year, rnd) -> bool:
    from django.db.models import Q

    return RaceResultData.objects.filter(session="R").filter(Q(year__lt=year) | Q(year=year, round_number__lt=rnd)).exists()


def select_run(year, rnd, choice=AUTO):
    """-> (run, block) or (None, None). Never silent: `block` always names the model served and why."""
    key = f"{year}-{rnd:02d}"
    if choice != AUTO:
        run = ModelRun.objects.filter(model=MODEL_CHOICES[choice], race_key=key).first()
        return (run, model_block(run, forced=True)) if run else (None, None)
    for m in auto_order():
        run = ModelRun.objects.filter(model=m, race_key=key).first()
        if run:
            return run, model_block(run, forced=False)
    return None, None


def model_block(run, forced) -> dict:
    cal = run.metrics.get("calibrated")
    if run.model == "kumo_tabular_calibrated":
        calibration = "logistic" if cal else "identity (too little backtest history: raw Kumo probabilities)"
    elif run.model == "kumo_tabular":
        calibration = "none (raw Kumo probabilities)"
    else:
        calibration = "none (Beta-Binomial posterior)"
    fallback = (not forced) and run.model == "beta_binomial" and "kumo_tabular_calibrated" in auto_order()
    return {"model": run.model, "size": run.size, "run_id": run.id, "race_key": run.race_key, "context_rows": run.context_rows,
            "calibration": calibration, "calibrated": bool(cal) and run.model == "kumo_tabular_calibrated",
            "is_fallback": fallback,
            "fallback_reason": "no calibrated Kumo run exists for this race (Kumo disabled or not run yet); baseline served" if fallback else None,
            "selected_by": "request" if forced else ("default order: calibrated Kumo, then baseline" if len(auto_order()) > 1
                                                     else "default: Beta-Binomial baseline (Kumo only when asked for)"),
            "interval": run.metrics.get("interval", "beta_posterior_p10_p90"), "updated": run.created_at.isoformat()}


def predictions(run) -> dict:
    """{scope: {entity: {target: {probability, p10, p90}}}}"""
    out = {}
    for p in ChaosPrediction.objects.filter(model_run=run):
        out.setdefault(p.scope, {}).setdefault(p.entity, {})[p.target] = {
            "probability": round(p.probability, 5), "p10": round(p.p10, 5), "p90": round(p.p90, 5)}
    return out


def _meta(year, rnd, target) -> dict:
    return {"year": year, "round": rnd, "circuit": target["circuit"] if target else None,
            "circuit_type": target["ctype"] if target else None}


# ---- race ---------------------------------------------------------------------------------------------------------------------

def _expected(preds) -> dict:
    """Expected number of events per target, from the same run's per-entity probabilities. sc_vsc_red = sum over lap
    windows (expected neutralised windows, close to the number of neutralisations); driver targets = sum over drivers.
    Falls back to the race-level probability, and says so, when a scope is missing for a target."""
    race = preds.get("race", {}).get("", {})
    out = {}
    for t in race:
        scope = "lap_window" if t == "sc_vsc_red" else "driver"
        ents = [v[t] for v in preds.get(scope, {}).values() if t in v]
        if ents:
            out[t] = {"value": sum(e["probability"] for e in ents), "p10": sum(e["p10"] for e in ents),
                      "p90": sum(e["p90"] for e in ents), "source": f"sum of {len(ents)} {'lap windows' if scope == 'lap_window' else 'drivers'}"}
        else:
            out[t] = {"value": race[t]["probability"], "p10": race[t]["p10"], "p90": race[t]["p90"], "source": "race-level probability (at least one)"}
    return out


def _factors(year, rnd, race_preds, top=5) -> list[dict]:
    hist, target = H.target_race(year, rnd)
    if not hist or target is None:
        return []
    counts = H.Counts()
    for r in hist:
        counts.update(r)
    chain = H.race_chain(target)
    out = []
    for t, p in race_preds.items():
        glob = counts.rate("race", t, chain[:1])[0]
        typ = counts.rate("race", t, chain[:2])[0] if target["ctype"] else None
        k, n = counts.c.get(("race", t, "c", target["circuit"]), (0, 0))
        ref, ref_name = (typ, f"{target['ctype']} circuits") if typ is not None else (glob, "all circuits")
        d = p["probability"] - ref
        out.append({"target": t, "label": LABELS.get(t, t), "predicted": p["probability"], "reference": round(ref, 4),
                    "reference_name": ref_name, "difference": round(d, 4), "direction": "higher" if d > 0 else "lower",
                    "circuit_history": {"races_with_event": k, "races": n},
                    "text": f"{LABELS.get(t, t)}: {p['probability']:.0%} here vs {ref:.0%} typical for {ref_name}"
                            + (f"; happened in {k} of {n} past races at this circuit" if n else "; no past races at this circuit")})
    return sorted(out, key=lambda f: -abs(f["difference"]))[:top]


# ---- simulator (v2) ---------------------------------------------------------------------------------------------------

def sim_run(year, rnd):
    """The forecast to show: the frozen post-qualifying one if it exists (what was really predicted), else the
    post-race hindcast."""
    key = f"{year}-{rnd:02d}"
    for stage in ("post_qualifying", "post_race"):
        run = ModelRun.objects.filter(model=SIM_MODEL, size=stage, race_key=key).first()
        if run:
            return run
    return None


def _latest_rolling():
    return ModelRun.objects.filter(model=ROLLING_MODEL).order_by("-created_at", "-id").first()


def _pool(exclude_key) -> list[float]:
    """Raw Chaos Point of every other race with a simulator run (one per race, post-qualifying preferred)."""
    best = {}
    for key, stage, m in ModelRun.objects.filter(model=SIM_MODEL).exclude(race_key=exclude_key).values_list("race_key", "size", "metrics"):
        cp = ((m or {}).get("chaos_point") or {}).get("value")
        if cp is not None and (key not in best or stage == "post_qualifying"):
            best[key] = cp
    return list(best.values())


MIN_POOL = 10


def _percentile(value, exclude_key) -> dict:
    """Share of other races' raw Chaos Points below this one."""
    vals = _pool(exclude_key)
    if len(vals) < MIN_POOL:
        return {"percentile": None, "of_races": len(vals), "note": f"needs at least {MIN_POOL} other forecast races"}
    return {"percentile": round(100 * sum(v < value for v in vals) / len(vals)), "of_races": len(vals),
            "note": f"more chaotic than this share of {len(vals)} forecast races"}


def _centred(cp, exclude_key) -> dict:
    """The raw score (spread with chaos on minus chaos off) is below zero for almost every race by construction: chaos
    off gives every car the field-average retirement risk, and risk spread evenly scatters the order more than the same
    total risk concentrated on the fragile cars. So its zero means nothing and its sign disagreed with the percentile
    (2024 R8: -0.11 but more chaotic than 87% of races). The served value is centred on the typical race (the median
    of other races), so above zero = more chaotic than typical, matching a percentile above 50."""
    raw = cp.get("value")
    vals = sorted(_pool(exclude_key))
    if raw is None or len(vals) < MIN_POOL:
        return {"value": None, "p10": None, "p90": None, "typical_raw": None}
    n = len(vals)
    typical = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
    sh = lambda v: round(v - typical, 3) if v is not None else None  # noqa: E731
    return {"value": sh(raw), "p10": sh(cp.get("p10")), "p90": sh(cp.get("p90")), "typical_raw": round(typical, 3)}


STAGE_NOTES = {"post_qualifying": "forecast made after qualifying, before the start, from the qualifying order (grid penalties are not applied)",
               "post_race": "hindcast: worked out after the race from races before it and the real starting grid, not a forecast made at the time"}


def forecast_block(target) -> dict:
    if target is None:
        return {"stage": None, "grid_source": None, "entry_source": None}
    notes = {"pre_qualifying": "made before qualifying: no grid yet, so finishing positions and Chaos Point wait for it",
             "post_qualifying": "made after qualifying from the qualifying order (grid penalties are not applied)",
             "post_race": "the race has been run"}
    return {"stage": target.get("stage"), "grid_source": target.get("grid_source"),
            "entry_source": target.get("entry_source"), "note": notes.get(target.get("stage"), "")}


def in_schedule(year, rnd) -> bool:
    """False only when a schedule is stored for the year and has no such round (a stored result also counts). v2.0
    built predictions for 2026 R24, a round that does not exist (the stored 2026 schedule lists round 1 twice)."""
    from api.models import SeasonSchedule

    if RaceResultData.objects.filter(year=year, round_number=rnd, session="R").exists():
        return True
    sched = SeasonSchedule.objects.filter(year=year).first()
    if sched is None:
        return True
    return any(r.get("round") == rnd for r in (sched.payload or {}).get("races", []))


def chaos_point_block(year, rnd, target) -> dict:
    run = sim_run(year, rnd)
    roll = _latest_rolling()
    rm = (roll.metrics or {}) if roll else {}
    validation = {"validated": bool(rm.get("validated")), "verdict": rm.get("verdict") or "not evaluated yet (manage.py chaos_rolling)",
                  "evaluated_races": rm.get("races"), "run_id": roll.id if roll else None}
    if run is None:
        status = "awaiting_grid" if target and target.get("stage") == "pre_qualifying" else "not_run"
        return {"status": status, "value": None, "validation": validation}
    m = run.metrics or {}
    cp = m.get("chaos_point") or {}
    c = _centred(cp, run.race_key)
    pct = _percentile(cp.get("value", 0.0), run.race_key)
    direction = None if c["value"] is None else ("more" if c["value"] > 0 else ("less" if c["value"] < 0 else "as"))
    return {"status": "ok", "stage": run.size, "made_at": run.created_at.isoformat(), "run_id": run.id,
            "value": c["value"], "p10": c["p10"], "p90": c["p90"], "direction": direction,
            "unit": "positions of finishing-order spread compared with a typical race (median of the other forecast races)",
            "raw_value": cp.get("value"), "raw_p10": cp.get("p10"), "raw_p90": cp.get("p90"), "typical_raw": c["typical_raw"],
            "raw_unit": cp.get("unit"), "spread_on": cp.get("spread_on"), "spread_off": cp.get("spread_off"),
            **pct, "race": m.get("race", {}), "realised": m.get("realised"), "validation": validation,
            "stage_note": STAGE_NOTES.get(run.size, ""),
            "label": "How much safety cars, crashes and failures are expected to scatter the finishing order, compared with a "
                     "typical race. Read `validation` before treating it as proven."}


def race_payload(year, rnd, run, block) -> dict:
    preds = predictions(run)
    race = preds.get("race", {}).get("", {})
    exp = _expected(preds)
    idx = [t for t in INDEX_TARGETS if t in exp]
    _, target = H.target_race(year, rnd)
    return {"payload_version": PAYLOAD_VERSION, "meta": _meta(year, rnd, target), "forecast": forecast_block(target),
            "chaos_point": chaos_point_block(year, rnd, target), "model": block, "targets": race,
            "chaos_index": round(sum(exp[t]["value"] for t in idx), 4),
            "chaos_index_band": {"p10": round(sum(exp[t]["p10"] for t in idx), 4), "p90": round(sum(exp[t]["p90"] for t in idx), 4),
                                 "note": "sums of per-entity p10/p90: a wide, conservative band, not a joint interval"},
            "index_targets": idx, "expected_events": {t: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in e.items()} for t, e in exp.items()},
            "factors": _factors(year, rnd, race)}


def drivers_payload(year, rnd, run, block) -> dict:
    preds = predictions(run)
    _, target = H.target_race(year, rnd)
    teams = {c: d["team"] for c, d in (target["drivers"].items() if target else [])}
    sim = sim_run(year, rnd)
    pos = ((sim.metrics or {}).get("drivers") or {}) if sim else {}
    rows = [{"driver": c, "team": teams.get(c, ""), "targets": t, "position": pos.get(c)} for c, t in preds.get("driver", {}).items()]
    risk = lambda r: -(r["targets"].get("dnf_mechanical", {"probability": 0})["probability"] + r["targets"].get("dnf_incident", {"probability": 0})["probability"])  # noqa: E731
    return {"payload_version": PAYLOAD_VERSION, "meta": _meta(year, rnd, target), "forecast": forecast_block(target),
            "position_source": {"run_id": sim.id, "stage": sim.size} if sim else None,
            "model": block, "ranked_by": "combined retirement probability, highest first",
            "note": "Unlucky stop is mostly luck and team strategy: a tendency with a wide interval, never a skill rating.",
            "drivers": sorted(rows, key=lambda r: (risk(r), r["driver"]))}


def laps_payload(year, rnd, run, block, target) -> dict:
    preds = predictions(run)
    _, race = H.target_race(year, rnd)
    total = race["total_laps"] if race else None
    wins = sorted(((int(e[1:]), v) for e, v in preds.get("lap_window", {}).items()))
    windows = [{"window": w, "lap_start": (w - 1) * WINDOW + 1, "lap_end": min(w * WINDOW, total) if total else w * WINDOW, "targets": v}
               for w, v in wins]
    return {"meta": {**_meta(year, rnd, race), "window_size": WINDOW, "total_laps": total,
                     "total_laps_note": "latest known race length: the median of past races until this race has run"},
            "model": block, "target": target,
            "strip": [(w["targets"].get(target) or {}).get("probability") for w in windows], "windows": windows}


# ---- circuit history / driver profile / model ---------------------------------------------------------------------------------

def circuit_list() -> dict:
    """Every circuit the matcher knows (seed overlaid with stored profiles), so clients need not guess slugs."""
    from .circuits import load_index

    stored = set(CircuitProfile.objects.values_list("slug", flat=True))
    rows = [{"slug": p["slug"], "name": p.get("name"), "type": p.get("circuit_type"), "aliases": p.get("locations", []),
             "circuit_key": p.get("circuit_key"), "length_m": p.get("length_m"), "corners": p.get("corners"),
             "stored": p["slug"] in stored} for p in load_index().profiles.values()]
    return {"count": len(rows), "history_url": "/api/chaos/circuits/<slug>/history/", "circuits": sorted(rows, key=lambda r: r["slug"])}


def circuit_history(slug) -> dict:
    from .circuits import load_index

    prof_d = load_index().profiles.get(slug.lower())
    if prof_d is None:
        raise NotFound(f"unknown circuit '{slug}': list the known slugs at /api/chaos/circuits/")
    prof = SimpleNamespace(**{k: prof_d.get(k) for k in ("slug", "name", "circuit_type", "length_m", "corners", "wall_proximity", "overtaking_index", "elevation_range_m")})
    rows = _circuit_rows([r for r in H.load_races() if r["circuit"] == prof.slug])
    return {"circuit": {"slug": prof.slug, "name": prof.name, "type": prof.circuit_type, "length_m": prof.length_m, "corners": prof.corners,
                        "wall_proximity": prof.wall_proximity, "overtaking_index": prof.overtaking_index, "elevation_range_m": prof.elevation_range_m},
            "summary": _circuit_summary(rows), "races": rows}


def _circuit_rows(races) -> list[dict]:
    rows = []
    for r in races:
        ev = r["events"]
        a = r["agg"]["race"]
        rows.append({"year": r["year"], "round": r["round"],
                     "safety_cars": sum(e["type"] == "sc" for e in ev), "vscs": sum(e["type"] == "vsc" for e in ev),
                     "red_flags": sum(e["type"] == "red_flag" for e in ev),
                     "neutralisation_laps": [e["lap"] for e in ev if e["lap"] is not None],
                     "dnf_mechanical": a["dnf_mechanical"], "dnf_incident": a["dnf_incident"],
                     "slow_stops": a["slow_stop"], "unlucky_stops": a["unlucky_stop"]})
    return rows


def _circuit_summary(rows) -> dict:
    n = len(rows)
    share = lambda f: round(sum(1 for r in rows if f(r)) / n, 4) if n else None  # noqa: E731
    mean = lambda k: round(sum(r[k] for r in rows) / n, 3) if n else None  # noqa: E731
    return {"races": n, "safety_car_rate": share(lambda r: r["safety_cars"]), "vsc_rate": share(lambda r: r["vscs"]),
            "red_flag_rate": share(lambda r: r["red_flags"]),
            "any_neutralisation_rate": share(lambda r: r["safety_cars"] or r["vscs"] or r["red_flags"]),
            "mean_mechanical_dnfs": mean("dnf_mechanical"), "mean_incident_dnfs": mean("dnf_incident")}


def circuits_summary() -> dict:
    """History rates of every known circuit in one response (the per-circuit history endpoint without the race rows)."""
    from .circuits import load_index

    by = {}
    for r in H.load_races():
        by.setdefault(r["circuit"], []).append(r)
    profiles = load_index().profiles
    out = [{"slug": slug, "name": p.get("name"), "type": p.get("circuit_type"), "summary": _circuit_summary(_circuit_rows(by.get(slug, [])))}
           for slug, p in sorted(profiles.items())]
    unmatched = sorted(c for c in by if c not in profiles)
    return {"count": len(out), "circuits": out, "unmatched_circuits": unmatched,
            "note": "rates are the share of that circuit's stored races with the event; mean_* are per race; circuits with no races have races=0 and null rates"}


def driver_profile(code) -> dict:
    races = [r for r in H.load_races() if code in r["drivers"]]
    if not races:
        raise NotFound(f"no stored races for driver '{code}'")
    counts = H.Counts()
    for r in H.load_races():
        counts.update(r)
    team, year = races[-1]["drivers"][code]["team"], races[-1]["year"]
    out = {}
    for t in H.DRIVER_TARGETS:
        chain = H.drv_chain(code, team, t, year)
        p, a, b, _ = counts.rate("drv", t, chain)
        k, n = counts.c.get(("drv", t) + chain[-1], (0, 0))
        out[t] = {"label": LABELS[t], "tendency": round(p, 4), "p10": round(min(p, float(beta_dist.ppf(0.10, a, b))), 4),
                  "p90": round(max(p, float(beta_dist.ppf(0.90, a, b))), 4), "races_with_event": k, "races": n,
                  "level": "team" if chain[-1][0] == "team" else "driver"}
    return {"driver": code, "last_team": team, "seasons": sorted({r["year"] for r in races}), "races": len(races),
            "label": "Tendencies, not skill ratings: shrunk toward the team and field average; read the interval, which is wide for few races. "
                     "Mechanical retirements are the car's: that row is the team's record (level: team), shared by both drivers.",
            "tendencies": out}


def _calibration_label(cal: dict) -> str:
    """ModelRun.calibration is a dict of per-cell fits ({"race|x": {"method": ...}}); the API reports its distinct methods as text."""
    methods = sorted({v.get("method") for v in (cal or {}).values() if isinstance(v, dict) and v.get("method")})
    return ", ".join(methods) if methods else "none fitted"


def _run_row(run) -> dict:
    m = run.metrics or {}
    return {"id": run.id, "model": run.model, "size": run.size, "race_key": run.race_key, "context_rows": run.context_rows, "git_sha": run.git_sha,
            "updated": run.created_at.isoformat(), "calibrated": m.get("calibrated"), "interval": m.get("interval"),
            "calibration": _calibration_label(run.calibration) if run.model.startswith("kumo") else None}


def model_page() -> dict:
    current = []
    for m in ("kumo_tabular_calibrated", "kumo_tabular", "beta_binomial", SIM_MODEL):
        run = ModelRun.objects.filter(model=m).order_by("-created_at", "-id").first()
        if run:
            current.append(_run_row(run))
    bt = ModelRun.objects.filter(model="backtest").order_by("-created_at", "-id").first()
    backtest = None
    if bt:
        m = bt.metrics
        backtest = {"run_id": bt.id, "seasons": m.get("seasons"), "models": m.get("models"), "skipped_models": m.get("skipped_models"),
                    "prior_strength": m.get("prior_strength"), "canada_check": m.get("canada_check"), "races": m.get("races"),
                    "results": {mod: {cell: v["overall"] for cell, v in cells.items()} for mod, cells in (m.get("results") or {}).items()},
                    "per_season": {mod: {cell: v.get("per_season", {}) for cell, v in cells.items()} for mod, cells in (m.get("results") or {}).items()},
                    "note": "overall = pooled rolling-origin predictions (train on earlier seasons, score the next); bins are the 10-bin reliability table"}
    roll = _latest_rolling()
    simulator = None
    if roll:
        m = roll.metrics or {}
        simulator = {"run_id": roll.id, "seasons": m.get("seasons"), "races": m.get("races"), "validated": m.get("validated"),
                     "verdict": m.get("verdict"), "params": m.get("params"),
                     **{k: m.get(k) for k in m if k.startswith("mean_") or k.endswith("_vs_off") or k.endswith("_vs_grid")}}
    return {"current_runs": current, "backtest": backtest, "simulator": simulator}
