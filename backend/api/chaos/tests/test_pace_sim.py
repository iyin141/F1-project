"""Pace model, chaos layer, simulator, scoring and the power check on synthetic seasons (no database, no network)."""
import numpy as np
import pytest

from api.chaos import history as H
from api.chaos import labels as L
from api.chaos import lineage as LN
from api.chaos import pace as P
from api.chaos import rolling as R
from api.chaos import scoring as SC
from api.chaos import simulate as S

SMAP = L.load_status_map()
TEAMS = {"AAA": "Red Bull Racing", "BBB": "Red Bull Racing", "CCC": "Ferrari", "DDD": "Ferrari",
         "EEE": "Williams", "FFF": "Williams", "GGG": "Haas F1 Team", "HHH": "Haas F1 Team"}
TRUE = {"AAA": 2.0, "BBB": 1.4, "CCC": 1.0, "DDD": 0.6, "EEE": 0.0, "FFF": -0.4, "GGG": -0.8, "HHH": -1.2}


def make_season_races(n=60, seed=0, years=(2019, 2020, 2021), sc_circuit="street", dnf_team=None):
    """Races whose finishing order is drawn from Plackett-Luce with TRUE strengths; grid = a noisy copy of pace."""
    rng = np.random.default_rng(seed)
    out = []
    per_year = n // len(years)
    for y in years:
        for k in range(1, per_year + 1):
            codes = list(TRUE)
            grid_key = np.array([TRUE[c] for c in codes]) + rng.gumbel(size=len(codes))
            grid = {c: i + 1 for i, c in enumerate(np.array(codes)[np.argsort(-grid_key)])}
            key = np.array([TRUE[c] for c in codes]) + rng.gumbel(size=len(codes))
            order = list(np.array(codes)[np.argsort(-key)])
            evs, dnf = [], set()
            if dnf_team:
                for c in codes:
                    if TEAMS[c] == dnf_team and rng.random() < 0.4:
                        dnf.add(c)
                        evs.append({"type": "dnf_engine", "driver": c, "lap": 20, "end_lap": None})
            circuit = "monaco" if k % 2 else "monza"
            if circuit == "monaco" and rng.random() < 0.7:
                evs.append({"type": "sc", "driver": "", "lap": 10, "end_lap": 13})
            fin = [c for c in order if c not in dnf]
            drivers = {}
            for c in codes:
                drivers[c] = {"team": TEAMS[c], "cid": LN.constructor_id(TEAMS[c]), "grid": grid[c], "number": codes.index(c) + 1,
                              "finish": fin.index(c) + 1 if c in fin else None, "status": "Finished" if c in fin else "Engine",
                              "laps": 50 if c in fin else 19, "outcome": "finish" if c in fin else "dnf"}
            out.append({"year": y, "round": k, "circuit": circuit, "ctype": "street" if circuit == "monaco" else "permanent",
                        "profile": {}, "total_laps": 50, "drivers": drivers, "weather": {"rain_frac": 0.0},
                        "agg": L.aggregate_labels(evs, 50, codes, SMAP), "events": [e for e in evs if e["type"] in L.NEUTRAL],
                        "incidents": [], "lane": [20.0, 21.0]})
    return out


def test_lineage_keeps_renamed_teams_together():
    assert LN.constructor_id("Toro Rosso") == LN.constructor_id("RB") == LN.constructor_id("Racing Bulls") == "racing_bulls"
    assert LN.constructor_id("Force India") == LN.constructor_id("Aston Martin") == "aston_martin"
    assert LN.constructor_id("Sauber") == LN.constructor_id("Kick Sauber") == LN.constructor_id("Audi") == "audi"
    assert LN.constructor_id("  red bull racing ") == "red_bull"
    assert LN.constructor_id("Some New Team") == "some_new_team"  # unknown: slugged, not dropped


