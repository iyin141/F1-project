"""The stewards assistant pipeline over the headless Claude runner.

Default (router mode, STEWARDS_AGENT_MODE=router), one model call per question:

    route (router.py, no model) -> fixed tool calls -> `sources` event -> answer (ONE claude -p, streamed)
        -> STATUS line parsed and stripped -> citations built in Python from the ids the text cites

Planner mode (STEWARDS_AGENT_MODE=planner, kept for comparison and evals), a LangGraph state machine:

    plan --tools--> tools --> plan --...--> plan --answer--> answer --> END        (at most MAX_ROUNDS tool rounds)

The `claude -p` CLI cannot call our Python tools natively, so the planner node asks it (structured JSON) which tools
to run, or to answer. Python validates and executes the calls in-process, then feeds the results back. The answer
node writes the final text from the Evidence items only and streams it; Python builds the citations from the
evidence ids the text cites, so a source cannot be invented. No evidence = "Evidence not found." without a model call.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Callable, TypedDict

from langgraph.graph import END, StateGraph

from .llm import AuthExpired, BadOutput, ClaudeError, RateLimited, make_planner_runnable
from .articles import contains_article, normalise_article
from .router import OFF_TOPIC_TEXT
from .tools import SPECS, TOOL_NAMES, EXTRACT_CAP, Evidence, ToolContext, ToolError, infer_year, run_tool, validate_call

logger = logging.getLogger(__name__)

MAX_ROUNDS = 4
MAX_CALLS_PER_ROUND = 3
MAX_ANSWER_EVIDENCE = 10  # the answer model reads at most this many items (cost: 18 items cost 6.6 cents)
NOT_FOUND_TEXT = "Evidence not found."
AGENT_MODE = os.environ.get("STEWARDS_AGENT_MODE", "router")   # router (default, 1 model call) | planner (old loop)
STATUSES = ("answered", "partial", "false_premise", "not_found")
DEGRADED_TEXT = ("The written answer is paused right now, so here are the passages that match your question. "
                 "Open a source to read it.")
DEGRADED_SOURCES = 5

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["tools", "answer"]},
        "reasoning": {"type": "string"},
        "tool_calls": {
            "type": "array",
            "items": {"type": "object",
                      "properties": {"tool": {"type": "string", "enum": TOOL_NAMES}, "args": {"type": "object"}},
                      "required": ["tool", "args"]},
        },
    },
    "required": ["action"],
}

PLANNER_SYSTEM = (
    "You plan tool calls for a Formula 1 stewards and rules assistant. You do not answer the question yourself. "
    "Choose tools to gather evidence; set action to \"answer\" once the evidence collected so far is enough, or when "
    "no tool can help. Tools (name: purpose, argument schema):\n"
    + "\n".join(f"- {n}: {s['description']} args={json.dumps(s['schema']['properties'])}" for n, s in SPECS.items())
    + "\nRules: your first round must call at least one tool; at most 3 tool calls per round; never repeat a call you already made; use search_documents for rule "
    "and ruling questions (rephrase the query for retrieval, keep article numbers if the user gave them, and pass year "
    "whenever the question or the request context names a regulation year); use the "
    "get_* tools only for a specific race (year y and round r); use similar_past_decisions for precedent. "
    "Reply with the JSON object only."
)

ANSWER_SYSTEM = (
    "You are the stewards and rules assistant of F1 Control Room. Answer ONLY from the evidence items provided; "
    "outside knowledge is not allowed.\n"
    "Start your reply with exactly one line `STATUS: <value>`, then a blank line, then the answer. Values: "
    "answered (the evidence answers the question); partial (it answers part: say which part is missing); "
    "false_premise (the question assumes something the evidence contradicts, such as a wrong article, penalty or fact: "
    "say so plainly and give what the evidence actually says, with citations); not_found (the evidence does not "
    "address the question). If the evidence shows the rule that applies but no exception of the kind asked about (for "
    "example the power unit element limits, with nothing about red flags), that is an answer: give the rule, say the "
    "evidence names no such exception, and use partial; not_found is only for evidence that does not touch the subject.\n"
    "Cite every claim with the evidence id in square brackets, for example [E2] or [E1][E3]; never cite an id that is "
    "not in the list. When you name an article, write its number exactly as the evidence prints it, in the same "
    "sentence as its citation, and give the page when the evidence gives it. The current regulations are those of the "
    "rules year in the request context unless the question names another year. Prefer rules-year evidence; use an "
    "earlier year's regulations only when the rules-year evidence does not cover the point, and then say which year you "
    "are quoting and that the current rules may differ. Use stewards' decisions as examples of how a rule was applied, "
    "not as the rule itself. Quote at most 300 characters in any one quotation, and otherwise paraphrase; never "
    "reproduce long passages of the regulations. For not_found, write \"Evidence not found.\" and one sentence saying "
    "what was searched. Be concise (under 200 words)."
)

_CITE = re.compile(r"\[(E\d+(?:\s*,\s*E\d+)*)\]")
_LONG_QUOTE = re.compile(r"\"([^\"]{%d,})\"|“([^”]{%d,})”" % (EXTRACT_CAP + 1, EXTRACT_CAP + 1))


class AgentState(TypedDict, total=False):
    question: str
    year: int | None
    round: int | None
    evidence: list[Evidence]
    observations: list[str]
    calls_made: list[str]
    rounds: int
    plan: dict
    answer: str
    result: dict


# ---------- pure helpers (unit-tested) ----------

def evidence_for_prompt(items: list[Evidence]) -> str:
    out = []
    for e in items:
        head = f"[{e.id}] ({e.kind}) {e.label}"
        if e.article:
            head += f" | article {e.article}"
        if e.page:
            head += f" | page {e.page}"
        if e.section:
            head += f" | section {e.section}"
        if e.year:
            head += f" | year {e.year}"
        out.append(f"{head}\n{e.text}")
    return "\n\n".join(out)


def select_for_answer(evidence: list[Evidence], cap: int = MAX_ANSWER_EVIDENCE) -> list[Evidence]:
    """At most `cap` items: best-ranked first across all tool calls (every call's top hit before any call's second),
    data items (rank 0) always first; kept in their original id order so ids stay stable."""
    order = {e.id: i for i, e in enumerate(evidence)}
    keep = sorted(evidence, key=lambda e: (e.meta.get("rank", 0), order[e.id]))[:cap]
    return sorted(keep, key=lambda e: order[e.id])


_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_ANY_ARTICLE = re.compile(r"(?<![A-Za-z0-9.])([A-F]?\d{1,2}(?:\.\d{1,3}){1,3}|[A-F]\d{1,2})(?![0-9A-Za-z])")
_WORD = re.compile(r"[a-z0-9]+(?:\.[a-z0-9]+)*")
_STOP = frozenset("the a an and or of to in on at for by with is are was be it this that as from not no any its "
                  "their which who whom what when where how can may must shall under during after before than then "
                  "into out up down if so such each per there these those has have had been will would should could "
                  "e1 e2 e3 e4 e5 e6 e7 e8 e9 e10".split())


def _sentences_citing(answer: str, eid: str) -> list[str]:
    out = []
    for sent in _SENTENCE.split(answer):
        ids = {x for m in _CITE.finditer(sent) for x in re.split(r"\s*,\s*", m.group(1))}
        if eid in ids:
            out.append(sent)
    return out


def claim_article(sentences: list[str], e: Evidence) -> str:
    """The article a citation supports: the first article the citing sentences name that the evidence contains
    (exactly, else as a parent: "C4" when the chunk holds C4.1), else the evidence's own (first) article. The Dec 22
    test showed chips labelled C4 and C4.3.2 for claims about C4.1 and C4.5.2."""
    nums = e.articles or ([e.article] if e.article else [])
    mentioned = [normalise_article(m.group(1)) for s in sentences for m in _ANY_ARTICLE.finditer(_CITE.sub(" ", s))]
    for want in mentioned:
        if want in nums:
            return want
    for want in mentioned:
        if contains_article(nums, want):
            return want
    return e.article


def best_extract(text: str, query: str, cap: int = EXTRACT_CAP) -> str:
    """The <= `cap`-character window of `text` (whitespace normalised) that shares the most words with `query` (the
    sentences citing it), starting at a sentence or clause boundary and ending at a word boundary. Always a verbatim
    substring of the normalised text: a stewards' decision used to be quoted by its letterhead (its first 300 chars)."""
    norm = " ".join(text.split())
    if len(norm) <= cap:
        return norm
    want = {w for w in _WORD.findall(_CITE.sub(" ", query).lower()) if w not in _STOP and len(w) > 2}
    starts = {0, *(m.end() for m in re.finditer(r"[.;:]\s+|\s(?=[A-Z]?\d{1,2}\.\d)", norm))}
    starts |= {m.end() for m in re.finditer(r"\s+", norm) if m.end() % 60 < 8}  # word starts, for text without full stops
    starts = sorted(starts)
    best, best_score = 0, -1
    for st in starts:
        if st >= len(norm) - 20:
            continue
        window = set(_WORD.findall(norm[st:st + cap].lower()))
        score = len(want & window)
        if score > best_score:
            best, best_score = st, score
    if best_score <= 0:
        best = 0
    piece = norm[best:best + cap]
    if best + cap < len(norm) and " " in piece:
        piece = piece.rsplit(" ", 1)[0]
    piece = piece.strip()
    assert piece in norm  # verbatim: the extract is quoted to users as the source's own words
    return piece


