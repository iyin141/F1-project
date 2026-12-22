"""Chaos layer and race simulator (decisions 3 and 6, 2026-12-22).

Each simulated race:
  1. Retirements. Mechanical: the constructor's rate (team level only; split at 2026 for a new power unit). Incident:
     a lap-1 incident by grid band (front / midfield / back; midfield crashes most) plus the driver's later-incident rate.
     Rates are drawn from their Beta posteriors per simulation, so a driver with 3 races spreads wider than one with 100.
  2. Neutralisations (SC, VSC, red). Each incident triggers one with fitted probability q (the one link the review
     accepted), plus a background count from the circuit's history (debris, stranded cars, weather) that is Poisson
     with a rate shrunk toward the field.
  3. Order of the cars still running: Plackett-Luce on pace strengths scaled by tau = kappa ** (n - n_bar), where n is
     the race's neutralisations and n_bar the historical mean. kappa < 1 (fitted) means a race with more
     neutralisations than usual shuffles the order more, and a calm one less.
  4. Classification: finishers in that order, then retirements ordered by laps completed.

Modes (one engine, so the comparison is fair):
  * "on"   - all of the above.
  * "off"  - the pace model alone: every driver retires at the field-average rate (no team, driver, grid or circuit
             detail) and tau = 1. It keeps retirements, so its log score does not collapse to minus infinity on a race
             with DNFs, and "on beats off" is a real test, not a formality (peer-review finding).
  * "grid" - probabilistic "finish = grid": strengths are beta * -log(grid) only, field-average retirements, tau = 1.

Chaos Point (forecast) = mean over drivers of the spread (sd) of the classification rank with chaos on, minus the same
with chaos off, in positions. It only means something if "on" beats "off" in the rolling backtest (rolling.py).
"""
from dataclasses import asdict, dataclass

import numpy as np
from scipy.optimize import minimize_scalar

from . import history as H
from . import lineage as LN
from . import pace as P

BANDS = ((1, 6, "front"), (7, 14, "mid"), (15, 99, "back"))
N_SIMS = 4000


def band_of(grid) -> str:
    g = grid if isinstance(grid, (int, float)) and grid and grid > 0 else 99
    return next(name for lo, hi, name in BANDS if lo <= g <= hi)


@dataclass
class Hazards:
    """Everything the chaos layer needs, fitted from races strictly before the forecast."""
    field_dnf: float            # mean P(retire) per driver-race, mechanical + incident (the "off" rate)
    lap1: dict                  # band -> (a, b) Beta for a lap-1 incident retirement
    lap1_share: float           # share of incident retirements that happen on lap 1
    q: float                    # P(an incident retirement triggers SC / VSC / red within one lap)
    bg_rate: dict               # circuit -> background neutralisations per race (shrunk); "" = field
    n_bar: float                # mean neutralisations per race
    kappa: float = 1.0          # order-shuffle factor per extra neutralisation (fitted by fit_kappa)

    def as_dict(self):
        return asdict(self)


