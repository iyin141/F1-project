"""full-session serves stored rows without loading the session (it took 4 to 7 s on data that was already in the DB)."""
import pytest
from django.conf import settings
from rest_framework.test import APIClient

from api.models import DRSData, PositionData, TrackStatusData


def _drs(code):
    return {"driver_code": code, "driver_number": 1, "lap_number": 1, "drs_available": False, "drs_activated": False,
            "gap_behind_seconds": None, "performance_delta_ms": None}


@pytest.fixture
def get(db, monkeypatch):
    key = {"year": 2024, "round_number": 8, "session": "R"}
    DRSData.objects.create(**key, payload={"data": [_drs("NOR"), _drs("VER")]})
    PositionData.objects.create(**key, payload={"data": [{"driver_code": "NOR", "lap_number": 5, "position": 1}]})
    TrackStatusData.objects.create(**key, payload={"data": []})
    loads = []

    def no_session(*a, required_types=None, **k):
        loads.append(required_types)
        raise ValueError("session loaded")
    monkeypatch.setattr("api.session.views.SessionManager.get_session", no_session)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=str(settings.INTERNAL_API_KEY))
    return lambda q: (client.get(f"/api/unified/races/2024/8/full-session/?{q}"), loads)


def test_stored_types_do_not_load_the_session(get):
    r, loads = get("include=drs,positions")
    assert r.status_code == 200 and loads == []
    body = r.json()
    assert body["meta"]["available_data"] == ["drs", "positions"]
    assert body["data"]["drs"]["meta"]["row_count"] == 2
    assert body["data"]["positions"]["filters_applied"] == {"driver": None, "limit": None, "sample_interval": 5}


def test_driver_filter_on_stored_rows(get):
    r, loads = get("include=drs&driver=nor")
    assert loads == [] and [x["driver_code"] for x in r.json()["data"]["drs"]["data"]] == ["NOR"]


@pytest.mark.parametrize("query, needed", [("include=drs,track_status", ["track_status"]),        # empty stored row
                                           ("include=drs,positions&driver=NOR", ["positions"])])  # gaps are per driver
def test_only_missing_types_load_the_session(get, query, needed):
    _, loads = get(query)
    assert loads == [needed]
