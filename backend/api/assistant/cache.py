"""Answer cache: a finished answer's event list, replayed for the same question on the same corpus.

Key = corpus version + normalised question + year + round. The corpus version changes whenever a source is
(re)ingested, so an answer built on old chunks is never served after a re-ingest. Example-button answers are warmed
by `manage.py warm_examples` with a longer TTL, so the first click on the page is instant and costs nothing.
"""
from __future__ import annotations

import hashlib
import re

from django.core.cache import cache
from django.db.models import Count, Max

# Part of every key: bump it whenever a code change alters answers, so a deploy never serves answers built by the
# old pipeline (the corpus version only changes on re-ingest). 2 = Dec 23 fixes (regulations searched separately).
PIPELINE_VERSION = "2"
ANSWER_TTL = 24 * 3600
EXAMPLE_TTL = 7 * 24 * 3600
CACHEABLE = ("answered", "partial", "false_premise", "not_found")
_VERSION_KEY = "assistant:corpus_version"


def corpus_version() -> str:
    v = cache.get(_VERSION_KEY)
    if v is None:
        from django.db import DatabaseError

        from .models import DocumentSource

        try:
            agg = DocumentSource.objects.filter(ingested_at__isnull=False).aggregate(n=Count("id"), t=Max("ingested_at"))
        except DatabaseError:
            return "unknown"  # not cached: the next request tries again
        v = f"{agg['n']}-{int(agg['t'].timestamp()) if agg['t'] else 0}"
        cache.set(_VERSION_KEY, v, 600)
    return v


def reset_corpus_version() -> None:
    cache.delete(_VERSION_KEY)


def normalise_question(q: str) -> str:
    return re.sub(r"\s+", " ", q.lower()).strip(" ?!.")


def answer_key(question: str, year: int | None, rnd: int | None) -> str:
    raw = f"{PIPELINE_VERSION}|{corpus_version()}|{normalise_question(question)}|{year or ''}|{rnd or ''}"
    return "assistant:answer:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


def get_cached(key: str) -> list[dict] | None:
    return cache.get(key)


def store(key: str, events: list[dict], ttl: int = ANSWER_TTL) -> bool:
    """Keep a finished answer: the events after `queued`, ending in a cacheable `done`."""
    if not events or events[-1].get("type") != "done" or events[-1].get("status") not in CACHEABLE:
        return False
    kept = [e for e in events if not (e.get("type") == "status" and e.get("phase") == "queued")]
    cache.set(key, kept, ttl)
    return True