def fit_hazards(hist, m=8.0) -> Hazards:
    """Lap-1 band rates, the incident -> neutralisation link and background neutralisation rates from history."""
    band_k, band_n = {b: 0 for *_, b in BANDS}, {b: 0 for *_, b in BANDS}
    inc_total = inc_lap1 = inc_triggered = 0
    dnf_k = dnf_n = 0
    neut_total, races = 0, 0
    bg = {}
    for r in hist:
        agg = r["agg"]
        races += 1
        neut = r.get("events", [])
        neut_total += len(neut)
        starts = [e["lap"] for e in neut if e.get("lap") is not None]
        inc = r.get("incidents", [])  # [{driver, lap}] incident retirements (history.load_races keeps them)
        trig = 0
        for e in inc:
            inc_total += 1
            if e.get("lap") == 1:
                inc_lap1 += 1
            if e.get("lap") is not None and any(0 <= s - e["lap"] <= 1 for s in starts):
                inc_triggered += 1
                trig += 1
        lap1_drivers = {e["driver"] for e in inc if e.get("lap") == 1}
        for code, d in r["drivers"].items():
            b = band_of(d.get("grid"))
            band_n[b] += 1
            band_k[b] += int(code in lap1_drivers)
            dnf_n += 1
            a = agg["drivers"].get(code, {})
            dnf_k += int(a.get("dnf_mechanical", 0) > 0 or a.get("dnf_incident", 0) > 0)
        c = bg.setdefault(r["circuit"], [0.0, 0])
        c[0] += max(0, len(neut) - trig)
        c[1] += 1
    n_bar = neut_total / races if races else 0.0
    q = (inc_triggered + 1) / (inc_total + 2)
    g_bg = sum(v[0] for v in bg.values()) / races if races else 0.0
    bg_rate = {k: (v[0] + m * g_bg) / (v[1] + m) for k, v in bg.items()}
    bg_rate[""] = g_bg
    g_l1 = (sum(band_k.values()) + 1) / (sum(band_n.values()) + 2)
    lap1 = {b: (m * g_l1 + band_k[b], m * (1 - g_l1) + band_n[b] - band_k[b]) for b in band_k}
    return Hazards(field_dnf=(dnf_k + 1) / (dnf_n + 2), lap1=lap1, lap1_share=(inc_lap1 + 1) / (inc_total + 2),
                   q=q, bg_rate=bg_rate, n_bar=n_bar)


def driver_rates(counts, target_race):
    """{code: {"mech": (a, b), "inc": (a, b)}} Beta posteriors from the running tally (history.Counts)."""
    out = {}
    for code, d in target_race["drivers"].items():
        _, a1, b1, _ = counts.rate("drv", "dnf_mechanical", H.drv_chain(code, d["team"], "dnf_mechanical", target_race["year"]))
        _, a2, b2, _ = counts.rate("drv", "dnf_incident", H.drv_chain(code, d["team"], "dnf_incident", target_race["year"]))
        out[code] = {"mech": (a1, b1), "inc": (a2, b2)}
    return out


def _pl_order_loglik(s, tau):
    """log P(order) for strengths already in finishing order, scaled by tau."""
    x = tau * np.asarray(s, float)
    tail = np.logaddexp.accumulate(x[::-1])[::-1]
    return float((x - tail).sum())


def fit_kappa(hist, fits_by_race, hz, bounds=(0.3, 1.5)) -> float:
    """Max-likelihood kappa: finishing orders of past races under strengths * kappa ** (n - n_bar). `fits_by_race`
    gives a strength dict per race (from a pace fit that did not see that race's result where possible)."""
    data = []
    for r in hist:
        s = fits_by_race.get(H.race_key(r))
        order = P.finish_order(r)
        if s is None or len(order) < 2:
            continue
        data.append(([s[c] for c in order], len(r.get("events", [])) - hz.n_bar))
    if not data:
        return 1.0
    f = lambda k: -sum(_pl_order_loglik(s, k ** dn) for s, dn in data)  # noqa: E731
    return float(minimize_scalar(f, bounds=bounds, method="bounded").x)


@dataclass
class SimResult:
    codes: list
    rank: np.ndarray        # (N, D) classification rank 1..D
    finished: np.ndarray    # (N, D) bool
    fpos: np.ndarray        # (N, D) position among finishers (1..), 0 for a retirement
    neut: np.ndarray        # (N,) neutralisations

    def spread(self) -> float:
        return float(self.rank.std(axis=0).mean())

    def position_dist(self, alpha=0.5) -> dict:
        """{code: [P(P1), ..., P(PD), P(DNF)]} with additive smoothing so no outcome has probability 0."""
        N, D = self.rank.shape
        out = {}
        for j, c in enumerate(self.codes):
            cnt = np.bincount(np.where(self.finished[:, j], self.fpos[:, j] - 1, D), minlength=D + 1)[: D + 1]
            out[c] = list((cnt + alpha) / (N + alpha * (D + 1)))
        return out


