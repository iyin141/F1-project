"""A failed Jolpica page must raise: truncated careers were being stored as if complete."""
import importlib

import pytest


@pytest.fixture
def client(monkeypatch):
    from api.drivers import jolpica_client

    monkeypatch.delenv("USE_FAKE_JOLPICA", raising=False)
    mod = importlib.reload(jolpica_client)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    yield mod
    monkeypatch.undo()
    importlib.reload(jolpica_client)


class Resp:
    def __init__(self, status, races=(), total=0):
        self.status_code, self._d = status, {"MRData": {"total": str(total), "RaceTable": {"Races": list(races)}}}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self._d


def test_pages_are_joined_and_429_is_retried(client, monkeypatch):
    replies = iter([Resp(200, [1], 150), Resp(429), Resp(200, [2], 150)])
    monkeypatch.setattr(client.requests, "get", lambda *a, **k: next(replies))
    assert client.fetch_all_driver_results("norris") == [1, 2]


def test_failed_page_raises(client, monkeypatch):
    replies = iter([Resp(200, [1], 150), Resp(500)])
    monkeypatch.setattr(client.requests, "get", lambda *a, **k: next(replies))
    with pytest.raises(RuntimeError):
        client.fetch_all_driver_results("norris")