def build_citations(answer: str, evidence: list[Evidence]) -> tuple[list[dict], list[str]]:
    """Evidence ids cited in the text, in order of first appearance -> (citations, unknown ids). Each citation
    carries document title, page, the article the citing sentence names, section, year, FIA source URL and a
    <=300-char verbatim extract chosen to match the claim."""
    by_id = {e.id: e for e in evidence}
    seen, cites, unknown = set(), [], []
    for m in _CITE.finditer(answer):
        for eid in re.split(r"\s*,\s*", m.group(1)):
            if eid in seen:
                continue
            seen.add(eid)
            if eid in by_id:
                e = by_id[eid]
                c = e.citation()
                sents = _sentences_citing(answer, eid)
                if e.kind == "document":
                    c["article"] = claim_article(sents, e)
                    c["extract"] = best_extract(e.text, " ".join(sents))
                c["n"] = len(cites) + 1
                cites.append(c)
            else:
                unknown.append(eid)
    return cites, unknown


def long_quotes(answer: str) -> int:
    """Quotations longer than the 300-character cap (reported in the done event; the text is already streamed)."""
    return len(_LONG_QUOTE.findall(answer))


def is_not_found(answer: str) -> bool:
    return answer.strip().lower().startswith("evidence not found")


_STATUS_LINE = re.compile(r"^\s*\**STATUS\**\s*:\s*\**\s*([A-Za-z_ ]+?)\s*\**\s*(?:\n|$)", re.I)


