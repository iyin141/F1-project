from datetime import datetime

import pytest

from api.workers.tier1_instant.refresh_current_season import (
    jolpica_qualifying_rows,
    jolpica_rows,
    refresh_driver_pages,
    results_incomplete,
    stale_driver_pages,
)

JOLPICA_RACE = {
    "date": "2026-11-29",
    "Results": [
        {"number": "12", "position": "1", "points": "25", "grid": "2", "laps": "57", "status": "Finished",
         "Driver": {"givenName": "Andrea Kimi", "familyName": "Antonelli"}, "Constructor": {"name": "Mercedes"},
         "Time": {"time": "1:31:02.1"}, "FastestLap": {"rank": "1", "Time": {"time": "1:25.407"}}},
        {"number": "3", "position": "2", "points": "18", "grid": "1", "laps": "57", "status": "Finished",
         "Driver": {"givenName": "Max", "familyName": "Verstappen"}, "Constructor": {"name": "Red Bull"},
         "Time": {"time": "+2.345"}, "FastestLap": {"rank": "4", "Time": {"time": "1:25.9"}}},
    ],
}


def test_jolpica_rows_map_to_stored_format():
    a, b = jolpica_rows(JOLPICA_RACE)
    assert a == {"position": 1, "driver_number": 12, "driver_name": "Andrea Kimi Antonelli", "team": "Mercedes",
                 "points": 25, "status": "Finished", "grid_position": 2, "laps": 57, "gap": "LEADER",
                 "fastest_lap": "1:25.407", "fastest_lap_of_race": True}
    assert b["gap"] == "+2.345" and b["fastest_lap_of_race"] is False and b["points"] == 18
    lapped = {**JOLPICA_RACE["Results"][1], "position": "9", "laps": "56", "status": "Lapped", "Time": {"time": "+22.479"}}
    assert jolpica_rows({"Results": [JOLPICA_RACE["Results"][0], lapped]})[1]["gap"] == "+1 Lap"


def test_jolpica_qualifying_rows():
    (row,) = jolpica_qualifying_rows({"QualifyingResults": [
        {"number": "63", "position": "1", "Q1": "1:20.1", "Q2": "1:19.8", "Q3": "1:19.5",
         "Driver": {"givenName": "George", "familyName": "Russell"}, "Constructor": {"name": "Mercedes"}}]})
    assert row == {"position": 1, "driver_number": 63, "driver_name": "George Russell", "team": "Mercedes",
                   "q1_time": "1:20.1", "q2_time": "1:19.8", "q3_time": "1:19.5"}


def test_results_incomplete():
    assert results_incomplete(None) and results_incomplete([])
    assert results_incomplete([{"points": 0, "status": "Finished"}])            # no points at all
    assert results_incomplete([{"points": 25, "status": "nan"}])                # FastF1 without timing data
    assert not results_incomplete(jolpica_rows(JOLPICA_RACE))


# ---- driver season / career rows (2026-12-27: they stopped at round 8 because nothing ever renewed them) ----

@pytest.fixture
def driver_rows(db):
    from api.models import DriverCareer, DriverSeasonBreakdown, F1Driver, SeasonSchedule

    SeasonSchedule.objects.create(year=2026, payload={"races": [
        {"round": 1, "session5_date_utc": "2026-03-08T04:00:00Z"}, {"round": 2, "session5_date_utc": "2026-03-15T07:00:00Z"}]})
    F1Driver.objects.create(driver_id="norris", code="NOR", seasons=[2025, 2026])
    F1Driver.objects.create(driver_id="vettel", code="VET", seasons=[2022])
    DriverSeasonBreakdown.objects.create(driver_code="NOR", year=2026, payload={"races": [{"round": 1}]})
    for code in ("NOR", "VET"):
        DriverCareer.objects.create(driver_code=code, payload={"career": []})

    def age(ts):
        for m in (DriverCareer, DriverSeasonBreakdown):
            m.objects.update(updated_at=datetime.fromisoformat(ts))
    return age


@pytest.mark.parametrize("updated, now, stale", [
    ("2026-03-09T12:00:00+00:00", "2026-03-15T09:00:00+00:00", False),  # race 2 not finished yet
    ("2026-03-09T00:00:00+00:00", "2026-03-15T11:00:00+00:00", True),   # race 2 done, row older
    ("2026-03-15T11:00:00+00:00", "2026-03-15T20:00:00+00:00", False),  # just renewed
    ("2026-03-15T11:00:00+00:00", "2026-03-16T00:00:00+00:00", True),   # second look within a day (late results)
    ("2026-03-16T12:00:00+00:00", "2026-06-01T00:00:00+00:00", False),  # settled: no more requests until the next race
])
def test_stale_driver_pages(driver_rows, updated, now, stale):
    driver_rows(updated)
    want = (["NOR"], ["NOR"]) if stale else ([], [])  # VET did not race in 2026: never renewed
    assert stale_driver_pages(2026, datetime.fromisoformat(now)) == want


def test_one_failing_driver_does_not_stop_the_others(driver_rows, monkeypatch):
    from api.workers.tier1_instant import populate_driver_career, populate_driver_season

    driver_rows("2026-03-09T00:00:00+00:00")
    monkeypatch.setattr("api.workers.tier1_instant.refresh_current_season.DRIVER_PAUSE_S", 0)
    calls = []

    def boom(*a):
        raise RuntimeError("jolpica down")
    monkeypatch.setattr(populate_driver_season, "populate_driver_season", boom)
    monkeypatch.setattr(populate_driver_career, "populate_driver_career", lambda *a: calls.append(a))
    monkeypatch.setattr("api.drivers.services.champions_sync_service.ChampionsSyncService.sync_year_champion", lambda self, y: {})
    assert refresh_driver_pages(2026)["failed"] == ["driver_season:NOR"]
    assert calls == [("driver_career:NOR", "NOR")]


def test_rate_limit_stops_the_run(driver_rows, monkeypatch):
    import requests

    from api.workers.tier1_instant import populate_driver_career, populate_driver_season

    driver_rows("2026-03-09T00:00:00+00:00")
    calls, limited = [], requests.Response()
    limited.status_code = 429

    def too_many(*a):
        raise requests.HTTPError("429", response=limited)
    monkeypatch.setattr(populate_driver_season, "populate_driver_season", too_many)
    monkeypatch.setattr(populate_driver_career, "populate_driver_career", lambda *a: calls.append(a))
    monkeypatch.setattr("api.drivers.services.champions_sync_service.ChampionsSyncService.sync_year_champion", lambda self, y: {})
    assert refresh_driver_pages(2026)["rate_limited"] is True and calls == []


def test_reused_code_is_the_latest_driver(db):
    """VER and ALB served the careers of Vergne and Albers."""
    from api.drivers.repository import resolve_driver_metadata
    from api.models import F1Driver

    F1Driver.objects.create(driver_id="vergne", code="VER", seasons=[2012, 2013, 2014])
    F1Driver.objects.create(driver_id="max_verstappen", code="VER", seasons=[2015, 2026])
    assert resolve_driver_metadata("VER")["driver_id"] == "max_verstappen"
    assert resolve_driver_metadata("vergne")["driver_id"] == "vergne"
