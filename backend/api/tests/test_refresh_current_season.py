from api.workers.tier1_instant.refresh_current_season import jolpica_qualifying_rows, jolpica_rows, results_incomplete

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
