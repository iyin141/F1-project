"""2026-12-22 rebuild, database side: driver identity, the grid of an upcoming race, the simulator task, the v2
payloads and the rolling / power commands (synthetic data, no network)."""
import io

import pytest
from django.conf import settings
from django.core.cache import caches
from django.core.management import call_command
from rest_framework.test import APIClient

from api.chaos import history as H
from api.chaos import ml_tasks as M
from api.chaos.models import ModelRun
from api.chaos.tasks import build_features, run_baseline, run_simulation, tuned
from api.chaos.tests.test_features_baseline import DRIVERS, seed_db, synth_races
from api.models import QualifyingResultData, RaceResultData, SeasonSchedule

NEXT = (2023, 5)
BASE = f"/api/chaos/races/{NEXT[0]}/{NEXT[1]}/"


@pytest.fixture(autouse=True)
def _fast(monkeypatch, tmp_path):
    monkeypatch.setenv("CHAOS_SIM_N", "300")
    monkeypatch.setenv("CHAOS_SIM_BOOT", "1")
    monkeypatch.setenv("CHAOS_FEATURES_DIR", str(tmp_path))
    monkeypatch.setenv("CHAOS_FETCH_QUALIFYING", "0")
    caches["default"].clear()
    yield
    caches["default"].clear()


@pytest.fixture
def client():
    c = APIClient()
    c.credentials(HTTP_X_API_KEY=str(settings.INTERNAL_API_KEY))
    return c


@pytest.fixture
def history(db):
    seed_db(synth_races())
    s = SeasonSchedule.objects.get(year=2023)
    s.payload = {"races": s.payload["races"] + [{"round": 5, "location": "monaco"}]}
    s.save()


def store_qualifying(order=("CCC", "AAA", "DDD", "BBB")):
    num = {c: i + 1 for i, (c, _) in enumerate(DRIVERS)}
    team = dict(DRIVERS)
    QualifyingResultData.objects.create(year=NEXT[0], round_number=NEXT[1], payload={"results": [
        {"position": i + 1, "driver_number": num[c], "driver_name": c, "team": team[c]} for i, c in enumerate(order)]})


# ---- identity -----------------------------------------------------------------------------------------------------

@pytest.mark.django_db
def test_results_row_code_beats_missing_pit_and_position_rows():
    SeasonSchedule.objects.create(year=2024, payload={"races": [{"round": 1, "location": "x"}]})
    RaceResultData.objects.create(year=2024, round_number=1, session="R", payload={"results": [
        {"driver_number": 1, "driver_code": "VER", "team": "Red Bull Racing", "status": "Finished", "laps": 50, "position": 1, "grid_position": 1},
        {"driver_number": 44, "driver_code": "HAM", "team": "Ferrari", "status": "Accident", "laps": 0, "position": 20, "grid_position": 5}]})
    race = H.load_races()[0]
    assert set(race["drivers"]) == {"VER", "HAM"}  # no "#44" for the lap-1 crash victim with no pit stop
    assert race["drivers"]["HAM"]["outcome"] == "dnf" and race["drivers"]["VER"]["cid"] == "red_bull"


@pytest.mark.parametrize("row,expected", [
    ({"status": "Finished"}, "finish"), ({"status": "+1 Lap"}, "finish"), ({"status": "Lapped"}, "finish"),
    ({"status": "Engine"}, "dnf"), ({"status": "Retired", "retirement_cause": "Gearbox"}, "dnf"),
    ({"status": "Disqualified"}, "excluded"), ({"status": "Did not start"}, "excluded"),
    ({"status": "Unknown", "position": 7}, "finish"), ({"status": "", "position": None}, "excluded")])
def test_outcome_of(row, expected):
    assert H.outcome_of(row) == expected


# ---- the grid of an upcoming race ---------------------------------------------------------------------------------

def test_upcoming_race_never_borrows_the_last_grid(history):
    _, target = H.target_race(*NEXT)
    assert target["stage"] == "pre_qualifying" and target["grid_source"] == "none"
    assert all(d["grid"] is None for d in target["drivers"].values())  # v1 copied the previous race's grid here


def test_after_qualifying_the_grid_is_the_qualifying_order(history):
    store_qualifying()
    _, target = H.target_race(*NEXT)
    assert target["stage"] == "post_qualifying" and target["grid_source"] == "qualifying"
    assert {c: d["grid"] for c, d in target["drivers"].items()} == {"CCC": 1, "AAA": 2, "DDD": 3, "BBB": 4}


