"""Unit tests for the TracingInsights provider and the FastF1 fallback wrapper (fixture: 2022 Abu Dhabi race)."""
import json
from pathlib import Path

import pandas as pd
import pytest

from api.session import tracinginsights as ti

FIXTURES = Path(__file__).parent / "fixtures" / "tracinginsights"


@pytest.fixture(autouse=True)
def ti_dir(monkeypatch):
    monkeypatch.setenv("TRACINGINSIGHTS_DIR", str(FIXTURES))
    monkeypatch.delenv("TRACINGINSIGHTS_MODE", raising=False)


def _session():
    return ti.open_session(2022, "Abu Dhabi Grand Prix", "R")


def test_mode_switch(monkeypatch):
    assert ti.mode() == "fallback"
    monkeypatch.setenv("TRACINGINSIGHTS_MODE", "prefer")
    assert ti.mode() == "prefer"
    monkeypatch.delenv("TRACINGINSIGHTS_DIR")
    assert ti.mode() == "off"
    assert ti.open_session(2022, "Abu Dhabi Grand Prix", "R") is None


def test_event_lookup_by_name_and_round():
    assert ti.resolve_event(2022, "abu dhabi") == "Abu Dhabi Grand Prix"
    assert ti.event_for_round(2022, 1) == "Abu Dhabi Grand Prix"  # only event in the fixture
    assert ti.open_session(2022, "Abu Dhabi Grand Prix", "Q") is None  # not in the fixture


def test_laps_have_fastf1_columns_and_types():
    laps = _session().laps
    for col in ("Driver", "LapNumber", "LapTime", "Sector1Time", "Compound", "Stint", "TyreLife", "Position",
                "PitInTime", "IsPersonalBest", "LapStartTime"):
        assert col in laps
    assert pd.api.types.is_timedelta64_dtype(laps["LapTime"])
    assert laps["Driver"].nunique() == 20
    assert set(laps["Compound"].dropna()) <= {"SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET", "UNKNOWN"}


def test_pick_helpers():
    laps = _session().laps
    ver = laps.pick_drivers("VER")
    assert set(ver["Driver"]) == {"VER"}
    assert len(laps.pick_driver("1")) == len(ver)  # by car number
    fastest = ver.pick_fastest()
    assert fastest["LapTime"] == ver["LapTime"].min()


def test_lap_telemetry():
    lap = _session().laps.pick_drivers("VER").query("LapNumber == 1").iloc[0]
    car = lap.get_car_data().add_distance()
    assert {"Speed", "RPM", "nGear", "Throttle", "Brake", "DRS", "Distance", "Time", "SessionTime"} <= set(car.columns)
    assert "X" not in car
    assert {"X", "Y", "Z"} <= set(lap.get_telemetry().columns)
    assert car["Speed"].max() > 200


def test_results_weather_messages_status_circuit():
    s = _session()
    assert len(s.results) == 20 and s.results.iloc[0]["Position"] == 1
    assert s.get_driver("VER")["TeamName"] == "Red Bull Racing"
    assert {"Time", "AirTemp", "TrackTemp", "Rainfall"} <= set(s.weather_data.columns)
    assert {"Time", "Category", "Message"} <= set(s.race_control_messages.columns)
    assert {"Time", "Status", "Message"} <= set(s.track_status.columns)
    assert s.total_laps == 58
    assert s.event["EventName"] == "Abu Dhabi Grand Prix"
    assert len(s.get_circuit_info().corners) > 5
    with pytest.raises(ValueError):
        s.get_driver("XXX")


class _Real:
    """Stand-in for a FastF1 session that loads but has no laps."""
    event = {"EventName": "Abu Dhabi Grand Prix"}
    laps = pd.DataFrame()

    def load(self, **kw):
        return None


class _Broken(_Real):
    def load(self, **kw):
        raise RuntimeError("no data")


def _get(real):
    def fake(year, gp, identifier=None, **kw):
        if real is None:
            raise ValueError("no such session")
        return real
    return ti.wrap_get_session(fake)


def test_wrapper_falls_back_when_fastf1_has_no_laps():
    s = _get(_Real())(2022, 1, "R")
    s.load()
    assert s.data_source == "tracinginsights" and len(s.laps) > 900


def test_wrapper_falls_back_when_fastf1_load_fails_or_session_missing():
    for real in (_Broken(), None):
        s = _get(real)(2022, "Abu Dhabi Grand Prix", "R")
        s.load()
        assert s.data_source == "tracinginsights"


class _LapsOnly(_Real):
    laps = pd.DataFrame({"LapNumber": [1]})


