"""Numeric feature tables (race / driver / lap_window) from race dicts (see history.py). Leakage-free: a race's
features come from the tally of strictly earlier races; the race is added only after its rows are built.

Column groups are returned in the FeatureSet meta: `id` (strings/keys, not for the model), `target` (y_*),
`live_only` (known only once the race is running, e.g. a restart in this window), the rest are model features.

v2 (2026-12-22 rebuild): no race-day weather (it was measured during the race being predicted, and live rows had none);
`circ_rain_rate` from earlier races replaces it. `total_laps` is the race length expected from earlier races, not the
laps actually run (a shortened race gave itself away). `model_columns` is the one list of model inputs, shared by the
backtest and the served model, so both see the same columns (`year` is dropped in both)."""
import pandas as pd

from . import history as H

FEATURE_VERSION = "2"
MAX_ROWS, MAX_COLS = 60_000, 100  # Kumo Tabular pretraining scope
ERA_YEAR = 2022
ERA_2026 = 2026
DROP_FEATURES = ("year",)  # a raw calendar year cannot transfer to a later season; the era flags carry the rule changes
TYPES = ("street", "hybrid", "permanent")
PROFILE = ("length_m", "corners", "wall_proximity", "overtaking_index", "elevation_range_m")
WEATHER = ("circ_rain_rate",)  # history only; race-day weather means were a leak (v1)


def _static(race, counts) -> dict:
    ch = H.race_chain(race)
    sched = counts.scheduled_laps(race["circuit"])
    f = {"year": race["year"], "round": race["round"], "era_2022": int(race["year"] >= ERA_YEAR),
         "era_2026": int(race["year"] >= ERA_2026), "total_laps": sched, "prior_races": counts.races,
         "circuit_lane_rel": counts.lane_rel(race["circuit"]), "circ_rain_rate": counts.rain_rate(race["circuit"])}
    f.update({f"circuit_is_{t}": (int(race["ctype"] == t) if race["ctype"] else None) for t in TYPES})  # one-hot
    f.update({k: race["profile"].get(k) for k in PROFILE})
    for t in H.RACE_TARGETS:
        f[f"glob_{t}"] = counts.rate("race", t, ch[:1])[0]
        f[f"type_{t}"] = counts.rate("race", t, ch[:2])[0] if race["ctype"] else None
        p, _, _, n = counts.rate("race", t, ch)
        f[f"circ_{t}"] = p
    f["circuit_prior_races"] = counts.rate("race", "sc_vsc_red", ch)[3]
    return f


def _window_flags(race, w) -> dict:
    lo, hi = w["lap_start"], w["lap_end"]
    return {"first_window": int(w["window"] == 1),
            "live_restart_flag": int(any(e["type"] in ("sc", "red_flag") and e.get("end_lap") and lo <= e["end_lap"] <= hi
                                         for e in race["events"]))}


def build_tables(races, no_update=None, m=H.PRIOR_M) -> dict[str, pd.DataFrame]:
    """races: race dicts sorted by (year, round). `no_update(race) -> True` rows are built from the history but never
    added to it (held-out seasons in a backtest). `m` = prior strength."""
    counts = H.Counts(m)
    race_rows, drv_rows, win_rows = [], [], []
    for race in races:
        st, agg = _static(race, counts), race["agg"]
        ids = {"id_year": race["year"], "id_round": race["round"]}
        race_rows.append({**ids, **st, **{f"y_{t}": int(agg["race"][t] > 0) for t in H.RACE_TARGETS}})
        for code, d in race["drivers"].items():
            row = {**ids, "id_driver": code, "id_team": d["team"], **st,
                   "grid": d["grid"], "pit_lane_start": int(d["grid"] == 0), "field_size": len(race["drivers"])}
            for t in H.DRIVER_TARGETS:
                chain = H.drv_chain(code, d["team"], t, race["year"])
                row[f"team_{t}"] = counts.rate("drv", t, chain[:2])[0]
                p, _, _, n = counts.rate("drv", t, chain)
                row[f"drv_{t}"] = p
                row[f"y_{t}"] = int(agg["drivers"].get(code, {}).get(t, 0) > 0)
            row["drv_prior_races"] = counts.rate("drv", "slow_stop", H.drv_chain(code, d["team"], "slow_stop", race["year"]))[3]
            drv_rows.append(row)
        for w in agg["windows"]:
            row = {**ids, "id_window": w["window"], **{k: st[k] for k in ("year", "round", "era_2022", "era_2026", "total_laps", "circuit_lane_rel",
                                                                          *[f"circuit_is_{t}" for t in TYPES], *PROFILE, *WEATHER)},
                   "window": w["window"], "lap_start": w["lap_start"], "lap_end": w["lap_end"],
                   "window_frac": w["lap_start"] / max(1, st["total_laps"] or race["total_laps"]), **_window_flags(race, w)}
            for t in H.RACE_TARGETS:
                wc = H.win_chain(race, w["window"])
                row[f"glob_{t}"] = counts.rate("win", t, wc[:1])[0]
                row[f"type_{t}"] = counts.rate("win", t, wc[:2])[0] if race["ctype"] else None
                row[f"circ_{t}"] = counts.rate("win", t, wc)[0]
                row[f"y_{t}"] = int(w[t] > 0)
            win_rows.append(row)
        if not (no_update and no_update(race)):
            counts.update(race)  # only now: later races see this one, this one never saw itself
    return {k: _numeric(pd.DataFrame(v)) for k, v in (("race", race_rows), ("driver", drv_rows), ("lap_window", win_rows))}


def _numeric(df):
    """All-None columns (unknown traits) come out as object; force every non-id column to float/int with NaN."""
    num = [c for c in df.columns if not c.startswith("id_") or c in ("id_year", "id_round", "id_window")]
    df[num] = df[num].apply(pd.to_numeric)
    return df


def column_groups(df) -> dict:
    cols = list(df.columns)
    ids = [c for c in cols if c.startswith("id_")]
    tg = [c for c in cols if c.startswith("y_")]
    live = [c for c in cols if c == "live_restart_flag"]
    return {"id": ids, "target": tg, "live_only": live,
            "feature": [c for c in cols if c not in ids + tg]}


def model_columns(df) -> list[str]:
    """Model inputs: features minus live-only and dropped columns. Used by the backtest AND run_kumo (v1 served `year`
    to Kumo while the backtest dropped it, so the scored model was not the served one)."""
    g = column_groups(df)
    return [c for c in g["feature"] if c not in g["live_only"] and c not in DROP_FEATURES]


def check_limits(name, df):
    if len(df) > MAX_ROWS or len(df.columns) > MAX_COLS:
        raise ValueError(f"{name}: {len(df)} rows x {len(df.columns)} cols exceeds Kumo scope {MAX_ROWS} x {MAX_COLS}")