# ---- simulator task -----------------------------------------------------------------------------------------------

def test_simulation_waits_for_qualifying_then_runs_then_is_frozen(history):
    assert run_simulation(*NEXT)["status"] == "awaiting_grid"
    assert not ModelRun.objects.filter(model="chaos_sim").exists()
    store_qualifying()
    r = run_simulation(*NEXT)
    assert r["status"] == "ok" and r["stage"] == "post_qualifying"
    pre = ModelRun.objects.get(model="chaos_sim", size="post_qualifying")
    m = pre.metrics
    assert set(m["drivers"]) == {"AAA", "BBB", "CCC", "DDD"} and m["grid_source"] == "qualifying"
    assert all(abs(sum(d["position_dist"]) - 1) < 1e-3 for d in m["drivers"].values())
    assert {"p_any_neutralisation", "expected_retirements", "p_winner_from_outside_top3_grid"} <= set(m["race"])
    # the race is run: the post-qualifying forecast stays as it was; a post-race run with `realised` is added beside it
    RaceResultData.objects.create(year=NEXT[0], round_number=NEXT[1], session="R", payload={"results": [
        {"driver_number": i + 1, "team": t, "status": "Finished", "laps": 30, "grid_position": i + 1, "position": i + 1}
        for i, (c, t) in enumerate(DRIVERS)]})
    assert run_simulation(*NEXT)["stage"] == "post_race"
    pre.refresh_from_db()
    assert pre.metrics == m
    post = ModelRun.objects.get(model="chaos_sim", size="post_race")
    assert post.metrics["realised"]["drivers_scored"] == 4


def test_v2_race_and_drivers_payloads(history, client, monkeypatch):
    monkeypatch.setattr(M, "model_factory", lambda size, device: None)
    build_features()
    run_baseline(*NEXT)
    d = client.get(BASE).json()
    assert d["payload_version"] == 2 and d["forecast"]["stage"] == "pre_qualifying"
    assert d["chaos_point"]["status"] == "awaiting_grid" and d["chaos_index"] > 0  # v1 field kept for the frontend
    store_qualifying()
    run_simulation(*NEXT)
    caches["default"].clear()
    d = client.get(BASE).json()
    cp = d["chaos_point"]
    assert cp["status"] == "ok" and cp["stage"] == "post_qualifying" and cp["raw_p10"] <= cp["raw_p90"]
    assert cp["percentile"] is None and cp["of_races"] == 0  # needs 10 other forecast races
    assert cp["value"] is None and cp["raw_value"] is not None  # no centred value until there is a typical race to compare
    assert cp["validation"]["validated"] is False and "not evaluated" in cp["validation"]["verdict"]
    dr = client.get(BASE + "drivers/").json()
    assert dr["position_source"]["stage"] == "post_qualifying"
    assert all(row["position"] and 0 <= row["position"]["p_win"] <= 1 for row in dr["drivers"])


# ---- commands -----------------------------------------------------------------------------------------------------

def test_chaos_rolling_saves_a_verdict_that_the_api_and_the_task_read(history, client):
    out = io.StringIO()
    call_command("chaos_rolling", "--seasons", "2023", "--boot", "0", "--sims", "200", "--min-history", "8", stdout=out)
    text = out.getvalue()
    assert "VALIDATED:" in text and "on vs off" in text
    run = ModelRun.objects.get(model="chaos_rolling")
    assert run.metrics["races"] == 4 and len(run.metrics["per_race"]) == 4 and "validated" in run.metrics
    params, latest = tuned()
    assert latest.id == run.id and params.as_dict() == run.metrics["params"]
    sim = client.get("/api/chaos/model/").json()["simulator"]
    assert sim["run_id"] == run.id and sim["races"] == 4


def test_chaos_rolling_refuses_to_tune_on_the_scored_seasons(history):
    from django.core.management.base import CommandError

    with pytest.raises(CommandError):
        call_command("chaos_rolling", "--seasons", "2022-2023", "--tune", "--tune-seasons", "2022")


def test_chaos_power_command(history):
    out = io.StringIO()
    call_command("chaos_power", "--from-data", "--races", "15", "--reps", "2", "--sims", "100", stdout=out)
    assert "power" in out.getvalue() and "effect size from 16 stored races" in out.getvalue()
