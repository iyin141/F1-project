"""Celery tasks for the assistant app (routed to the `rag` queue by module)."""
from __future__ import annotations

import logging

from celery import shared_task

from .ingest import ingest_source as _ingest
from .models import DocumentSource

logger = logging.getLogger(__name__)


@shared_task(name="api.assistant.tasks.ingest_document", max_retries=0)
def ingest_document(source_id: int, force: bool = False) -> dict:
    """Parse, chunk, embed and store one DocumentSource. A repeat call for an ingested source does nothing."""
    return _ingest(DocumentSource.objects.get(pk=source_id), force=force)


@shared_task(name="api.assistant.tasks.ingest_pending", max_retries=0)
def ingest_pending(limit: int | None = None) -> dict:
    """Fan out ingest_document for every source without chunks yet (each its own task, so one bad PDF
    does not block the rest)."""
    ids = list(DocumentSource.objects.filter(ingested_at__isnull=True).order_by("pk").values_list("pk", flat=True)[:limit])
    for i in ids:
        ingest_document.delay(i)
    return {"enqueued": len(ids)}


def _runner():
    from .llm import ClaudeRunner

    return ClaudeRunner()


# Tests replace this factory with one returning a FakeRunner (live `claude` is never started in tests).
RUNNER_FACTORY = _runner


@shared_task(name="api.assistant.tasks.ask_question", max_retries=0, soft_time_limit=240, time_limit=300)
def ask_question(task_key: str, question: str, year: int | None = None, round_number: int | None = None,
                 degraded: bool = False, cache_key: str | None = None) -> dict:
    """Answer one question on the rag worker: retrieval and the headless Claude call run here, never in web.
    Every event goes to the task's event stream; the stream always ends with `done` or `error`. `degraded` = answer
    with passages only (no model call). A finished answer is stored under `cache_key` for replay."""
    from celery.exceptions import SoftTimeLimitExceeded

    from . import cache as answer_cache
    from . import gates
    from .agent import run_agent
    from .sse import get_bus

    bus = get_bus()
    events: list[dict] = []

    def emit(event: dict) -> None:
        events.append(event)
        bus.publish(task_key, event)

    result: dict = {}
    try:
        try:
            result = run_agent(question, year, round_number, runner=None if degraded else RUNNER_FACTORY(), emit=emit)
        except SoftTimeLimitExceeded:
            emit({"type": "error", "code": "timeout", "message": "The assistant took too long; try again."})
        ended = [e for e in events if e.get("type") in ("done", "error")]
        if not ended:  # belt and braces: a reader must never wait for an event that will not come
            emit({"type": "error", "code": "internal", "message": "The assistant stopped without an answer."})
            ended = events[-1:]
        last = ended[-1]
        if last["type"] == "error" and last.get("code") in ("auth_expired", "rate_limited"):
            gates.record_health(False, last["code"])
        elif last["type"] == "done" and not degraded and last.get("status") != "off_topic":
            gates.record_health(True)
        if cache_key and last["type"] == "done" and not degraded:
            answer_cache.store(cache_key, events)
    finally:
        gates.inflight_exit()
    return {"task_key": task_key, "ended": last["type"] if events else None, "grounded": result.get("grounded"),
            "status": result.get("status")}


@shared_task(name="api.assistant.tasks.probe_claude", max_retries=0, soft_time_limit=90, time_limit=120)
def probe_claude() -> dict:
    """One tiny structured Haiku call to check the Claude login and quota; the result feeds /api/assistant/health and
    degraded mode. Scheduled by Celery beat every 2 hours (each answer also records its own outcome)."""
    from . import gates
    from .llm import AuthExpired, ClaudeError, ClaudeRunner, RateLimited

    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    try:
        ClaudeRunner(timeout=60).plan('Reply {"ok": true}.', "Reply with the JSON object only.", schema)
        gates.record_health(True)
    except AuthExpired:
        gates.record_health(False, "auth_expired")
    except RateLimited:
        gates.record_health(False, "rate_limited")
    except ClaudeError as exc:
        gates.record_health(False, f"error:{type(exc).__name__}")
    return gates.health()
