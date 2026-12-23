"""The regression set (evals/regression.jsonl): the Dec 22 live-test questions and the page's example buttons, each
with what a correct answer looks like. Scored on what users see, not recall@8 (which passed every Dec 22 failure):

    intent     the router's decision                       (checked offline in tests and live)
    status     the answer's STATUS is in the allowed set
    article    some cited article starts with this prefix  (the chip label fix)
    year       the cited article (or, with no article, some cited document) is from this year (current rules)
    year_in    every cited regulation is from one of these years (a rule found by falling back across years)
    mentions_any  the answer contains one of these strings
    doc_type   some citation is of this document type
    mentions   the answer text contains this string        (the race the page sent reached the answer)
"""
from __future__ import annotations

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent / "evals" / "regression.jsonl"


def load_cases(path: Path = PATH) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def example_cases(path: Path = PATH) -> list[dict]:
    return [c for c in load_cases(path) if c.get("example")]


def score_case(case: dict, result: dict, citations: list[dict], first_token_s: float | None = None) -> dict:
    """-> {"ok": bool, "checks": {name: bool}, ...}. Pure: tested on recorded results."""
    exp, checks = case.get("expect", {}), {}
    status = result.get("status")
    if "status" in exp:
        checks["status"] = status in exp["status"]
    if "intent" in exp:
        checks["intent"] = result.get("intent") == exp["intent"]
    arts = [c.get("article") or "" for c in citations]
    years = {c.get("year") for c in citations if c.get("kind", "document") == "document" and c.get("year")}
    if exp.get("article"):
        checks["article"] = any(a.upper().startswith(exp["article"].upper()) for a in arts)
    if exp.get("year") and status not in ("not_found", "off_topic"):
        if exp.get("article"):
            hit = [c for c in citations if (c.get("article") or "").upper().startswith(exp["article"].upper())]
            checks["year"] = bool(hit) and all(c.get("year") == exp["year"] for c in hit)
        else:
            checks["year"] = exp["year"] in years
    if exp.get("year_in"):
        reg_years = {c.get("year") for c in citations if (c.get("doc_type") or "").endswith("_regs") and c.get("year")}
        checks["year"] = bool(reg_years) and reg_years <= set(exp["year_in"])
    if exp.get("doc_type"):
        checks["doc_type"] = any(c.get("doc_type") == exp["doc_type"] for c in citations)
    if exp.get("mentions"):
        checks["mentions"] = exp["mentions"] in (result.get("answer") or "")
    if exp.get("mentions_any"):
        checks["mentions"] = any(m in (result.get("answer") or "") for m in exp["mentions_any"])
    if first_token_s is not None and exp.get("max_first_token_s"):
        checks["latency"] = first_token_s <= exp["max_first_token_s"]
    return {"id": case["id"], "ok": all(checks.values()), "checks": checks, "status": status, "articles": arts,
            "years": sorted(years), "first_token_s": first_token_s, "cost_usd": result.get("cost_usd")}
