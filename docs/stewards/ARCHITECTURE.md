# Ask the Stewards: council verdict and the new architecture (Dec 22, 2026)

This replaces the planner-driven design described in `backend/api/assistant/README.md` (phase 3c). It comes from
the live test of Dec 22 (13 questions, 12 bugs) and a five-advisor council with anonymous peer review. The step-by-step
build is in `IMPLEMENTATION_PROMPT.md`; everything that has to run on the VM is in `VM_RUNBOOK.md`.

## 1. Council verdict

**Question put to the council:** design the next architecture and the ordered fix list, and say where the earlier
15-item plan is wrong.

**Peer review:** all five anonymous reviewers rated the Executor's plan strongest (the only one a coding agent could
follow without inventing anything) and the Expansionist's the biggest blind spot (new data products while the subscription
has no protection and the first word takes 24 s).

### Where the council agrees
- The planner loop is the problem, not a tuning knob. It is about 20 of the 24 seconds before the first word, it never
  passed year or round to the answer, and it still could not resolve "33.4". Replace it with a deterministic router
  and one answer call. (First Principles, Contrarian, Executor; the Outsider and Expansionist accept a router.)
- "Article" must stop being one string on a chunk. Store every article a chunk contains with its character offsets,
  look articles up by number, fall back across years and say which year was used.
- Not-found must be a field the answer returns, never `startswith("Evidence not found")`.
- Do not fetch 2022-2025 stewards' decisions to rescue one example button. Change the button. (Four of five; the
  Expansionist dissented. The fetch stays in the runbook as an optional, off-hours phase.)
- Every item needs an acceptance check; the page's own examples and the 13 live questions become a regression set.

### Where the council clashes
- **Delete the planner or keep one round.** The Contrarian and First Principles Thinker: delete it. The Executor:
  keep one planner round for questions the router can't classify. Chairman: the router is the default path with one
  answer call; the old planner loop stays in the code behind `STEWARDS_AGENT_MODE=planner` for comparison and the
  existing tests, and is not used by the public page.
- **Per-visitor limit or global cap.** The Executor and Outsider wanted a per-visitor limit; the Contrarian and First
  Principles Thinker said only a global daily cap protects a personal subscription from distributed abuse. Chairman:
  both. The global cap trips a degraded mode (passages without a written answer) instead of failing.
- **Precomputed example answers.** Real pipeline output stored as cache entries (Outsider, First Principles) rather
  than a hand-written table (Executor). Chairman: cache entries keyed on the corpus version, warmed by a command.

### Blind spots the peer review caught
- The status line arrives in the token stream, so it must be buffered and stripped before any text reaches the page.
- The frontend deploys separately: every new field is additive, old fields keep their meaning.
- JSON `contains` lookups differ on SQLite: use a `ChunkArticle` table with plain indexed columns.
- The article regex must not fire on "33.4 seconds", lap times or car numbers: plain numbers count only after the
  word "Article"; letter-prefixed numbers (B1.9.5) need at least one dot.
- Quote extracts must be verbatim substrings of the stored text, checked in code.
- Only two worker slots: a "busy, try again" reply beats a silent 300 s wait.
- Show the retrieved passages while the answer is written (retrieval takes under a second).
- Re-ingestion on the VM needs a backup, a rollback and an eval gate, and should run off-hours because it shares the
  two worker slots.
- Measure status accuracy, cited-article match and year chosen, not only recall@8 (recall@8 0.87 passed every failure).

### The recommendation
Rebuild the request path as **gate, route, fetch evidence, one answer call, verify**, on an article-level index, with
structured status and a quota that cannot be drained. Keep the hybrid retrieval and the "citations can't be invented"
guarantee exactly as they are.

### The one thing to do first
Swap the two failing example buttons on the page for questions that pass today (frontend PR), then build the router.

## 2. The new architecture

```
browser -> Next.js route (/api/assistant/*) --signed visitor id--> nginx -> web (Django)
                                                                         |
                       web: gates (off-topic, visitor limit, busy, budget) -> answer cache hit? replay events
                                                                         | miss
                                                       Celery `rag` queue v (2 slots)
                       worker: route (regex, no model) -> fixed tool calls -> `sources` event -> ONE claude -p answer
                               -> parse STATUS line -> verify cited ids -> per-claim article + verbatim extract -> done
```

### Components

| Component | File | What it does |
|---|---|---|
| Router | `assistant/router.py` | Pure Python. Reads article numbers, year, round, intent (article, race, precedent, rules, off_topic). Default regulation year 2026 (`STEWARDS_CURRENT_YEAR`). No model call. |
| Article index | `models.ChunkArticle`, `assistant/articles.py` | Every article number a chunk contains, with start/end offsets, year and doc type. Built at ingest; backfilled from stored chunk text without re-embedding. `DocChunk.is_changelog` flags summary-of-changes pages. |
| Article lookup tool | `tools.get_article` | Exact lookup by number: requested year first, else the latest year that has it. The evidence says which year it came from. |
| Pipeline | `agent.run_agent` (router mode) | Route, then the fixed calls for the intent, a fallback search without the default year if nothing came back, then one streamed answer. 1 CLI call per question instead of up to 5. |
| Structured status | `agent.parse_status` | The answer starts with `STATUS: answered|partial|false_premise|not_found`. It is buffered, stripped and sent in `done.status`. Citations are kept for every status. `done.not_found` is true only for `not_found` with no citations. |
| Citations | `agent.build_citations` | The chip's article is the article the citing sentence names (if the chunk contains it), else the chunk's first article. The extract is the 300-character window of the chunk that best matches the citing sentence, verified to be a substring. |
| Gates | `assistant/gates.py`, `views.py` | Off-topic answer without a model call; per-visitor limit from a signed visitor header; busy reply when too many questions are in flight; global daily question budget that switches to degraded mode. |
| Degraded mode | `agent.run_agent(runner=None)` | Route and retrieve, send the passages as citations with a short fixed text, no model call. Used when the budget is spent or the health probe says the Claude login is broken. |
| Answer cache | `assistant/cache.py` | Event list stored per (corpus version, normalised question, year, round), 24 h; 7 days for warmed examples. Re-ingestion changes the corpus version, so stale answers are never served. |
| Health | `tasks.probe_claude`, `GET /api/assistant/health` | Celery beat probe every 30 min (one tiny Haiku call), cached; the endpoint reads the cache and never starts the CLI. |
| Stream | `sse.py` | One Redis connection per open stream instead of one per 200 ms poll. New `sources` event (ignored by older frontends). |
| Regression set | `evals/regression.jsonl`, `tests/test_regression.py`, `manage.py assistant_regression` | The page examples and the 13 live questions with expected intent, status, article and year. Offline test for routing; live run on the VM scores status, article, year and latency. |

### What stays
Chunking, embeddings, hybrid retrieval (FTS + pgvector + RRF, reranker off), the evidence-id citation scheme, the
Redis event list and resumable SSE, the CLI runner and its flags (`--tools ""`, `--safe-mode`, empty temp cwd), the
MCP server.

### What goes (from the public path)
The planner rounds, `is_not_found()` string sniffing, chunk-first article labels, first-300-characters extracts, the
2024 precedent example button.

### Deferred (parked, not dropped)
Fetching 2022-2025 decisions (optional runbook phase 6), a decision table and precedent statistics, an article
concordance between 2025 and 2026 numbering, a public `/quality` page, per-claim entailment checks.