def parse_status(text: str) -> tuple[str, str]:
    """(status, body). The answer opens with `STATUS: <value>`; a missing or unknown line falls back to the old rule
    (a body starting "Evidence not found" is not_found, anything else answered) so an off-format reply still shows."""
    m = _STATUS_LINE.match(text or "")
    if m:
        value = m.group(1).strip().lower().replace(" ", "_")
        if value in STATUSES:
            return value, text[m.end():].lstrip("\n").lstrip()
    body = (text or "").strip()
    return ("not_found" if is_not_found(body) else "answered"), body


class StatusFilter:
    """Holds streamed tokens back until the STATUS line is complete, so it never reaches the page. Text that does not
    start with "STATUS:" is released as soon as that is clear (at most a few characters late)."""

    PREFIX = "STATUS:"

    def __init__(self):
        self.buf = ""
        self.decided = False
        self._trim = False   # drop the blank line(s) after the status line

    def feed(self, delta: str) -> str:
        if self.decided:
            return self._out(delta)
        self.buf += delta
        head = self.buf.lstrip().lstrip("*").upper()
        if head and not (head.startswith(self.PREFIX) or self.PREFIX.startswith(head)):
            self.decided = True
            out, self.buf = self.buf, ""
            return out
        if head.startswith(self.PREFIX) and ("\n" in self.buf.lstrip() or len(self.buf) > 80):
            self.decided = True
            rest = self.buf.lstrip().split("\n", 1)
            self.buf = ""
            self._trim = True
            return self._out(rest[1] if len(rest) > 1 else "")
        return ""

    def _out(self, text: str) -> str:
        if self._trim:
            text = text.lstrip("\n ")
            if text:
                self._trim = False
        return text

    def finish(self) -> str:
        if self.decided:
            return ""
        out, self.buf, self.decided = self.buf, "", True
        return "" if out.lstrip().upper().startswith(self.PREFIX) else out


