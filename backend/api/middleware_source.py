"""Tell the client which data source answered: header X-Data-Source and, for JSON objects, a data_source key.

The tag is set by the process that loaded the session. Answers served from the cache or DB (filled by a worker)
have no tag, so the source is decided from disk: TracingInsights when it has the race and FastF1's cache has no
loaded session for that event, else FastF1.
"""
import json
import re
from pathlib import Path

from api.session import tracinginsights

FASTF1_CACHE = Path(__file__).resolve().parents[1] / "f1_cache"  # backend/f1_cache (/app/f1_cache in the container)


def _norm(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _fastf1_has_event(year, event):
    """A FastF1 folder for the event with car data counts (a failed load leaves a folder without it)."""
    base = FASTF1_CACHE / str(year)
    if not base.is_dir():
        return False
    key = _norm(event)
    return any(key in _norm(d.name) and any(d.rglob("car_data.ff1pkl")) for d in base.iterdir() if d.is_dir())


def _disk_source(year, rnd):
    # available() is None unless TRACINGINSIGHTS_DIR is set and the race exists there
    folder = tracinginsights.available(year, rnd, "R")
    if folder is None or _fastf1_has_event(year, folder.parent.name):
        return "fastf1"
    return tracinginsights.SOURCE


class DataSourceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        found = re.search(r"/(\d{4})/(\d+)/", request.path)
        if not found:
            return response
        year, rnd = int(found[1]), int(found[2])
        source = tracinginsights.sources_used.get((year, rnd)) or _disk_source(year, rnd)
        response["X-Data-Source"] = source
        if response.status_code == 200 and "application/json" in response.get("Content-Type", "") and not getattr(response, "streaming", False):
            try:
                body = json.loads(response.content)
            except ValueError:
                return response
            if isinstance(body, dict) and "data_source" not in body:
                body["data_source"] = source
                response.content = json.dumps(body).encode()
                response["Content-Length"] = str(len(response.content))
        return response