def test_mechanical_key_splits_at_2026_for_a_new_power_unit_only():
    assert LN.mech_key("Red Bull Racing", 2025) == "red_bull"
    assert LN.mech_key("Red Bull Racing", 2026) == "red_bull@pu2026"
    assert LN.mech_key("Ferrari", 2026) == "ferrari"


def test_pace_recovers_the_true_order_of_strengths():
    races = make_season_races(90, seed=1)
    f = P.fit(races, P.PaceParams(use_grid=False, ridge=0.1, half_life=1e9))
    est = {c: f.driver_ability(c) + f.constructor_ability(LN.constructor_id(TEAMS[c]), 2021) for c in TRUE}
    rho = np.corrcoef([TRUE[c] for c in TRUE], [est[c] for c in TRUE])[0, 1]
    assert rho > 0.95


def test_pace_gradient_matches_finite_differences():
    races = make_season_races(12, seed=2, years=(2021, 2022))
    params = P.PaceParams(ridge=0.5, jump_sd=0.7)
    d = P._Design(races, params)
    w = P.decay_weights(races, params.half_life)
    theta = np.random.default_rng(0).normal(0, 0.3, d.n_params)
    _, g = d.nll_grad(theta, w)
    eps = 1e-6
    num = np.array([(d.nll_grad(theta + eps * e, w)[0] - d.nll_grad(theta - eps * e, w)[0]) / (2 * eps)
                    for e in np.eye(d.n_params)])
    assert np.allclose(g, num, atol=1e-4)


def test_rule_change_step_exists_only_from_2022():
    races = make_season_races(40, seed=3, years=(2021, 2022))
    f = P.fit(races)
    assert ("ferrari", 1) in f.steps and ("ferrari", 2) not in f.steps
    assert f.constructor_ability("ferrari", 2021) != f.constructor_ability("ferrari", 2022)


def test_unknown_driver_and_team_start_at_the_average():
    f = P.fit(make_season_races(30, seed=4))
    assert f.driver_ability("ZZZ") == 0.0 and f.constructor_ability("cadillac", 2026) == 0.0


def test_bootstrap_gives_different_fits():
    races = make_season_races(30, seed=5)
    fits = P.bootstrap(races, n=3, seed=1)
    assert len(fits) == 3 and not np.allclose(fits[0].theta, fits[1].theta)


def test_simulation_shapes_and_classification():
    races = make_season_races(30, seed=6)
    hz = S.fit_hazards(races)
    target = races[-1]
    c = H.Counts()
    for r in races[:-1]:
        c.update(r)
    sim = S.simulate(target, {k: TRUE[k] for k in target["drivers"]}, hz, S.driver_rates(c, target), mode="on", n=500)
    assert sim.rank.shape == (500, 8)
    assert (np.sort(sim.rank, axis=1) == np.arange(1, 9)).all()  # every simulated race is a full classification
    assert (sim.fpos[~sim.finished] == 0).all()
    dist = sim.position_dist()
    assert all(abs(sum(v) - 1) < 1e-9 and min(v) > 0 for v in dist.values())


def test_chaos_off_keeps_retirements_so_its_score_is_finite():
    races = make_season_races(30, seed=7, dnf_team="Williams")
    hz = S.fit_hazards(races)
    off = S.simulate(races[-1], {k: TRUE[k] for k in TRUE}, hz, mode="off", n=400)
    assert hz.field_dnf > 0 and (~off.finished).any()
    sc = SC.race_scores(off.position_dist(), races[-1])
    assert np.isfinite(sc["log_score"])


def test_mechanical_rate_is_the_teams_not_the_drivers():
    races = make_season_races(30, seed=8, dnf_team="Williams")
    c = H.Counts()
    for r in races:
        c.update(r)
    rates = S.driver_rates(c, races[-1])
    mean = lambda ab: ab[0] / (ab[0] + ab[1])  # noqa: E731
    assert mean(rates["EEE"]["mech"]) == pytest.approx(mean(rates["FFF"]["mech"]))  # teammates share the car's rate
    assert mean(rates["EEE"]["mech"]) > 3 * mean(rates["AAA"]["mech"])


