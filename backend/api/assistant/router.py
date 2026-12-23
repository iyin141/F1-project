"""Deterministic question router: replaces the planner rounds on the public path (no model call, microseconds).

The Dec 22 live test: 13-29 s before the first word, almost all of it planner rounds (each one a `claude -p`
process), and the planner still could not resolve "Article 33.4" or pass the race the page sent to the answer. A
rules assistant has about four kinds of question, and each one has a fixed set of lookups:

    article    "What does Article 33.4 say?"           -> exact article lookup (+ one search)
    race       year + round given, "this race"          -> race-control incidents + search of that year
    precedent  "consistent with past decisions"         -> similar stewards' decisions + search
    rules      anything else about the rules            -> hybrid search, current regulations by default
    off_topic  "write a poem", nothing about F1 at all  -> fixed reply, no model call

Article numbers: letter-prefixed numbers need a dot ("B1.9.5", "C4.1"); plain numbers count only after the word
Article/Art./Appendix ("Article 33.4"), so "a 33.4 second gap", lap times and car numbers are never articles.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .articles import normalise_article
from .tools import CURRENT_YEAR, infer_year

MAX_ARTICLES = 3
OFF_TOPIC_TEXT = ("I only answer questions about the FIA Formula 1 regulations and stewards' decisions, from those "
                  "documents. Try asking about a penalty, a rule or a decision.")

_LETTER_ARTICLE = re.compile(r"(?<![A-Za-z0-9.])([A-F]\d{1,2}(?:\.\d{1,3}){1,3})(?![0-9])")
_NAMED_ARTICLE = re.compile(r"\b(?:article|art\.|appendix)\s*([A-F]?\d{1,2}(?:\.\d{1,3}){0,3})(?![0-9])", re.I)

# Asks for a creative piece or code: off-topic even with F1 words in them ("a poem about Monaco"). Words that also
# appear in real questions ("the story behind car 44's penalty") are NOT here: the Dec 23 re-test refused that one.
_CREATIVE = re.compile(
    r"\b(poem|poems|poetry|haiku|limerick|song lyrics|lyrics|rap verse|joke|jokes|recipe|essay|novel|"
    r"write (?:me )?(?:some |a )?code|python script|sql query|homework|"
    r"write (?:me )?(?:a |an )?(?:song|story|stories|fan ?fic\w*))\b", re.I)
_DOMAIN = re.compile(
    r"\b(f1|formula|fia|steward|stewards|regulation|regulations|rule|rules|article|appendix|penalt\w*|"
    r"race|races|racing|grand prix|gp|lap|laps|qualifying|sprint|grid|pit|pits|pitlane|pit lane|car|cars|driver|"
    r"drivers|team|teams|competitor|competitors|safety car|vsc|virtual|flag|flags|yellow|red|track|circuit|tyre|tyres|"
    r"tire|tires|overtak\w*|collision|incident|incidents|infringement|summons|decision|decisions|reprimand|"
    r"licence|license|points|power unit|gearbox|engine|chassis|mass|weight|fuel|drs|parc ferm\w*|scrutineering|"
    r"marshal|marshals|start|starts|formation|curfew|protest|appeal|disqualif\w*|ban|banned|championship|"
    r"constructor|constructors|aerodynamic\w*|wing|floor|budget cap|cost cap|testing|tyre blanket)\b", re.I)
_PRECEDENT = re.compile(r"\b(consistent|consistency|precedent|precedents|past decisions?|previous decisions?|"
                        r"similar (?:decisions?|cases?|incidents?)|compared? (?:with|to) (?:other|past|previous))\b", re.I)
_RACE = re.compile(r"\b(this race|this grand prix|this gp|this event|at this race|that race)\b", re.I)


@dataclass
class Route:
    question: str
    intent: str                       # article | race | precedent | rules | off_topic
    articles: list[str] = field(default_factory=list)
    year: int | None = None           # the year the request or the question names
    year_source: str = "default"      # request | question | default
    round: int | None = None
    rules_year: int = CURRENT_YEAR    # year used to filter regulation searches

    def as_dict(self) -> dict:
        return {"intent": self.intent, "articles": self.articles, "year": self.year, "year_source": self.year_source,
                "round": self.round, "rules_year": self.rules_year}


def find_articles(question: str) -> list[str]:
    found: list[str] = []
    for m in _NAMED_ARTICLE.finditer(question):
        found.append(normalise_article(m.group(1)))
    for m in _LETTER_ARTICLE.finditer(question):
        found.append(normalise_article(m.group(1)))
    return list(dict.fromkeys(found))[:MAX_ARTICLES]


def is_off_topic(question: str, has_context: bool = False) -> bool:
    """Off-topic = asks for a creative piece or code, or has no F1/rules word at all (and no article, year or race).
    A question with F1 words otherwise always reaches the pipeline; a wrong refusal costs more than one model call."""
    if _CREATIVE.search(question):
        return True
    return not has_context and not _DOMAIN.search(question)


def route(question: str, year: int | None = None, rnd: int | None = None) -> Route:
    q = question.strip()
    articles = find_articles(q)
    if year is not None:
        y, src = year, "request"
    else:
        y = infer_year(q)
        src = "question" if y is not None else "default"
    r = Route(question=q, intent="rules", articles=articles, year=y, year_source=src, round=rnd,
              rules_year=y if y is not None else CURRENT_YEAR)
    if is_off_topic(q, has_context=bool(articles or year or rnd)):
        r.intent = "off_topic"
    elif articles:
        r.intent = "article"
    elif _PRECEDENT.search(q):
        r.intent = "precedent"
    elif rnd is not None or _RACE.search(q):
        r.intent = "race"
    return r


def plan(r: Route) -> list[dict]:
    """The fixed tool calls for a route, in the same shape the planner used to return (validated and run by
    agent.tools_node, at most 3 per round). Regulations and stewards' decisions are searched SEPARATELY: one search
    filtered to 2026 returned mostly decisions and crowded out the 2026 penalty list (Dec 23 re-test, example 1).
    When the question names no year, the rules search of the current year is joined by one of the earlier rules,
    because some rules (super-licence penalty points) are not in the 2026 text that was fetched."""
    q = r.question[:300]
    regs = {"tool": "search_documents", "args": {"query": q, "year": r.rules_year, "scope": "regulations"}}
    decisions = {"tool": "search_documents", "args": {"query": q, "year": r.rules_year, "scope": "decisions"}}
    earlier = {"tool": "search_documents", "args": {"query": q, "before_year": r.rules_year, "scope": "regulations"}}
    default_year = r.year_source == "default"
    if r.intent == "off_topic":
        return []
    if r.intent == "article":
        calls = [{"tool": "get_article", "args": {"number": a, **({"year": r.year} if r.year else {})}} for a in r.articles]
        return (calls + [regs])[:3]
    race_calls = []
    if r.year is not None and r.round is not None:
        race_calls = [{"tool": "get_incidents", "args": {"y": r.year, "r": r.round}}]
    if r.intent == "precedent":
        return (race_calls + [{"tool": "similar_past_decisions", "args": {"offence": q, "n": 5}}, regs])[:3]
    if r.intent == "race":
        return (race_calls + [decisions, regs])[:3]
    return [regs, decisions] + ([earlier] if default_year else [])
