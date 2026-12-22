"""Scores for finishing-position forecasts (decision 5, 2026-12-22).

Outcome categories per driver: finishing position among finishers (P1..PD), or DNF (index D). Disqualified and
non-starting drivers are not scored. A forecast is {code: [p_1, ..., p_D, p_dnf]} (simulate.SimResult.position_dist).

* log score: mean log-probability of what happened (higher is better). Headline.
* RPS: ranked probability score over the ordered categories P1..PD, DNF (lower is better). Shown beside it.
* paired test: Diebold-Mariano on per-race score differences with the Harvey-Leybourne-Newbold small-sample correction
  and a t reference. Drivers in one race are correlated, so the race (not the driver) is the unit.
"""
import math

import numpy as np
from scipy import stats

from . import pace as P


def outcomes(race) -> dict:
    """{code: category index} for the drivers that count: position among finishers - 1, or D for a retirement."""
    D = len(race["drivers"])
    out = {c: i for i, c in enumerate(P.finish_order(race))}
    out.update({c: D for c, d in race["drivers"].items() if d.get("outcome") == "dnf"})
    return out


def race_scores(dist, race) -> dict | None:
    """Mean per-driver log score and RPS for one race, or None when nothing can be scored."""
    oc = outcomes(race)
    ls, rps = [], []
    for c, k in oc.items():
        p = dist.get(c)
        if p is None:
            continue
        p = np.asarray(p, float)
        if k >= len(p):  # field bigger than forecast (late entry): count as the last category
            k = len(p) - 1
        ls.append(math.log(max(p[k], 1e-12)))
        cdf, obs = np.cumsum(p), (np.arange(len(p)) >= k).astype(float)
        rps.append(float(((cdf - obs) ** 2)[:-1].sum() / (len(p) - 1)))
    if not ls:
        return None
    return {"log_score": float(np.mean(ls)), "rps": float(np.mean(rps)), "n": len(ls)}


def dm_test(a, b) -> dict:
    """Is forecast A better than B? a, b = per-race log scores (higher better). One-sided p for mean(a - b) > 0."""
    d = np.asarray(a, float) - np.asarray(b, float)
    n = len(d)
    if n < 3 or float(d.std(ddof=1)) == 0.0:
        return {"n": n, "mean_diff": float(d.mean()) if n else None, "stat": None, "p_one_sided": None}
    dm = d.mean() / math.sqrt(d.var(ddof=1) / n)
    hln = dm * math.sqrt((n - 1) / n)  # h = 1 step ahead
    return {"n": n, "mean_diff": float(d.mean()), "stat": float(hln), "p_one_sided": float(1 - stats.t.cdf(hln, df=n - 1)),
            "wins": int((d > 0).sum())}
