"""Pace layer: a weighted Plackett-Luce (rank-ordered logit) fit of race finishing orders (decision 1, 2026-12-22).

strength(driver in race) = beta * (-log grid) + d[driver] + c[constructor] + era steps of that constructor

* Constructor identity is the lineage id (lineage.py), so renamed teams keep their history.
* Rule changes (decision 2): a constructor's ability takes one extra random-walk step at 2022 and another at 2026.
  Each step is a free parameter with a Gaussian penalty of standard deviation `jump_sd`, one fixed number for both
  boundaries ("tuned on 2022, checked on 2026"). Driver ability carries over unchanged.
* Recent races count more: weight 0.5 ** (races ago / half_life).
* Small data: drivers and constructors are pulled toward 0 (the field average) by a ridge penalty, which is what lets a
  rookie or a new team start at the average instead of at an extreme.
* Retirements: only finishers are ranked. Under Plackett-Luce the order of any subset of drivers follows the same model
  with the same strengths (Luce's choice axiom), so ranking finishers only is consistent IF retiring has nothing to do
  with pace. It partly does (lap-1 crashes cluster in the midfield); the simulator models lap-1 incidents by grid band
  for that reason. Disqualified and non-starting drivers are left out.
* Uncertainty: refits on races resampled within each season (`bootstrap`), so model doubt is carried into the simulator.

Everything here is numpy/scipy: one fit over ~180 races takes well under a second (padded, vectorised likelihood).
"""
from dataclasses import asdict, dataclass

import numpy as np
from scipy.optimize import minimize

from . import lineage as LN


@dataclass(frozen=True)
class PaceParams:
    half_life: float = 40.0   # races; ~two seasons
    ridge: float = 1.0        # penalty on driver and constructor abilities (prior sd = 1 / sqrt(ridge))
    jump_sd: float = 1.0      # prior sd of a constructor's extra step at 2022 and at 2026
    use_grid: bool = True     # grid as an input (decision 1). False = pure ability model

    def as_dict(self):
        return asdict(self)


def grid_term(grid, field_size) -> float:
    """-log(grid). Pit-lane start (grid 0) and an unknown grid count as the back of the field."""
    g = grid if isinstance(grid, (int, float)) and grid and grid > 0 else field_size
    return -float(np.log(max(1.0, float(g))))


def finish_order(race) -> list[str]:
    """Codes of the classified finishers, in finishing order."""
    fin = [(d.get("finish") or 999, c) for c, d in race["drivers"].items() if d.get("outcome") == "finish"]
    return [c for _, c in sorted(fin)]


class PaceFit:
    """Fitted abilities. `strengths(target)` gives each driver's strength for a race (unknown names -> 0)."""

    def __init__(self, params, drivers, cons, steps, theta):
        self.params, self.drivers, self.cons, self.steps, self.theta = params, drivers, cons, steps, theta

    @property
    def beta(self):
        return float(self.theta[0]) if self.params.use_grid else 0.0

    def driver_ability(self, code):
        i = self.drivers.get(code)
        return float(self.theta[i]) if i is not None else 0.0

    def constructor_ability(self, cid, year):
        i = self.cons.get(cid)
        v = float(self.theta[i]) if i is not None else 0.0
        for e in range(1, LN.era(year) + 1):
            j = self.steps.get((cid, e))
            v += float(self.theta[j]) if j is not None else 0.0
        return v

    def strengths(self, race) -> dict:
        n = len(race["drivers"])
        return {c: self.beta * grid_term(d.get("grid"), n) + self.driver_ability(c)
                + self.constructor_ability(d.get("cid") or LN.constructor_id(d.get("team")), race["year"])
                for c, d in race["drivers"].items()}

    def with_theta(self, theta):
        return PaceFit(self.params, self.drivers, self.cons, self.steps, theta)


