# Implementation prompt: rebuild Ask the Stewards on a router and an article index

You are a coding agent working in this repository (`backend/` is Django 6 + DRF + Celery; the stewards assistant is
`backend/api/assistant/`). The frontend is a separate repository (`iyin141/F1-PROJECT-FRONTEND`, page in
`features/stewards/`). Read `docs/stewards/ARCHITECTURE.md` first: it has the council verdict and the target design.
Do the steps below in order. Each step ends with acceptance checks; do not start the next step until they pass.

## Ground rules

- You cannot reach the VM or production. Anything that must run there goes into `docs/stewards/VM_RUNBOOK.md`
  (exact command, what "pass" looks like, how to roll back). Never call the real `claude` CLI, the network or Postgres
  from tests.
- Tests run on SQLite (`f1_project.settings_test`, `pytest -q api/assistant` from `backend/`). Keep Postgres-only SQL
  in `retrieval.py` and the migrations' `RunSQL`, nowhere else. New models use plain columns (no JSON `contains`).
- Keep the guarantee that citations can't be invented: the answer may only cite evidence ids Python gave it, and
  Python builds every citation.
- API changes are additive. Old fields (`not_found`, `grounded`, `rounds`, `tools_used`, `citations`) keep their meaning
  for the deployed frontend; new fields (`status`, `year_used`, `intent`, `degraded`, `cached`) are extra. A new event
  type (`sources`) must be safe for clients that ignore unknown types.
- The existing planner loop stays available behind `STEWARDS_AGENT_MODE=planner` and its tests keep passing.
- Commit after each step with a message that says what changed.

## Step 1. Article index (data model, no re-embedding)

1. `assistant/articles.py` (pure, no Django imports at module level):
   - `normalise_article(s) -> str`: strip "Article"/"Art."/"Appendix", spaces, trailing dots; upper-case the letter
     prefix. `"article 33.4"` -> `"33.4"`, `"b1.9.5"` -> `"B1.9.5"`.
   - `articles_in_text(text) -> list[ArticleSpan]` with `number`, `start`, `end`: every line of a stored chunk (units
     are joined by `\n`) that starts with an article number (same patterns as `chunking.py`: `B5.10.1 ...`, `33.4 ...`,
     `ARTICLE B9: ...`, `52) ROLLING START`). `end` is the start of the next span or the end of the text.
   - `is_changelog_text(text) -> bool`: summary-of-changes / list-of-amendments pages ("summary of changes",
     "list of changes", "changes since issue", or three or more "amended/added/deleted" lines).
   - `segment(text, span) -> str`.
2. `models.py`: `DocChunk.is_changelog = BooleanField(default=False, db_index=True)`; new `ChunkArticle(chunk FK
   CASCADE related_name="article_spans", number CharField(40, db_index), year SmallInt db_index, doc_type CharField(24),
   start, end PositiveInteger)` with an index on `(number, year)`. Migration `0002_article_index.py` (plain Django ops).
3. `ingest.py`: after the chunks are created, in the same transaction, write `ChunkArticle` rows and `is_changelog`.
   Put the row-building in `index_chunk_articles(source)` so the backfill reuses it.
