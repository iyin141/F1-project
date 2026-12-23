"""POST /api/assistant/ask: validate, enqueue a `rag`-queue task, stream its events as Server-Sent Events.

Auth, permission and throttle classes are the project defaults (APIKeyAuthentication, IsAPIKeyAuthenticated,
APIKeyThrottle), the same as every analysis view. The throttle cost comes from `request.endpoint_type`; it is set in
`initial()` BEFORE the throttle runs (views that set it inside get() only affect the response, not the cost).
"""
import logging
import re
import uuid

from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.response import Response
from rest_framework.views import APIView

from . import cache as answer_cache
from . import gates, sse
from .router import OFF_TOPIC_TEXT, route
from .tasks import ask_question

logger = logging.getLogger(__name__)


class IgnoreClientContentNegotiation(DefaultContentNegotiation):
    """The browser's EventSource and fetch-based SSE clients send `Accept: text/event-stream`, which no DRF renderer offers, so DRF
    answered 406 before the view ran. These endpoints decide their own response type (a text/event-stream stream, or JSON for errors),
    so the client's Accept header is ignored here."""

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type


class AskSerializer(serializers.Serializer):
    question = serializers.CharField(min_length=3, max_length=1000, trim_whitespace=True)
    year = serializers.IntegerField(min_value=2018, max_value=2030, required=False)
    round = serializers.IntegerField(min_value=1, max_value=30, required=False)

    def validate(self, attrs):
        if "round" in attrs and "year" not in attrs:
            raise serializers.ValidationError({"round": "round needs year"})
        return attrs


class AskAPIView(APIView):
    content_negotiation_class = IgnoreClientContentNegotiation

    def initial(self, request, *args, **kwargs):
        request.endpoint_type = "assistant_ask"  # before the throttle: an assistant call costs more
        super().initial(request, *args, **kwargs)

    @extend_schema(
        operation_id="assistant_ask",
        summary="Ask the stewards and rules assistant",
        description=(
            "Answers from FIA regulations, stewards' decisions and our race data only, with citations (document, page, "
            "article, FIA source URL, a quote of at most 300 characters). The answer is produced on the `rag` worker and "
            "streamed as Server-Sent Events: `status` (phase: queued, solving, searching, composing), `sources` (the "
            "passages being read), `token` (text), `citations`, then `done` (or `error`). `done.status` is answered, "
            "partial, false_premise, not_found, off_topic or degraded (passages only, no written answer). With no "
            "evidence the answer is \"Evidence not found.\" Error codes include visitor_limit and busy."
        ),
        request=AskSerializer,
        responses={200: OpenApiResponse(description="text/event-stream"), 400: OpenApiResponse(description="Invalid body")},
    )
    def post(self, request):
        ser = AskSerializer(data=request.data)
        if not ser.is_valid():
            return Response({"error": ser.errors}, status=400)
        d = ser.validated_data
        question, year, rnd = d["question"], d.get("year"), d.get("round")
        task_key = f"ask-{uuid.uuid4().hex}"
        bus = sse.get_bus()
        queued = {"type": "status", "phase": "queued", "message": "Queued", "task_key": task_key}

        def reply(events):  # answered here, without a worker slot or a model call
            for ev in [queued, *events]:
                bus.publish(task_key, ev)
            return sse.sse_response(task_key, bus)

        if route(question, year, rnd).intent == "off_topic":
            return reply(off_topic_events())
        key = answer_cache.answer_key(question, year, rnd)
        cached = answer_cache.get_cached(key)
        if cached:
            return reply([{**e, "cached": True, "cost_usd": 0.0, "original_cost_usd": e.get("cost_usd")}
                          if e.get("type") == "done" else e for e in cached])
        vid, source = gates.visitor_id(request)
        gates.count_identity(source)
        allowed, which = gates.visitor_allowed(vid, source)
        if not allowed:
            logger.info("assistant.visitor_limit source=%s limit=%s", source, which)
            if which == "day":
                return reply([{"type": "error", "code": "visitor_daily_limit", "limit": "day",
                               "message": "You have reached today's question limit. Saved example answers still work; "
                                          "try your own questions again tomorrow."}])
            return reply([{"type": "error", "code": "visitor_limit", "limit": "minute",
                           "message": "You have asked a lot of questions in a short time. Wait a minute, then try again."}])
        if not gates.inflight_enter():
            return reply([{"type": "error", "code": "busy",
                           "message": "The assistant is answering other questions right now. Try again in a minute."}])
        degraded = not gates.budget_take() or gates.claude_down()
        bus.publish(task_key, queued)
        try:
            ask_question.delay(task_key, question, year, rnd, degraded=degraded, cache_key=key)
        except Exception:
            gates.inflight_exit()
            raise
        return sse.sse_response(task_key, bus)