def planner_prompt(state: AgentState) -> str:
    ev = "\n".join(
        f"- [{e.id}] {e.tool}: {e.label}" + (f" (article {e.article}, p.{e.page})" if e.article else "") + f": {e.extract[:160]}"
        for e in state.get("evidence", [])
    ) or "(none yet)"
    obs = "\n".join(f"- {o}" for o in state.get("observations", [])) or "(none)"
    ctx = []
    if state.get("year"):
        ctx.append(f"year={state['year']}")
    if state.get("round"):
        ctx.append(f"round={state['round']}")
    return (f"Question: {state['question']}\nRequest context: {', '.join(ctx) or 'none'}\n"
            f"Tool round {state.get('rounds', 0) + 1} of at most {MAX_ROUNDS}.\n"
            f"Calls already made:\n" + ("\n".join(f"- {c}" for c in state.get("calls_made", [])) or "(none)")
            + f"\nEvidence so far:\n{ev}\nProblems with earlier calls:\n{obs}")


# ---------- graph ----------

def _cfg(config) -> dict:
    return config["configurable"]


def _first_round_search(state: AgentState, why: str) -> dict:
    """The planner must look before it answers: a first-round 'answer' (or a failed plan) becomes a plain search of the
    question. Observed in the 3d live eval: Haiku at low effort answered a rules question with no tool call at all,
    which can only end in a false 'Evidence not found.'"""
    logger.info("[assistant] first round forced to search_documents (%s)", why)
    return {"action": "tools", "forced_search": why,
            "tool_calls": [{"tool": "search_documents", "args": {"query": state["question"][:300]}}]}


def plan_node(state: AgentState, config) -> dict:
    c = _cfg(config)
    if state.get("rounds", 0) >= MAX_ROUNDS:  # bound: after the 4th tool round the only way out is the answer
        return {"plan": {"action": "answer", "forced": True}}
    c["emit"]({"type": "status", "phase": "solving", "message": "Deciding what to look up"})
    first = state.get("rounds", 0) == 0
    try:
        plan = c["planner"].invoke(planner_prompt(state))
    except BadOutput:
        logger.warning("[assistant] planner returned bad JSON twice")
        return {"plan": _first_round_search(state, "bad planner output") if first else {"action": "answer", "planner_failed": True}}
    if not isinstance(plan, dict) or plan.get("action") not in ("tools", "answer"):
        return {"plan": _first_round_search(state, "invalid plan") if first else {"action": "answer", "planner_failed": True}}
    if first and (plan["action"] == "answer" or not plan.get("tool_calls")):
        plan = _first_round_search(state, "planner answered without looking")
    return {"plan": plan}


