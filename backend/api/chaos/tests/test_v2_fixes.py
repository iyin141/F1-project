"""Fixes from the 2026-12-23 live test of Chaos Point v2: the score's sign vs its percentile, hindcast labelling, rounds
that are not in the schedule, and the chaos_audit command."""
import io

import numpy as np
import pytest
from django.conf import settings
from django.core.cache import caches
from django.core.management import call_command
from django.core.management.base import CommandError
from rest_framework.test import APIClient

from api.chaos import rolling as R
from api.chaos import service as S
from api.chaos.models import ChaosPrediction, ModelRun
from api.chaos.tasks import run_baseline, run_simulation
from api.chaos.tests.test_features_baseline import seed_db, synth_races
from api.chaos.tests.test_pace_sim import make_season_races


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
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


def test_raw_score_is_below_zero_for_most_races_by_construction():
    """Why 2024 R8 read -0.11 while ranking above 87% of races: chaos off spreads the field-average retirement risk over
    every car, which scatters the order more than the same risk concentrated on fragile cars, so on - off < 0 almost
    always. The raw number's zero is meaningless; only its rank (and the centred value) carry information."""
    races = make_season_races(60, seed=21, dnf_team="Williams")
    raw = [R.forecast(races[:i], races[i], n_boot=1, n_sims=1500, seed=i)["chaos_point"]["value"] for i in range(45, 60)]
    assert np.mean(np.array(raw) < 0) >= 0.7


def _sim_run(key, raw, stage="post_race"):
    return ModelRun.objects.create(model="chaos_sim", size=stage, race_key=key, metrics={
        "chaos_point": {"value": raw, "p10": raw - 0.03, "p90": raw + 0.02, "unit": "x", "spread_on": 4.0, "spread_off": 4.1},
        "race": {}, "drivers": {}})


@pytest.mark.django_db
def test_served_value_is_centred_so_its_sign_matches_the_percentile():
    raws = [round(-0.22 + 0.01 * i, 3) for i in range(15)]  # all below zero, like every live race checked
    for i, v in enumerate(raws):
        _sim_run(f"2024-{i + 1:02d}", v)
    for i, v in enumerate(raws):
        cp = S.chaos_point_block(2024, i + 1, {"stage": "post_race"})
        assert cp["raw_value"] == v and cp["percentile"] is not None
        if cp["value"] > 0:
            assert cp["percentile"] >= 50 and cp["direction"] == "more"
        elif cp["value"] < 0:
            assert cp["percentile"] <= 50 and cp["direction"] == "less"
        assert cp["p10"] <= cp["value"] <= cp["p90"]
    top = S.chaos_point_block(2024, 15, {"stage": "post_race"})
    assert top["value"] > 0 and top["raw_value"] < 0 and top["percentile"] == 100  # the 2024 R8 case, now consistent


@pytest.mark.django_db
def test_too_few_races_gives_no_centred_value_but_keeps_the_raw_one():
    for i in range(5):
        _sim_run(f"2024-{i + 1:02d}", -0.1 - 0.01 * i)
    cp = S.chaos_point_block(2024, 1, {"stage": "post_race"})
    assert cp["value"] is None and cp["raw_value"] == -0.1 and cp["percentile"] is None and cp["of_races"] == 4


@pytest.mark.django_db
def test_stage_note_says_when_the_number_was_made():
    _sim_run("2024-01", -0.1)
    _sim_run("2024-02", -0.1, stage="post_qualifying")
    assert "hindcast" in S.chaos_point_block(2024, 1, {"stage": "post_race"})["stage_note"]
    assert "before the start" in S.chaos_point_block(2024, 2, {"stage": "post_race"})["stage_note"]


@pytest.fixture
def history(db):
    seed_db(synth_races())


def test_round_not_in_the_schedule_is_404_and_builds_nothing(history, client):
    from api.models import TaskRecord

    r = client.get("/api/chaos/races/2023/9/")
    assert r.status_code == 404 and "no round 9" in r.json()["error"]
    assert not TaskRecord.objects.exists() and not ModelRun.objects.exists()
    assert client.get("/api/chaos/races/2023/4/").status_code == 202  # a scheduled round is still built on demand


def test_chaos_audit_passes_on_clean_output_and_names_each_fault(history):
    run_baseline(2023, 4)
    assert run_simulation(2023, 4)["status"] == "ok"
    out = io.StringIO()
    call_command("chaos_audit", stdout=out)
    assert "checked 1 races: 0 failures" in out.getvalue()
    # the two faults found live: a "#<number>" driver key, and a run for a round that does not exist
    base = ModelRun.objects.get(model="beta_binomial", race_key="2023-04")
    ChaosPrediction.objects.create(year=2023, round_number=4, scope="driver", entity="#27", target="dnf_incident",
                                   probability=0.1, p10=0.05, p90=0.2, model_run=base)
    ModelRun.objects.create(model="beta_binomial", race_key="2023-09")
    out = io.StringIO()
    with pytest.raises(CommandError):
        call_command("chaos_audit", stdout=out)
    text = out.getvalue()
    assert "FAIL 2023-04 hash_driver_keys: #27" in text and "FAIL 2023-04 drivers_without_position: #27" in text
    assert "FAIL 2023-09 round_not_in_schedule" in text


@pytest.mark.django_db
def test_load_races_query_count_does_not_grow_with_races(django_assert_max_num_queries):
    """Endpoints call it on a cache miss: five queries per race made them take 3 to 6 s with 196 races stored."""
    seed_db(synth_races())
    from api.chaos import history as H
    from api.models import RaceResultData

    for rr in RaceResultData.objects.all():
        for r in rr.payload["results"]:
            r["driver_code"] = r.get("driver_code") or f"D{r['driver_number']:02d}"
        rr.save()
    with django_assert_max_num_queries(12):
        assert len(H.load_races()) > 12
