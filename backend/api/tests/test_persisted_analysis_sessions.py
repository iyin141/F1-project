import pytest

from api.models import DriverLapAnalysis
from api.services import persistence

LAP = {"stint": 1, "lap_number": 2, "lap_time": "0 days 00:01:26.160000", "sector1": None, "sector2": None,
       "sector3": None, "compound": "SOFT", "is_personal_best": True}


@pytest.mark.django_db
@pytest.mark.parametrize("session", ["Q", "FP1", "R"])
def test_persisted_laps_are_read_for_every_session(session):
    # These readers returned None for anything but the race, so qualifying and practice analysis were always empty.
    DriverLapAnalysis.objects.create(year=2026, round_number=22, session=session, driver_code="BOT", payload={"laps": [LAP]})
    out = persistence.get_persisted_lap_analysis(2026, 22, session.lower(), None, None)
    assert out["meta"]["session"] == session and len(out["data"]) == 1
    assert persistence.get_persisted_lap_analysis(2026, 22, "FP2", None, None)["data"] == []
