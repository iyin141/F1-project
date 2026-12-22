"""Article numbers inside stored chunk text. Pure Python (no Django at import time), so it is cheap to test.

A chunk is a run of whole paragraphs joined by "\n" (see `chunking.chunk_pages`), and every numbered paragraph starts
with its number ("C4.1 The mass of the car...", "33.4 Should a driver...", "ARTICLE B9: PERSONNEL", "52) ROLLING
START"). So the articles a chunk contains, and where each one's text starts and ends, can be read back from the stored
text without re-parsing the PDF or re-embedding anything. That index is what fixes:

* "What does Article 33.4 say?" -> an exact lookup instead of a semantic search that may miss it;
* a citation chip that said C4 while the answer cited C4.1 (the chunk used to carry only its FIRST article).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Same shapes as chunking.py: "B5.10.1 text", "33.4 text" (needs at least one dot), "ARTICLE B9: ...", "52) TITLE".
_NUM_LINE = re.compile(r"^(?P<num>(?:[A-Z]{1,2})?\d{1,2}(?:\.\d{1,3})+)\s+(?P<rest>[A-Za-z(\"'].*)", re.S)
_ARTICLE_LINE = re.compile(r"^(?:ARTICLE|APPENDIX)\s+(?P<num>[A-Z]{0,2}\d{1,2})\s*[:\-.]?\s*")
_PAREN_ARTICLE = re.compile(r"^(?P<num>\d{1,2})\)\s+[A-Z][A-Z0-9 &'/,\-]{2,80}")

_PREFIX = re.compile(r"^\s*(?:article|art\.?|appendix|section)\s*", re.I)

_CHANGELOG_PHRASES = ("summary of changes", "list of changes", "changes since issue", "changes from issue",
                      "summary of amendments", "list of amendments")
_CHANGE_LINE = re.compile(r"\b(?:amended|added|deleted|removed|new article|renumbered)\b", re.I)


@dataclass(frozen=True)
class ArticleSpan:
    number: str
    start: int
    end: int


def normalise_article(s: str) -> str:
    """"article 33.4" -> "33.4"; "b1.9.5." -> "B1.9.5"; "Art. C4" -> "C4"."""
    s = _PREFIX.sub("", (s or "").strip())
    s = re.sub(r"\s+", "", s).rstrip(".:,;)")
    m = re.match(r"^([A-Za-z]{0,2})(\d.*)$", s)
    return (m.group(1).upper() + m.group(2)) if m else s.upper()


def _line_number(line: str) -> str | None:
    if len(line) < 100:
        m = _ARTICLE_LINE.match(line) or _PAREN_ARTICLE.match(line)
        if m:
            return m["num"]
    m = _NUM_LINE.match(line)
    return m["num"] if m else None


def articles_in_text(text: str) -> list[ArticleSpan]:
    """Every article that starts a line of `text`, with [start, end) character offsets. `end` is where the next
    article starts (or the end of the text). A number inside a sentence ("a 33.4 second gap") is never a span."""
    starts: list[tuple[str, int]] = []
    pos = 0
    for line in text.split("\n"):
        num = _line_number(line.strip())
        if num:
            starts.append((num, pos + (len(line) - len(line.lstrip()))))
        pos += len(line) + 1
    spans = []
    for i, (num, st) in enumerate(starts):
        end = starts[i + 1][1] if i + 1 < len(starts) else len(text)
        spans.append(ArticleSpan(num, st, max(end, st)))
    return spans


def segment(text: str, span: ArticleSpan) -> str:
    return text[span.start:span.end].strip()


def contains_article(numbers: list[str], wanted: str) -> bool:
    """True if `wanted` is one of `numbers` or a parent of one of them ("C4" contains "C4.1")."""
    w = normalise_article(wanted)
    return any(n == w or n.startswith(w + ".") for n in numbers)


def is_changelog_text(text: str) -> bool:
    """A summary-of-changes or list-of-amendments page: article numbers there are references, not rule text. The
    Dec 22 test found Article 54.3 cited at page 3 (such a page) and at pages 58-60 (the rule) in the same rules."""
    low = text.lower()
    if any(p in low for p in _CHANGELOG_PHRASES):
        return True
    return sum(1 for ln in text.split("\n") if _CHANGE_LINE.search(ln) and len(ln) < 160) >= 3