class _Design:
    """Padded arrays for a set of races: row r = race r's finishers in order; columns past the finishers are masked."""

    def __init__(self, races, params):
        self.params = params
        self.drivers, self.cons, self.steps = {}, {}, {}
        off = 1  # theta[0] = beta (grid)
        rows = []
        for r in races:
            order = finish_order(r)
            if len(order) < 2:
                continue
            n = len(r["drivers"])
            row = []
            for code in order:
                d = r["drivers"][code]
                cid = d.get("cid") or LN.constructor_id(d.get("team"))
                row.append((code, cid, LN.era(r["year"]), grid_term(d.get("grid"), n)))
            rows.append(row)
        for row in rows:
            for code, cid, era, _ in row:
                self.drivers.setdefault(code, None)
                self.cons.setdefault(cid, None)
                for e in range(1, era + 1):
                    self.steps.setdefault((cid, e), None)
        for k in self.drivers:
            self.drivers[k], off = off, off + 1
        for k in self.cons:
            self.cons[k], off = off, off + 1
        for k in self.steps:
            self.steps[k], off = off, off + 1
        self.n_params = off
        R, M = len(rows), max((len(x) for x in rows), default=0)
        self.R, self.M = R, M
        self.mask = np.zeros((R, M), bool)
        self.g = np.zeros((R, M))
        self.di = np.zeros((R, M), int)
        self.ci = np.zeros((R, M), int)
        self.s1 = np.zeros((R, M), int)  # index of the 2022 step (0 = none: theta[0] is never a step, see _strength)
        self.s2 = np.zeros((R, M), int)
        self.has1 = np.zeros((R, M))
        self.has2 = np.zeros((R, M))
        for i, row in enumerate(rows):
            for j, (code, cid, era, g) in enumerate(row):
                self.mask[i, j] = True
                self.g[i, j] = g
                self.di[i, j] = self.drivers[code]
                self.ci[i, j] = self.cons[cid]
                if era >= 1:
                    self.s1[i, j], self.has1[i, j] = self.steps[(cid, 1)], 1.0
                if era >= 2:
                    self.s2[i, j], self.has2[i, j] = self.steps[(cid, 2)], 1.0
        self.step_idx = np.array(list(self.steps.values()), int)
        self.ability_idx = np.array(list(self.drivers.values()) + list(self.cons.values()), int)

    def strength(self, theta):
        beta = theta[0] if self.params.use_grid else 0.0
        s = beta * self.g + theta[self.di] + theta[self.ci] + self.has1 * theta[self.s1] + self.has2 * theta[self.s2]
        return np.where(self.mask, s, 0.0)

    def nll_grad(self, theta, w):
        """Weighted negative log-likelihood (plus penalties) and its gradient."""
        p = self.params
        s = self.strength(theta)
        big = np.where(self.mask, s, -np.inf).max(axis=1, keepdims=True)
        e = np.where(self.mask, np.exp(s - big), 0.0)
        S = np.cumsum(e[:, ::-1], axis=1)[:, ::-1]          # S[j] = sum over drivers ranked j or lower
        safe = np.where(self.mask, S, 1.0)
        ll = np.where(self.mask, s - big - np.log(safe), 0.0)  # log-probability of picking the j-th finisher at stage j
        inv = np.where(self.mask, 1.0 / safe, 0.0)
        gs = np.where(self.mask, 1.0 - e * np.cumsum(inv, axis=1), 0.0)  # d ll / d s
        W = w[:, None]
        nll = -float((W * ll).sum())
        gr = -(W * gs)  # d nll / d s
        grad = np.zeros_like(theta)
        if p.use_grid:
            grad[0] = float((gr * self.g).sum())
        np.add.at(grad, self.di[self.mask], gr[self.mask])
        np.add.at(grad, self.ci[self.mask], gr[self.mask])
        m1, m2 = self.mask & (self.has1 > 0), self.mask & (self.has2 > 0)
        np.add.at(grad, self.s1[m1], gr[m1])
        np.add.at(grad, self.s2[m2], gr[m2])
        a, st = self.ability_idx, self.step_idx
        nll += 0.5 * p.ridge * float((theta[a] ** 2).sum()) + 0.5 * float((theta[st] ** 2).sum()) / p.jump_sd ** 2
        grad[a] += p.ridge * theta[a]
        grad[st] += theta[st] / p.jump_sd ** 2
        return nll, grad


def decay_weights(races, half_life) -> np.ndarray:
    """0.5 ** (races ago / half_life), the newest race weighing 1, for the races that have >= 2 finishers."""
    kept = [r for r in races if len(finish_order(r)) >= 2]
    n = len(kept)
    return np.array([0.5 ** ((n - 1 - i) / half_life) for i in range(n)])


def _season_of_rows(races):
    return np.array([r["year"] for r in races if len(finish_order(r)) >= 2])


def fit(races, params=PaceParams(), weights=None, theta0=None) -> PaceFit:
    """Fit on `races` (all strictly before the race to forecast, in time order)."""
    d = _Design(races, params)
    if d.R == 0:
        return PaceFit(params, {}, {}, {}, np.zeros(1))
    w = decay_weights(races, params.half_life) if weights is None else weights
    x0 = np.zeros(d.n_params) if theta0 is None else theta0
    if params.use_grid and theta0 is None:
        x0[0] = 1.0
    res = minimize(d.nll_grad, x0, args=(w,), jac=True, method="L-BFGS-B", options={"maxiter": 500})
    return PaceFit(params, d.drivers, d.cons, d.steps, res.x)


def bootstrap(races, params=PaceParams(), n=10, seed=0, base=None) -> list[PaceFit]:
    """`n` refits on races resampled with replacement within each season (keeps each season's share), warm-started
    from the full fit. Returns [full fit] when n == 0."""
    base = base or fit(races, params)
    if n <= 0 or not base.drivers:
        return [base]
    d = _Design(races, params)
    w0 = decay_weights(races, params.half_life)
    seasons = _season_of_rows(races)
    rng = np.random.default_rng(seed)
    out = []
    for _ in range(n):
        counts = np.zeros(len(w0))
        for s in np.unique(seasons):
            idx = np.flatnonzero(seasons == s)
            counts[idx] += np.bincount(rng.integers(0, len(idx), len(idx)), minlength=len(idx))
        res = minimize(d.nll_grad, base.theta.copy(), args=(w0 * counts,), jac=True, method="L-BFGS-B",
                       options={"maxiter": 300})
        out.append(base.with_theta(res.x))
    return out