4. Management command `backfill_chunk_articles [--source ID] [--dry-run]`: rebuild spans and changelog flags from
   stored chunk text for every source (idempotent: delete and recreate a source's spans in one transaction). Prints
   counts per document.

**Accept:** unit tests for `normalise_article`, `articles_in_text` (both numbering schemes, "33.4 seconds" inside a
sentence is not a span, offsets cut the right text), `is_changelog_text`, and an ingest test that a fixture PDF
produces spans; `python manage.py makemigrations --check` shows no missing migration.

## Step 2. Router (no model call)

`assistant/router.py` with `route(question, year=None, round=None) -> Route`:
- `articles`: letter-prefixed numbers with at least one dot (`B1.9.5`, `C4.1`), any number after the word
  Article/Art./Appendix (`Article 33.4`, `article 54`). Never a bare number (lap times, "33.4 seconds", car numbers).
- `year`: the request year, else the one year the question names (`infer_year`), else `None`; `year_source` is
  `request|question|default`. `rules_year` is that year or `STEWARDS_CURRENT_YEAR` (default 2026).
- `intent`: `off_topic` (creative/coding asks: poem, song, story, joke, recipe, essay, haiku, translate, "write code",
  or no F1/rules vocabulary at all and no article/year/round), `article`, `precedent` ("consistent", "precedent",
  "past/previous/similar decisions"), `race` (round given, or "this race"/"this grand prix"), else `rules`.
- `plan(route) -> list[tool call]` of the fixed calls per intent:
  - article: `get_article(number, year?)` for up to 3 numbers, plus one `search_documents` with the rules year;
  - race: `get_incidents(y, r)` and `search_documents(question, year=y)`; precedent adds `similar_past_decisions`;
  - precedent without a race: `similar_past_decisions` + `search_documents`;
  - rules: `search_documents(question, year=rules_year)`.

**Accept:** table-driven tests over `evals/regression.jsonl` (step 7) for intent, articles and year; the poem
question is `off_topic`; "What does Article 33.4 say?" gives articles `["33.4"]`; "a 33.4 second gap" gives none.

## Step 3. Article lookup tool

In `tools.py` add `get_article` (schema: `number` string, optional `year`):
- Query `ChunkArticle` (ORM only) for `number` exact or prefix `number + "."`, excluding changelog chunks.
- Year choice: the requested year if it has the article, else the latest year that has it. Record `fallback_from`
  when the requested/default year did not have it.
- One Evidence per chunk (at most 4), text = the article's segments, label = "<source title>, Article <number>",
  `article=number`, `year=year`, `meta={"year_used", "fallback_from"}`.
- `validate_call` and `SPECS` accept it; the planner may also use it.

**Accept:** SQLite tests with two sources (2025 has 33.4, 2026 does not): the default year falls back to 2025 and
says so; an explicit 2026 request falls back too; a missing number returns `[]`.

## Step 4. One-call pipeline with structured status

In `agent.py`:
1. `run_agent(question, year, rnd, *, runner, emit, retrieve=None, mode=None)`: `mode` defaults to
   `STEWARDS_AGENT_MODE` (`router`). `planner` keeps the old graph. `runner=None` means degraded mode.
2. Router mode: emit `status/solving "Reading the question"`, route, emit `status/searching` with a message that
   names what is looked up ("Looking up Article 33.4", "Searching the 2026 regulations"), run the planned calls through
   the existing validation/execution code, and if nothing came back and the year was the default, search once without a
   year. Emit `{"type": "sources", "items": [{id,label,article,year,doc_type}]}` before the answer.
3. Answer prompt: the request context (year, round, intent, rules year, any article fallback) and the rule that the
   current regulations are the rules year unless the question names another; evidence from another year must be
   named as such. The answer starts with exactly one line `STATUS: answered|partial|false_premise|not_found`.
   Explain each: false_premise corrects the user with citations; "the rules contain no such exception" is an answer,
   not not_found.
4. Streaming: buffer deltas until the first line is complete (or 60 characters without a `STATUS:` prefix), parse it,
   then stream the rest. `parse_status(text) -> (status, body)` also handles a missing line (legacy: body starting
   "Evidence not found" means not_found, otherwise answered).
5. `done`: add `status`, `intent`, `year_used`, `degraded`; build citations for every status from the ids the body
   cites; `not_found = status == "not_found" and not citations`; `grounded` as before.
6. Degraded mode: no model call; text "The written answer is paused right now. These are the passages that match
   your question." and citations for the top 5 evidence items; `status = "degraded"`.
7. Off-topic in the worker (defence in depth): fixed text, `status = "off_topic"`, no model call.

**Accept:** with `FakeRunner`: router mode makes exactly one runner call; the status line never appears in a token
event; a false-premise answer keeps its text and citations and `not_found` is false; a `not_found` answer has no
citations; degraded mode makes zero runner calls; planner-mode tests still pass.

## Step 5. Citations that match the claim

In `agent.build_citations`:
- Each Evidence carries `articles` (from `articles_in_text(e.text)`).
- For each cited id, take the sentences of the body that cite it. If they name an article the chunk contains (exact,
  or a sub-article prefix), label the chip with it; else the chunk's first article.
- `extract`: the window (at most 300 characters, cut at word boundaries) of the chunk with the highest word overlap
  with those sentences; it must be a substring of the stored text (assert in code; fall back to the first 300 chars).

**Accept:** the min-mass fixture (chunk starting at C4 that also contains C4.1) labels the chip C4.1; a decision
fixture whose first 300 characters are a letterhead quotes the reasons; the extract is always a substring.

## Step 6. Gates, cache, health and stream (web side)

1. `assistant/gates.py`:
   - `visitor_id(request)`: if `STEWARDS_VISITOR_SECRET` is set and headers `X-Visitor-Ip` + `X-Visitor-Sig`
     (hex HMAC-SHA256 of the IP) verify, use that IP; else `X-Real-IP`, else `REMOTE_ADDR`. Return a sha256 hash, never
     the raw IP. Log which source was used (debug level) so the VM can verify forwarding.
   - `visitor_allowed(vid)`: fixed-window counters in the default cache, `STEWARDS_VISITOR_PER_MINUTE` (3) and
     `STEWARDS_VISITOR_PER_DAY` (30).
   - `budget_take()`: daily counter, `STEWARDS_DAILY_QUESTIONS` (300); over the limit means degraded mode.
   - `inflight_enter()/inflight_exit()`: counter with a TTL; over `STEWARDS_MAX_INFLIGHT` (6) means busy.
2. `assistant/cache.py`: `corpus_version()` (count and latest `ingested_at` of sources, cached 10 min),
   `answer_key(question, year, round)`, `get_cached(key)`, `store(key, events, ttl)`. Store only finished answers
   with status answered/partial/false_premise/not_found.
3. `views.AskAPIView.post`: validate, then in order: off-topic (stream a fixed answer, no Celery), visitor limit
   (stream `error/visitor_limit`), cache hit (publish the stored events under the new task key with `cached: true`),
   busy (stream `error/busy`), budget/health (enqueue with `degraded=True`). The response is always an SSE stream so
   the page shows a message, never a bare 429.
4. `tasks.ask_question(task_key, question, year, round, degraded=False)`: collect events, store the answer in the cache
   when done, release the in-flight slot in `finally`.
5. `tasks.probe_claude`: one tiny Haiku call with a 60 s timeout; writes `{ok, code, at}` to the cache for 2 h. Beat
   entry every 30 min in `f1_project/celery.py`. `GET /api/assistant/health` returns the probe, budget used, in-flight
   count and corpus version; never starts the CLI. `views` treat a probe with `code == auth_expired` as degraded.
6. `sse.py`: one Redis client per stream, closed when the stream ends.
7. Management command `warm_examples`: runs each example question through the real pipeline (costs money; VM only)
   and stores it with a 7-day TTL.

**Accept:** endpoint tests with the in-memory bus: the poem streams an off-topic answer and never calls the runner;
the fourth question in a minute from one visitor streams `visitor_limit`; a second identical question is replayed from
the cache with zero runner calls; a forged signature falls back to `X-Real-IP`; the budget at its limit produces a
degraded answer with zero runner calls; `GET /api/assistant/health` answers 200 without starting a process.

## Step 7. Regression set and live scoring

1. `evals/regression.jsonl`: the 13 questions of the Dec 22 live test (minus the two UI-only layout checks) plus the
   page's new example buttons, each with `expect`: `intent`, `status` (allowed set), `article` (expected prefix of a
   cited article, optional), `year` (expected year used, optional), `max_first_token_s` (25 for now).
