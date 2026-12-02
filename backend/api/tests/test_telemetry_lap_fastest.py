from unittest.mock import patch

import numpy as np
import pytest
from rest_framework.test import APIClient

from api.trackmap.service import _pick_fastest


def lap(dist, secs):
    return (np.array([0.0, dist]), np.array([0.0, secs]), None)


def test_pick_fastest_skips_partial_laps_and_prefers_official_times():
    laps = {1: lap(2900, 60.0), 2: lap(3337, 76.0), 3: lap(3337, 74.0), 4: lap(1200, 30.0)}
    assert _pick_fastest(laps, {}) == 3            # laps 1 and 4 are partial (under 90 % of the longest), so they cannot win
    assert _pick_fastest(laps, {2: 73.1, 3: 73.5}) == 2  # the timed lap table wins over integrated time


def test_pick_fastest_ignores_a_lap_that_spans_a_red_flag():
    # Lap 1 covers the whole distance but includes a 30-minute stoppage; its official time is short (restart lap).
    laps = {1: lap(3337, 2484.0), 2: lap(3337, 76.0), 3: lap(3337, 75.0)}
    assert _pick_fastest(laps, {1: 60.0, 2: 76.0, 3: 75.0}) == 3


def test_pick_fastest_ignores_an_overlong_lap_that_would_set_the_distance_reference():
    # Monaco 2024 HAM: lap 1 runs on through the stoppage (far longer distance), which used to exclude every normal lap.
    laps = {1: lap(3807, 2484.0), 2: lap(3398, 187.8), 3: lap(3285, 87.1), 4: lap(3290, 83.4), 5: lap(3290, 83.6)}
    assert _pick_fastest(laps, {}) == 4
    assert _pick_fastest(laps, {3: 87.058, 4: 83.376, 5: 83.64}) == 4


@pytest.mark.django_db
def test_telemetry_lap_fastest_resolves_to_one_lap(settings):
    c = APIClient()
    with patch("api.trackmap.service.fastest_lap_number", return_value=7) as f, \
         patch("api.session.views.handle_data_request", return_value={"ok": True}) as h, \
         patch("api.session.views.apply_to_stream", side_effect=lambda r, o: __import__("rest_framework.response", fromlist=["Response"]).Response(r)):
        r = c.get("/api/analysis/races/2024/8/telemetry/", {"driver": "ver", "lap": "fastest"}, HTTP_X_API_KEY=settings.INTERNAL_API_KEY if hasattr(settings, "INTERNAL_API_KEY") else "")
    if r.status_code in (401, 403):
        pytest.skip("auth required in this settings profile")
    assert f.call_args.args == (2024, 8, "R", "VER")
    assert h.call_args.kwargs["task_kwargs"]["lap"] == 7


@pytest.mark.django_db
def test_telemetry_lap_fastest_needs_driver(settings):
    r = APIClient().get("/api/analysis/races/2024/8/telemetry/", {"lap": "fastest"}, HTTP_X_API_KEY=getattr(settings, "INTERNAL_API_KEY", ""))
    if r.status_code in (401, 403):
        pytest.skip("auth required in this settings profile")
    assert r.status_code == 400