def off_topic_events() -> list[dict]:
    done = {"type": "done", "answer": OFF_TOPIC_TEXT, "status": "off_topic", "not_found": False, "grounded": True,
            "citations": 0, "invalid_citations": [], "long_quotes": 0, "rounds": 0, "tools_used": [], "evidence_items": 0,
            "intent": "off_topic", "year_used": None, "years_cited": [], "degraded": False, "cost_usd": 0.0}
    return [{"type": "token", "text": OFF_TOPIC_TEXT}, {"type": "citations", "citations": []}, done]


class AssistantHealthAPIView(APIView):
    """GET /api/assistant/health: the last recorded state of the Claude login, today's question budget, questions in
    flight and the corpus version. Reads the cache only: it never starts the CLI (the worker records every answer's
    outcome, and the `probe_claude` beat task checks every two hours)."""

    @extend_schema(operation_id="assistant_health", summary="Stewards assistant health",
                   responses={200: OpenApiResponse(description="JSON")})
    def get(self, request):
        return Response({
            "claude": gates.health(),
            "budget": {"used_today": gates.budget_used(), "daily_limit": gates.daily_limit()},
            "inflight": gates.inflight(), "max_inflight": gates.max_inflight(),
            # where today's visitor identities came from: "signed" means the frontend's X-Visitor-Sig verified;
            # only x-real-ip / remote_addr means the shared secret is missing on one side (per-visitor limits are off)
            "visitor_identity_today": gates.identity_counts(),
            "visitor_limits": {"per_minute": gates.visitor_limits()[0], "per_day": gates.visitor_limits()[1],
                               "apply_to_unsigned": gates.limit_unsigned()},
            "corpus_version": answer_cache.corpus_version(),
            "degraded": gates.claude_down() or gates.budget_used() >= gates.daily_limit(),
        })


TASK_KEY = re.compile(r"^ask-[0-9a-f]{32}$")


class AskEventsAPIView(APIView):
    content_negotiation_class = IgnoreClientContentNegotiation

    """GET /api/assistant/ask/<task_key>/events: replay and follow the events of a question already asked.

    Resume after a dropped connection with the standard `Last-Event-ID` header (or `?from=<seq>`): the stream
    continues after that event id. Events are kept 15 minutes. Same auth and throttle as the other endpoints."""

    @extend_schema(
        operation_id="assistant_ask_events",
        summary="Reconnect to the event stream of a question",
        description="Same event format as POST /api/assistant/ask. 404 when the task key is unknown or its events expired.",
        responses={200: OpenApiResponse(description="text/event-stream"), 404: OpenApiResponse(description="Unknown or expired")},
    )
    def get(self, request, task_key):
        if not TASK_KEY.match(task_key):
            return Response({"error": "invalid task key"}, status=404)
        bus = sse.get_bus()
        if not bus.exists(task_key):
            return Response({"error": "unknown or expired task key"}, status=404)
        try:
            if request.headers.get("Last-Event-ID") is not None:
                start = int(request.headers["Last-Event-ID"]) + 1   # SSE: resume AFTER the last event seen
            else:
                start = int(request.query_params.get("from", 0))
        except ValueError:
            return Response({"error": "Last-Event-ID / from must be an integer"}, status=400)
        start = max(start, 0)
        return sse.sse_response(task_key, bus, start)