class _NoMessages(_LapsOnly):
    _car_data = {"1": 1}
    _pos_data = {"1": 1}
    _weather_data = pd.DataFrame({"AirTemp": [20.0]})


class _Good(_NoMessages):
    _race_control_messages = pd.DataFrame({"Message": ["GREEN LIGHT"]})


def test_wrapper_falls_back_when_messages_are_missing():
    s = _get(_NoMessages())(2022, 1, "R")
    s.load()
    assert s.data_source == "tracinginsights"
    s = _get(_NoMessages())(2022, 1, "R")
    s.load(messages=False)
    assert s.data_source == "fastf1"


def test_wrapper_keeps_fastf1_when_it_has_data():
    s = _get(_Good())(2022, 1, "R")
    s.load()
    assert s.data_source == "fastf1" and len(s.laps) == 1


def test_wrapper_falls_back_when_fastf1_has_laps_but_no_telemetry():
    s = _get(_LapsOnly())(2022, 1, "R")
    s.load()
    assert s.data_source == "tracinginsights" and len(s.laps) > 900
    s = _get(_LapsOnly())(2022, 1, "R")
    s.load(telemetry=False, weather=False, messages=False)  # caller needs laps only: stay on FastF1
    assert s.data_source == "fastf1"


def test_wrapper_prefer_mode_and_no_data_anywhere(monkeypatch):
    monkeypatch.setenv("TRACINGINSIGHTS_MODE", "prefer")
    class Good(_Real):
        laps = pd.DataFrame({"LapNumber": [1]})
    s = _get(Good())(2022, 1, "R")
    s.load()
    assert s.data_source == "tracinginsights"
    with pytest.raises(ValueError):
        _get(None)(2022, 1, "Q")  # TracingInsights lacks it too: original error surfaces
    monkeypatch.delenv("TRACINGINSIGHTS_DIR")
    assert _get(Good())(2022, 1, "R").laps.shape[0] == 1  # mode off: plain FastF1 session


# --- X-Data-Source / data_source header (api.middleware_source) ---
from django.http import JsonResponse
from django.test import RequestFactory

from api import middleware_source


def _tag(monkeypatch, tmp_path, path="/api/analysis/races/2022/1/laps/", registered=None):
    monkeypatch.setattr(ti, "sources_used", dict(registered or {}))
    monkeypatch.setattr(middleware_source, "FASTF1_CACHE", tmp_path)
    mw = middleware_source.DataSourceMiddleware(lambda request: JsonResponse({"laps": []}))
    return mw(RequestFactory().get(path))


def test_header_from_disk_when_nothing_registered(monkeypatch, tmp_path):
    r = _tag(monkeypatch, tmp_path)  # FastF1 cache empty, TracingInsights has the race
    assert r["X-Data-Source"] == "tracinginsights"
    assert json.loads(r.content)["data_source"] == "tracinginsights"


def test_fastf1_when_cache_holds_the_event(monkeypatch, tmp_path):
    (tmp_path / "2022" / "2022-12-11_Abu_Dhabi_Grand_Prix" / "2022-12-11_Race").mkdir(parents=True)
    (tmp_path / "2022" / "2022-12-11_Abu_Dhabi_Grand_Prix" / "2022-12-11_Race" / "car_data.ff1pkl").touch()
    assert _tag(monkeypatch, tmp_path)["X-Data-Source"] == "fastf1"


def test_partial_fastf1_folder_does_not_count(monkeypatch, tmp_path):
    race = tmp_path / "2022" / "2022-12-11_Abu_Dhabi_Grand_Prix" / "2022-12-11_Race"
    race.mkdir(parents=True)
    (race / "session_info.ff1pkl").touch()  # failed load: no car data
    assert _tag(monkeypatch, tmp_path)["X-Data-Source"] == "tracinginsights"


def test_registered_tag_wins_over_disk(monkeypatch, tmp_path):
    assert _tag(monkeypatch, tmp_path, registered={(2022, 1): "fastf1"})["X-Data-Source"] == "fastf1"


def test_no_dir_or_no_race_means_fastf1(monkeypatch, tmp_path):
    monkeypatch.delenv("TRACINGINSIGHTS_DIR")
    assert _tag(monkeypatch, tmp_path)["X-Data-Source"] == "fastf1"
    monkeypatch.setenv("TRACINGINSIGHTS_DIR", str(FIXTURES))
    assert _tag(monkeypatch, tmp_path, path="/api/analysis/races/2019/1/laps/")["X-Data-Source"] == "fastf1"


def test_only_year_round_urls_are_tagged(monkeypatch, tmp_path):
    r = _tag(monkeypatch, tmp_path, path="/api/docs/")
    assert "X-Data-Source" not in r
