from unittest.mock import patch

import pytest

from api.models import TaskRecord
from api.workers.tier4_telemetry.populate_telemetry_overlay import _wait_for_stored_overlay

ARGS = dict(year=2026, round_number=22, session="FP2", driver_a="ANT", driver_b="RUS")


@pytest.mark.django_db
def test_waits_while_session_cache_runs_then_returns_stored():
    # FastF1 refused, so the overlay must come from the telemetry the session cache task stores.
    TaskRecord.objects.create(task_key="telemetry_session_cache:2026:22:FP2", status="running")
    stored = {"meta": {"can_proceed": True}, "traces": []}
    with patch("api.services.analysis.fetch_telemetry_overlay", side_effect=[None, None, stored]) as f:
        assert _wait_for_stored_overlay(ARGS, poll=0) is stored
    assert f.call_count == 3


@pytest.mark.django_db
def test_stops_when_session_cache_finished_without_data():
    TaskRecord.objects.create(task_key="telemetry_session_cache:2026:22:FP2", status="failed")
    with patch("api.services.analysis.fetch_telemetry_overlay", return_value=None) as f:
        assert _wait_for_stored_overlay(ARGS, poll=0) is None
    assert f.call_count == 1