def route_after_plan(state: AgentState) -> str:
    return "tools" if state["plan"].get("action") == "tools" else "answer"


def _doc_key(e: Evidence) -> tuple:
    return (e.url, e.page, " ".join(e.text.split())[:200])


def tools_node(state: AgentState, config) -> dict:
    c = _cfg(config)
    ctx: ToolContext = c["ctx"]
    calls = state["plan"].get("tool_calls") or []
    evidence = list(state.get("evidence", []))
    observations, made = [], list(state.get("calls_made", []))
    if not calls:
        observations.append("action was 'tools' but no tool_calls were given")
    names = [x.get("tool") for x in calls[:MAX_CALLS_PER_ROUND] if isinstance(x, dict)]
    c["emit"]({"type": "status", "phase": "searching", "message": state["plan"].get("message") or "Searching", "tools": names})

    counter = [len(evidence)]

    def next_id():  # a counter, NOT len(evidence): the list only grows after a call returns, so every hit of one call
        counter[0] += 1  # used to get the same id (the 3d live eval showed citations pointing at the wrong documents)
        return f"E{counter[0]}"

    for call in calls[:MAX_CALLS_PER_ROUND]:
        name = call.get("tool") if isinstance(call, dict) else None
        try:
            args = validate_call(name, call.get("args", {}), ctx)
            sig = f"{name}({json.dumps(args, sort_keys=True)})"
            if sig in made:
                observations.append(f"{sig} was already called; its results are in the evidence")
                continue
            made.append(sig)
            found = run_tool(name, args, ctx, next_id)
            seen = {_doc_key(e) for e in evidence if e.kind == "document"}
            found = [e for e in found if e.kind != "document" or _doc_key(e) not in seen]  # same passage, two calls
            evidence += found
            if not found:
                observations.append(f"{sig} returned nothing")
        except ToolError as exc:
            observations.append(str(exc))
        except Exception as exc:  # noqa: BLE001  a failing tool must not kill the question
            logger.exception("[assistant] tool %s failed", name)
            observations.append(f"{name} failed: {type(exc).__name__}")
    return {"evidence": evidence, "observations": observations, "calls_made": made, "rounds": state.get("rounds", 0) + 1}


def answer_context(state: AgentState, route: dict | None, shown: list[Evidence]) -> str:
    """The request facts the answer model needs: the race the page sent (the Dec 22 test: "this race is not
    specified" although the request carried 2024 round 8), the rules year, and any article that came from another year."""
    lines = []
    if state.get("year"):
        lines.append(f"Race or season the user selected: {state['year']}" + (f" round {state['round']}" if state.get("round") else ""))
    rules_year = (route or {}).get("rules_year")
    if rules_year:
        lines.append(f"Rules year: {rules_year}")
        if any(e.year and e.year < rules_year and e.doc_type.endswith("_regs") for e in shown):
            lines.append(f"Regulations from before {rules_year} are included only as a fallback.")
    for e in shown:
        fb = e.meta.get("fallback_from")
        if fb:
            lines.append(f"Article {e.article} is not in the {fb} regulations; [{e.id}] is the {e.meta.get('year_used')} text. Say so.")
    return "Request context:\n" + ("\n".join(f"- {x}" for x in lines) or "- none") + "\n\n"


def _done(emit, base: dict, text: str, status: str, cites: list, unknown=(), **extra) -> dict:
    result = {**base, "answer": text, "status": status, "not_found": status == "not_found" and not cites,
              "citations": len(cites), "invalid_citations": list(unknown),
              "grounded": (status in ("not_found", "off_topic") and not cites) or (bool(cites) and not unknown),
              "long_quotes": long_quotes(text), "years_cited": sorted({c["year"] for c in cites if c.get("year")}), **extra}
    emit({"type": "done", **result})
    return result