def test_kappa_below_one_when_neutralised_races_are_more_shuffled():
    rng = np.random.default_rng(0)
    races = make_season_races(60, seed=9)
    hz = S.fit_hazards(races)
    strengths = {}
    for r in races:  # reorder finishers: shuffle hard in races with a safety car, keep pace order otherwise
        codes = list(r["drivers"])
        tau = 0.2 if r["events"] else 1.5
        key = tau * np.array([TRUE[c] for c in codes]) + rng.gumbel(size=len(codes))
        for i, cc in enumerate(np.array(codes)[np.argsort(-key)]):
            r["drivers"][cc]["finish"], r["drivers"][cc]["outcome"] = i + 1, "finish"
        strengths[H.race_key(r)] = dict(TRUE)
    assert S.fit_kappa(races, strengths, hz) < 0.9


def test_scoring_log_score_and_rps_by_hand():
    race = {"drivers": {"A": {"outcome": "finish", "finish": 1}, "B": {"outcome": "dnf", "finish": None}}}
    dist = {"A": [0.5, 0.3, 0.2], "B": [0.1, 0.1, 0.8]}
    sc = SC.race_scores(dist, race)
    assert sc["log_score"] == pytest.approx((np.log(0.5) + np.log(0.8)) / 2)
    rps_a = ((0.5 - 1) ** 2 + (0.8 - 1) ** 2) / 2
    rps_b = (0.1 ** 2 + 0.2 ** 2) / 2
    assert sc["rps"] == pytest.approx((rps_a + rps_b) / 2)


def test_dm_test_detects_a_consistent_gain_and_not_noise():
    rng = np.random.default_rng(0)
    b = rng.normal(-2, 0.3, 80)
    assert SC.dm_test(b + 0.1 + rng.normal(0, 0.05, 80), b)["p_one_sided"] < 0.01
    assert SC.dm_test(b + rng.normal(0, 0.3, 80), b)["p_one_sided"] > 0.01


def test_forecast_waits_for_a_grid():
    races = make_season_races(30, seed=10)
    target = {**races[-1], "drivers": {c: {**d, "grid": None} for c, d in races[-1]["drivers"].items()}}
    assert R.forecast(races[:-1], target)["status"] == "awaiting_grid"


def test_forecast_chaos_point_and_band():
    races = make_season_races(45, seed=11, dnf_team="Williams")
    fc = R.forecast(races[:-1], races[-1], n_boot=3, n_sims=900)
    cp = fc["chaos_point"]
    assert fc["status"] == "ok" and set(fc["sims"]) == {"on", "off", "grid"}
    assert cp["p10"] <= cp["p90"] and np.isfinite(cp["value"])
    assert S.realised(races[-1], fc["sims"]["off"])["drivers_scored"] == 8


def test_rolling_evaluation_scores_only_from_the_past_and_reports_a_gate(monkeypatch):
    races = make_season_races(45, seed=12, years=(2019, 2020, 2021))
    seen = []
    real = R.forecast

    def spy(hist, target, *a, **k):
        assert all(H.race_key(h) < H.race_key(target) for h in hist)  # never a future race
        seen.append(H.race_key(target))
        return real(hist, target, *a, **k)

    monkeypatch.setattr(R, "forecast", spy)
    res = R.evaluate(races, {2021}, n_boot=0, n_sims=300)
    assert res["races"] == len(seen) == 15
    assert {"on_vs_off", "on_vs_grid", "validated", "verdict"} <= set(res)


def test_power_check_finds_a_strong_effect_and_not_a_null_one():
    strong = R.power_check(n_races=60, kappa=0.4, rate_spread=6.0, reps=3, n_sims=400, seed=1)
    null = R.power_check(n_races=60, kappa=1.0, rate_spread=1.0, field_dnf=0.05, reps=3, n_sims=400, seed=2)
    assert strong["power"] >= 2 / 3
    assert null["power"] <= 1 / 3