2. `tests/test_regression.py`: routing expectations for every case (offline), and a FakeRunner pass that checks the
   pipeline's structural rules (one call, no STATUS in tokens).
3. Management command `assistant_regression [--limit N] [--out path]` (VM only, costs money): runs every case
   through the real pipeline, records status, cited articles, year used, time to first token, total time and cost,
   prints a table and writes JSON to `evals/results/`. Exit code 1 if any case misses its expected status set.

**Accept:** offline tests pass; the command's scoring function is unit-tested on a recorded result.

## Step 8. Frontend (separate repository, separate PR)

1. Example buttons: replace "What does Article 33.4 say?" and the 2024 precedent button with questions that passed
   live: "What penalties can the stewards impose under the 2026 rules?", "What is the penalty for causing a
   collision?", "Why was car 6 penalised at the 2026 Las Vegas Grand Prix?". Remove `raceStarter`.
2. Coverage line under the heading: "Covers the FIA Formula 1 Sporting and Technical Regulations 2022 to 2026 and the
   2026 stewards' decisions. Unofficial; not legal advice."
3. Status: render `done.status` (false premise: "Correction" heading above the text; partial: "Partly answered";
   degraded: a notice that only passages are shown; off_topic: plain text). Keep the not-found card for
   `done.not_found` only.
4. Progress: show the status message and the elapsed seconds while running; handle the `sources` event by listing the
   passages being read.
5. Error help for `visitor_limit`, `busy`, `off_topic`; fix `TOOL_LABEL` (`get_article`, `get_incidents`,
   `similar_past_decisions`; remove `search_race_data`).
6. Proxy route: when `STEWARDS_VISITOR_SECRET` is set, send `X-Visitor-Ip` (the client IP from `x-real-ip` /
   first `x-forwarded-for` hop as seen by the Next server) and `X-Visitor-Sig` (HMAC-SHA256 hex) to the backend.
7. Types in `Lib/api/v2/payloads.ts` for the new fields and event.

**Accept:** `npm run lint` and `npx tsc --noEmit` pass; the page renders the three examples; no change to other pages.

## Step 9. Docs

Write `docs/stewards/VM_RUNBOOK.md` (migrate, backfill, changelog check, re-ingest decisions, warm the cache, env and
rate-limit settings, nginx/proxy secret, restarts, regression run, rollback) and update
`backend/api/assistant/README.md` with the new request path. Run the full assistant test suite and `ruff check`.