def answer_node(state: AgentState, config) -> dict:
    c = _cfg(config)
    emit, runner = c["emit"], c["runner"]
    route = c.get("route")
    evidence = state.get("evidence", [])
    base = {"rounds": state.get("rounds", 0), "tools_used": sorted({e.tool for e in evidence}),
            "evidence_items": len(evidence), "model_answer": getattr(runner, "answer_model", None),
            "intent": (route or {}).get("intent"), "year_used": (route or {}).get("rules_year"), "degraded": runner is None}
    cost = lambda: getattr(runner, "cost_usd", 0.0) if runner is not None else 0.0  # noqa: E731
    if not evidence:  # nothing found: say so without spending a model call
        emit({"type": "status", "phase": "composing", "message": "Nothing matched"})
        emit({"type": "token", "text": NOT_FOUND_TEXT})
        emit({"type": "citations", "citations": []})
        result = _done(emit, base, NOT_FOUND_TEXT, "not_found", [], cost_usd=cost())
        return {"answer": NOT_FOUND_TEXT, "result": result}
    shown = select_for_answer(evidence)
    base["evidence_used"] = len(shown)
    if runner is None:  # degraded mode (budget spent or the Claude login is down): passages, no model call
        top = shown[:DEGRADED_SOURCES]
        emit({"type": "status", "phase": "composing", "message": "Showing the matching passages"})
        emit({"type": "token", "text": DEGRADED_TEXT})
        cites = []
        for i, e in enumerate(top, 1):
            ci = e.citation()
            ci["n"] = i
            cites.append(ci)
        emit({"type": "citations", "citations": cites})
        result = _done(emit, base, DEGRADED_TEXT, "degraded", cites, cost_usd=0.0)
        result["grounded"] = True
        return {"answer": DEGRADED_TEXT, "result": result}
    emit({"type": "status", "phase": "composing", "message": "Writing the answer"})
    prompt = (f"Question: {state['question']}\n\n{answer_context(state, route, shown)}"
              f"Evidence:\n{evidence_for_prompt(shown)}\n\nAnswer the question.")
    text, flt = "", StatusFilter()
    for kind, value in runner.stream_answer(prompt, ANSWER_SYSTEM):
        if kind == "delta":
            text += value
            out = flt.feed(value)
            if out:
                emit({"type": "token", "text": out})
        else:
            text = value.get("text") or text
    tail = flt.finish()
    if tail:
        emit({"type": "token", "text": tail})
    status, body = parse_status(text)
    cites, unknown = build_citations(body, shown)  # every status keeps its citations; only what the model saw counts
    emit({"type": "citations", "citations": cites})
    result = _done(emit, base, body, status, cites, unknown, cost_usd=cost())
    return {"answer": body, "result": result}


def build_graph():
    g = StateGraph(AgentState)
    g.add_node("plan", plan_node)
    g.add_node("tools", tools_node)
    g.add_node("answer", answer_node)
    g.set_entry_point("plan")
    g.add_conditional_edges("plan", route_after_plan, {"tools": "tools", "answer": "answer"})
    g.add_edge("tools", "plan")
    g.add_edge("answer", END)
    return g.compile()


_GRAPH = None


def _search_message(r) -> str:
    if r.intent == "article":
        return "Looking up Article " + ", ".join(r.articles)
    if r.intent == "race" and r.year and r.round:
        return f"Reading race control for {r.year} round {r.round} and the {r.rules_year} rules"
    if r.intent == "precedent":
        return "Looking for similar stewards' decisions"
    return f"Searching the {r.rules_year} regulations and stewards' decisions"


def sources_event(evidence: list[Evidence]) -> dict:
    return {"type": "sources", "items": [
        {"id": e.id, "label": e.label, "article": e.article, "year": e.year, "doc_type": e.doc_type, "page": e.page}
        for e in select_for_answer(evidence)]}