def simulate(race, strengths, hz, rates=None, mode="on", n=N_SIMS, seed=0, total_laps=None) -> SimResult:
    """`strengths` {code: float} (pace for on/off, grid-only for grid); `rates` from driver_rates (needed for "on")."""
    rng = np.random.default_rng(seed)
    codes = list(race["drivers"])
    D = len(codes)
    L = int(total_laps or race.get("total_laps") or 60)
    s = np.array([strengths[c] for c in codes])
    if mode == "on":
        mech = np.stack([rng.beta(*rates[c]["mech"], size=n) for c in codes], axis=1)
        inc = np.stack([rng.beta(*rates[c]["inc"], size=n) for c in codes], axis=1) * (1 - hz.lap1_share)
        l1 = np.stack([rng.beta(*hz.lap1[band_of(race["drivers"][c].get("grid"))], size=n) for c in codes], axis=1)
        dnf_mech = rng.random((n, D)) < mech
        dnf_l1 = rng.random((n, D)) < l1
        dnf_inc = rng.random((n, D)) < inc
        lap = np.full((n, D), L + 1)
        lap = np.where(dnf_mech, rng.integers(1, L + 1, (n, D)), lap)
        lap = np.where(dnf_inc, np.minimum(lap, rng.integers(2, L + 1, (n, D))), lap)
        lap = np.where(dnf_l1, 1, lap)
        incidents = (dnf_l1 | (dnf_inc & (lap > 1))).sum(axis=1)
        bg = hz.bg_rate.get(race["circuit"], hz.bg_rate.get("", 0.0))
        neut = rng.binomial(incidents, hz.q) + rng.poisson(bg, n)
        tau = hz.kappa ** (neut - hz.n_bar)
    else:
        dnf = rng.random((n, D)) < hz.field_dnf
        lap = np.where(dnf, rng.integers(1, L + 1, (n, D)), L + 1)
        neut = np.zeros(n, int)
        tau = np.ones(n)
    finished = lap > L
    key = tau[:, None] * s[None, :] + rng.gumbel(size=(n, D))  # Gumbel-max: sorting gives a Plackett-Luce draw
    # finishers first (by key), then retirements by laps completed, ties broken at random
    sort_key = np.where(finished, 1e6 + key, lap + rng.random((n, D)))
    order = np.argsort(-sort_key, axis=1)
    rank = np.empty((n, D), int)
    np.put_along_axis(rank, order, np.arange(1, D + 1)[None, :].repeat(n, 0), axis=1)
    fpos = np.where(finished, rank, 0)
    return SimResult(codes, rank, finished, fpos, neut)


def realised(race, sim_off: SimResult) -> dict | None:
    """After the race: how surprising the actual classification was under the pace-only model. `surprise` = mean
    |actual rank - expected rank| in positions; `percentile` = share of chaos-off simulations that were less surprising."""
    D = len(sim_off.codes)
    fin = P.finish_order(race)
    dnfs = sorted((c for c, d in race["drivers"].items() if d.get("outcome") == "dnf"),
                  key=lambda c: -(race["drivers"][c].get("laps") or 0))
    actual = {c: i + 1 for i, c in enumerate(fin + dnfs)}
    keep = [j for j, c in enumerate(sim_off.codes) if c in actual]
    if len(keep) < 2:
        return None
    exp = sim_off.rank[:, keep].mean(axis=0)
    act = np.array([actual[sim_off.codes[j]] for j in keep])
    surprise = float(np.abs(act - exp).mean())
    sims = np.abs(sim_off.rank[:, keep] - exp[None, :]).mean(axis=1)
    return {"surprise_positions": round(surprise, 3), "percentile": round(float((sims < surprise).mean()), 3),
            "drivers_scored": len(keep), "field": D}


def grid_strengths(race, beta) -> dict:
    n = len(race["drivers"])
    return {c: beta * P.grid_term(d.get("grid"), n) for c, d in race["drivers"].items()}


def has_grid(race) -> bool:
    return any(isinstance(d.get("grid"), int) and d.get("grid", 0) > 0 for d in race["drivers"].values())


def constructor_ids(race):
    return {c: d.get("cid") or LN.constructor_id(d.get("team")) for c, d in race["drivers"].items()}