def _run_router(question, year, rnd, *, runner, emit, retrieve) -> dict:
    from . import router

    r = router.route(question, year, rnd)
    route = r.as_dict()
    emit({"type": "status", "phase": "solving", "message": "Reading the question", "intent": r.intent})
    cfg = {"configurable": {"emit": emit, "runner": runner, "route": route,
                            "ctx": ToolContext(year=r.year, round=rnd, retrieve=retrieve)}}
    state: dict = {"question": question, "year": r.year, "round": rnd, "evidence": [], "observations": [],
                   "calls_made": [], "rounds": 0}
    if r.intent == "off_topic":  # also gated in the view; here as defence in depth. No tools, no model call.
        emit({"type": "token", "text": OFF_TOPIC_TEXT})
        emit({"type": "citations", "citations": []})
        base = {"rounds": 0, "tools_used": [], "evidence_items": 0, "model_answer": None, "intent": "off_topic",
                "year_used": None, "degraded": False}
        return {"result": _done(emit, base, OFF_TOPIC_TEXT, "off_topic", [], cost_usd=0.0), "evidence": []}
    state["plan"] = {"action": "tools", "tool_calls": router.plan(r), "message": _search_message(r)}
    state.update(tools_node(state, cfg))
    if not state["evidence"] and r.year_source == "default":  # nothing at all: try every year and type once
        state["plan"] = {"action": "tools", "message": "Searching every year",
                         "tool_calls": [{"tool": "search_documents", "args": {"query": question[:300]}}]}
        state.update(tools_node(state, cfg))
        route["rules_year"] = None
    if state["evidence"]:
        emit(sources_event(state["evidence"]))
    out = answer_node(state, cfg)
    return {"result": out["result"], "evidence": state["evidence"]}


def _run_planner(question, year, rnd, *, runner, emit, retrieve) -> dict:
    global _GRAPH
    _GRAPH = _GRAPH or build_graph()
    year = year if year is not None else infer_year(question)
    planner = make_planner_runnable(runner, PLANNER_SYSTEM, PLAN_SCHEMA)
    ctx = ToolContext(year=year, round=rnd, retrieve=retrieve)
    out = _GRAPH.invoke(
        {"question": question, "year": year, "round": rnd, "evidence": [], "observations": [], "calls_made": [], "rounds": 0},
        config={"configurable": {"emit": emit, "runner": runner, "planner": planner, "ctx": ctx,
                                 "route": {"rules_year": year, "intent": "planner"}}, "recursion_limit": 40},
    )
    return {"result": out.get("result"), "evidence": out.get("evidence", [])}


def run_agent(question: str, year: int | None, rnd: int | None, *, runner, emit: Callable[[dict], None],
              retrieve: Callable | None = None, mode: str | None = None) -> dict:
    """Run one question. Events go to `emit` (status, sources, token, citations, done | error). Returns the final
    result dict. `runner=None` is degraded mode (retrieval only, no model call). `mode`: router (default) | planner."""
    mode = mode or AGENT_MODE
    if runner is None:
        mode = "router"
    try:
        run = _run_planner if mode == "planner" else _run_router
        out = run(question, year, rnd, runner=runner, emit=emit, retrieve=retrieve)
        # `_evidence` is for the evaluation harness only (full chunk text): it is never part of an emitted event
        return {**out["result"], "_evidence": out["evidence"]} if out.get("result") else {}
    except AuthExpired:
        emit({"type": "error", "code": "auth_expired", "message": "The assistant's Claude login has expired; the operator must renew it."})
    except RateLimited:
        emit({"type": "error", "code": "rate_limited", "message": "The assistant hit its usage limit; try again later."})
    except ClaudeError as exc:
        logger.error("[assistant] claude failed: %s", exc)
        emit({"type": "error", "code": "llm_failed", "message": "The assistant could not produce an answer."})
    except Exception:  # noqa: BLE001
        logger.exception("[assistant] agent crashed")
        emit({"type": "error", "code": "internal", "message": "The assistant failed unexpectedly."})
    return {}
