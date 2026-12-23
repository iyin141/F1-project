# VM runbook: deploy the rebuilt Ask the Stewards (router, article index, gates)

For the agent that runs the Oracle VM. The code is on branch `stewards/router-rebuild` (draft PR). **Deploy only after
the user has merged that PR or told you to test the branch.** Everything here runs from the F1 repository root on the
VM with the F1 compose project. The frontend half (new example buttons and the signed visitor header) is a separate
PR in `iyin141/F1-PROJECT-FRONTEND`; steps 7 and 12 need it.

Background: `docs/stewards/ARCHITECTURE.md`. What changed for the VM, in short:

| Change | VM work | Costs Claude usage |
|---|---|---|
| Migration `assistant.0002_article_index` (new `ChunkArticle` table, `DocChunk.is_changelog`) | migrate | no |
| Article index for chunks already in the database | `backfill_chunk_articles` (re-reads stored text; **no re-embedding, no PDF parsing**) | no |
| Gates, budget, cache, health | new `.env` settings, restart web, worker-rag, beat | no |
| Beat task `probe_claude` every 2 h | restart beat | about 12 tiny Haiku calls a day |
| Regression set and warm examples | `assistant_regression`, `warm_examples` | about $0.40 and $0.12 per run |
| Optional: 2022-2025 stewards' decisions | `fetch_corpus --seasons ... --ingest` off-hours | no (embedding is local) |

## Updates after the first deploy

The first deploy is sections 0 to 16 below. For a later stewards update, run only this, then the release's own notes.

1. Section 0's rules still hold. Pull the merged code (section 1) and back up (section 2) if the release has a migration.
2. Rebuild and restart the stewards services:
   ```bash
   dc build web && dc build worker-rag
   dc run --rm web python manage.py migrate assistant          # prints "No migrations to apply" when there are none
   dc up -d --no-deps web worker-rag beat
   ```
3. Run the live regression set; it re-saves the example answers only if every case passes (costs about 50 cents):
   ```bash
   make stewards-check          # = dc exec worker-rag python manage.py assistant_regression --warm-on-pass
   ```
   Pass: every line `PASS`, then three `stored R01/R05/R12` lines. If any case fails, the old saved example answers
   stay as they are; report the failing lines as printed and stop.

### Release notes

**Dec 23, 2026 (fixes from the Dec 23 re-test):** no migration, no re-indexing, no new settings.
- Broad questions now search the regulations and the stewards' decisions separately, plus earlier years' regulations
  when the question names no year. The answer says which year it quotes.
- "story" no longer makes a real question off-topic; the page no longer labels the off-topic reply "Grounded in the
  sources". The frontend part deploys by itself on Vercel when its PR is merged.
- Saved answers from the old code are no longer used: the cache key now includes a pipeline version, so nothing needs
  clearing. (Optional tidy-up: section 8 removes the old keys; they expire within 7 days anyway.)
- Visitor limits: per-visitor limits now apply only to a signed visitor identity (the frontend's `X-Visitor-Sig`).
  Unsigned requests all come from the Next.js server's address, and on Dec 23 the shared 30-a-day bucket locked the
  page with "wait a minute" for everyone. The daily cap is now its own error (`visitor_daily_limit`), and saved answers
  (the example buttons) are served before any limit is checked. `STEWARDS_LIMIT_UNSIGNED=1` restores the old behaviour;
  leave it unset.
- New in `GET /api/assistant/health`: `visitor_identity_today` (`signed` / `x-real-ip` / `remote_addr` counts) and
  `visitor_limits`. After a few questions on the public page, `signed` should be the only non-zero count. If only
  `x-real-ip` grows, `STEWARDS_VISITOR_SECRET` is missing or different in the frontend's server environment
  (Vercel project settings) or in `.env`: report which, and don't print either value.
- If someone is locked out today by the old code, clear today's per-visitor counters (keeps everything else):
  ```bash
  dc exec -T redis-cache redis-cli -n 1 --scan --pattern "cache:1:assistant:v:*:d:$(date -u +%F)" | xargs -r -n 100 docker compose exec -T redis-cache redis-cli -n 1 DEL
  ```
- Steps: "Updates after the first deploy" 1 to 3 above. Then one spot check (about 3 cents):
  ```bash
  curl -N -sS -X POST http://localhost/api/assistant/ask -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
    -d '{"question":"What'"'"'s the story behind car 44'"'"'s penalty at the 2026 Belgian GP?"}' | grep '^data' | tail -1 | head -c 300
  ```
  Pass: the last event's `status` is not `off_topic` (answered, partial or not_found are all fine).
  And the identity check: `curl -sS http://localhost/api/assistant/health -H "X-API-Key: $KEY" | python3 -m json.tool | grep -A4 visitor_identity`.

## 0. Rules (unchanged from docs/VM_TAKEOVER.md)

- The VM is shared. Never stop, restart, prune or reconfigure anything that isn't F1. No `docker system prune`, no global
  `docker compose down`. Restart only the services named here.
- Never print `.env` values, tokens or connection strings, and never `source` the `.env`.
- Ask the user for a fresh GitHub token before any `git pull`.
- Usage caps: stop at 98% of the 5-hour window and 85% of the weekly window. Check before steps 10, 11 and 13:
  ```bash
  echo ok | claude -p --output-format stream-json --verbose --model claude-haiku-5-5 --tools "" --no-session-persistence | grep rate_limit_event
  ```
- Run steps 2 to 6 off-hours if you can: they share the two `worker-rag` slots with live questions.

Conventions:
```bash
alias dc='docker compose'
export KEY=$(grep '^INTERNAL_API_KEY=' .env | cut -d= -f2)   # for curl only; never echo it or paste it anywhere
```

## 1. Get the code

```bash
git fetch origin
git log --oneline -1 origin/All_Endpoints_integrated      # after the merge, the PR's merge commit is here
git checkout All_Endpoints_integrated && git pull --ff-only   # or: git checkout stewards/router-rebuild (testing before merge, only if the user said so)
git log --oneline -6 | grep -i stewards                    # the three stewards commits are present
```
Pass: `backend/api/assistant/router.py` and `backend/api/assistant/migrations/0002_article_index.py` exist.

## 2. Back up the database

```bash
make backup && make backups | tail -3
```
Pass: a new `f1-YYYYmmdd-HHMMSS.dump` with a size similar to the previous one. Write its name down for rollback.

Also record the current counts (compare after step 4):
```bash
dc exec -T postgres psql -U f1 -d f1 -c "SELECT doc_type, year, count(*) FROM assistant_documentsource GROUP BY 1,2 ORDER BY 2,1;"
dc exec -T postgres psql -U f1 -d f1 -c "SELECT count(*) AS chunks, count(embedding) AS embedded FROM assistant_docchunk;"
```

## 3. Build the images

```bash
dc build web          # API image (web, beat, workers)
dc build worker-rag   # rag image (claude CLI, fastembed)
```
Pass: both builds finish. `dc run --rm --no-deps web python -c "import api.assistant.router, api.assistant.gates"` exits 0,
and `dc run --rm --no-deps web python -c "import onnxruntime"` still FAILS (the web image stays light).

## 4. Migrate

```bash
dc run --rm web python manage.py migrate assistant
dc run --rm web python manage.py showmigrations assistant
```
Pass: `[X] 0002_article_index`. The chunk count and embedded count from step 2 are unchanged (the migration only adds a
column with a default and a new table).

## 5. Build the article index (no re-embedding)

```bash
dc run --rm worker-rag python manage.py backfill_chunk_articles --dry-run | tail -15
dc run --rm worker-rag python manage.py backfill_chunk_articles | tee /tmp/backfill.log | tail -5
```
Pass:
- every regulation source shows `spans` in the hundreds (a 100-page Sporting Regulations has several hundred numbered
  paragraphs); stewards' decisions may show 0 (they are not numbered) and that is fine;
- `TOTAL ... spans=` is non-zero and `changelog_chunks` is small (a handful per regulation issue at most);
- running it a second time prints the same totals (idempotent).

Check the data:
```bash
dc exec -T postgres psql -U f1 -d f1 <<'SQL'
-- 33.4 must exist in the 2022-2025 Sporting Regulations, not in 2026
SELECT year, doc_type, count(*) FROM assistant_chunkarticle WHERE number = '33.4' GROUP BY 1,2 ORDER BY 1;
-- 2026 numbering present
SELECT number, year, doc_type FROM assistant_chunkarticle WHERE number IN ('B1.9.5', 'B1.9.6', 'C4.1') ORDER BY 1;
-- the Dec 22 suspicion: Article 54.3 at page 3 (summary of changes) vs pages 58-60 (the rule)
SELECT a.year, c.page, c.is_changelog FROM assistant_chunkarticle a JOIN assistant_docchunk c ON c.id = a.chunk_id
 WHERE a.number = '54.3' ORDER BY 1, 2;
-- which chunks were flagged as summary-of-changes pages
SELECT s.year, s.doc_type, c.page, left(c.text, 80) FROM assistant_docchunk c JOIN assistant_documentsource s ON s.id = c.source_id
 WHERE c.is_changelog ORDER BY 1, 2, 3;
SQL
```
Pass: 33.4 rows only for years 2022-2025; the three 2026 numbers each appear; 54.3 at page 3 (if it exists) has
`is_changelog = t`; the flagged chunks' text starts like a changes list, not like rule text. If a real rule page was
flagged, report it with the page and the first 80 characters (the heuristic is `articles.is_changelog_text`); you can
unflag it with `UPDATE assistant_docchunk SET is_changelog = false WHERE id = <id>;` and say so in the report.

Exact-lookup smoke test (this is the Postgres path the SQLite tests can't cover):
```bash
dc run --rm worker-rag python manage.py shell -c "
from api.assistant.tools import lookup_article
for n in ('33.4', 'B1.9.5', 'C4.1', '99.9'):
    f = lookup_article(n)
    print(n, None if not f else (f['year_used'], f['fallback_from'], [ (s['source'].title[:40], s['page'], s['text'][:60]) for s in f['sources'] ]))
"
```
Pass: `33.4` -> year 2025 (or the latest year that has it), fallback_from 2026, text starting `33.4`; `B1.9.5` -> 2026,
fallback None; `C4.1` -> 2026 Technical; `99.9` -> None.

## 6. Settings (.env)

Add these lines to `.env` with an editor (do not print the file). Every backend service reads `.env`
(`env_file: .env`), so web (the gates) and worker-rag (the pipeline) both see them.

```dotenv
STEWARDS_AGENT_MODE=router          # router (default, 1 Claude call per question) | planner (the old loop, for rollback)
STEWARDS_CURRENT_YEAR=2026          # "the rules" means this year's regulations unless the question names a year
STEWARDS_DAILY_QUESTIONS=300        # global cap; past it answers show passages only (no Claude call)
STEWARDS_VISITOR_PER_MINUTE=3       # per visitor
STEWARDS_VISITOR_PER_DAY=30         # per visitor
STEWARDS_MAX_INFLIGHT=6             # questions queued or running at once (2 worker slots); more get "busy"
STEWARDS_VISITOR_SECRET=<64 hex chars from: openssl rand -hex 32>
```
The same `STEWARDS_VISITOR_SECRET` value must be set in the frontend's server environment (Vercel project settings or
the frontend's own `.env`), and nowhere else. Generate it on the VM, put it in both places, and never paste it into a
chat or a log. Until the frontend has it, the backend falls back to `X-Real-IP`, which is the Next.js server's address
(see step 12), so the per-visitor limit acts as one shared bucket: still safe, because the daily cap and the busy reply
don't depend on it.

## 7. Restart the stewards services

```bash
dc up -d --no-deps web worker-rag beat
dc ps web worker-rag beat
dc logs --tail=30 worker-rag | grep -i "ready\|error"
dc logs --tail=30 beat | grep -i "stewards-probe\|error"
```
Pass: the three containers are `running (healthy)` (beat checks its schedule file), worker-rag logs `ready`, and beat
lists `stewards-probe-claude` among its entries (visible at startup or on its first run). No other F1 service was restarted.

## 8. Clear old stewards cache entries

Only the stewards keys, never `FLUSHDB` (the app cache is shared with other features). django-redis keys look like
`cache:1:assistant:...` in Redis DB 1 of `redis-cache`.
```bash
dc exec -T redis-cache redis-cli -n 1 --scan --pattern 'cache:1:assistant:answer:*' | wc -l
dc exec -T redis-cache redis-cli -n 1 --scan --pattern 'cache:1:assistant:answer:*' | xargs -r -n 100 docker compose exec -T redis-cache redis-cli -n 1 DEL
dc exec -T redis-cache redis-cli -n 1 DEL cache:1:assistant:corpus_version
```
Pass: the second scan count is 0. (On a first deploy there are no answer keys yet; that's fine.)

## 9. Health and gate checks (no Claude usage)

```bash
curl -sS http://localhost/api/assistant/health -H "X-API-Key: $KEY" | python3 -m json.tool
```
Pass: HTTP 200 with `claude.code` (`unknown` until the first answer or probe), `budget.daily_limit` = 300, `inflight` 0,
and a `corpus_version` like `NN-1766...`.

Off-topic answered without the worker:
```bash
curl -N -sS -X POST http://localhost/api/assistant/ask -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"question":"Write a poem about Monaco"}' | grep '^event: done' -A1 | tail -1
```
Pass: `"status": "off_topic"` within a second, and `dc logs --since 1m worker-rag` shows no new task.

## 10. One live answer and the probe (costs about 5 cents)

Check the usage caps first (section 0).
```bash
dc exec worker-rag python manage.py shell -c "from api.assistant.tasks import probe_claude; print(probe_claude())"
time curl -N -sS -X POST http://localhost/api/assistant/ask -H "X-API-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"question":"What does Article 33.4 say?"}' | tee /tmp/a334.sse | grep -E '^event: (status|sources|done)'
grep '^data' /tmp/a334.sse | tail -1 | python3 -c "import json,sys; d=json.loads(sys.stdin.read()[5:]); print(d['status'], d['years_cited'], d['intent'], d['cost_usd'])"
```
Pass: the probe prints `{'ok': True, 'code': 'ok', ...}`; the stream shows `status` events "Reading the question",
"Looking up Article 33.4", a `sources` event, then `done` with status `answered` (or `partial`), `years_cited` a
2022-2025 year, intent `article`, and the answer text says which year's rules it used. First token in about 6-12 s
(was 25 s). If the probe says `auth_expired`, the Claude login on the host needs renewing: stop and tell the user.

## 11. Regression set (costs about 40 cents)

```bash
dc exec worker-rag python manage.py assistant_regression | tee /tmp/regression.txt
```
Pass: every line `PASS` and the summary shows `median_first_token_s` under 12. It writes
`backend/api/assistant/evals/results/<timestamp>_regression.json` inside the container; copy it out with
`dc cp worker-rag:/app/api/assistant/evals/results/. ./backend/api/assistant/evals/results/` if you want it in the repo.

If a case fails, report the line as printed. Expected trouble spots and what they mean:
- `R02 failed=['year']`: the lookup took a year outside 2022-2025; check step 5's 33.4 query.
- `R07 status=answered`: the model accepted a false premise; report the answer text.
- `R10 failed=['year']`: a 2026 penalty-points article wasn't found and the fallback search used 2022-2025 rules; check
  `SELECT number FROM assistant_chunkarticle WHERE year=2026 AND number LIKE 'B%' ORDER BY number LIMIT 400;` for the
  super-licence article and report.
- `R11 status=not_found`: allowed (no 2024 decisions in the corpus) unless you ran step 14.

## 12. Visitor identity (after the frontend PR is deployed with the secret)

```bash
dc logs --since 10m web | grep "assistant.visitor source=" | tail -5
```
Ask one question on https://app.f1controlroomdocs.com/stewards first. Pass: `source=signed signed_header=True`. If it
says `source=x-real-ip signed_header=True`, the secret differs between the frontend and `.env`; if
`signed_header=False`, the frontend deploy doesn't have the new proxy code or the secret. Either way the page still
works; report it.

## 13. Warm the example answers (costs about 12 cents)

```bash
dc exec worker-rag python manage.py warm_examples
```
Pass: three lines `stored R01/R05/R12 status=answered`. Then click each example button on the page: the answer should
appear at once with no "Reading the question" wait. Re-run `warm_examples` after any re-ingest (the corpus version is
part of the cache key, so old answers stop being served by themselves).

## 14. Optional, off-hours: 2022-2025 stewards' decisions

The council recommended NOT doing this just for the old precedent example (removed from the page). Do it only if the
user asks. It is slow by design (10 s between requests to fia.com, robots.txt crawl delay): one request per event page
plus one per PDF, so roughly 2-4 hours per season. Embedding is local (no Claude usage).

```bash
dc run --rm worker-rag python manage.py fetch_corpus --seasons 2025 --limit 400 --ingest | tee /tmp/fetch2025.log | tail -20
grep -c '^stored' /tmp/fetch2025.log; grep -c FAILED /tmp/fetch2025.log
```
Repeat per season (2024, 2023, 2022). Pass: `season 2025: N documents listed` with N in the hundreds, most lines
`stored`, few `FAILED` (re-running resumes). New sources get their article index at ingest (no backfill needed).
Then: step 8 (clear answers), `warm_examples --force`, and step 11 again. If a season page is missing
(`no season page for 2022`), the FIA site no longer lists it; report and skip.

A full re-embed is never needed for this change. Only if the user asks for it (for example after changing the chunker):
`dc run --rm worker-rag python manage.py ingest_corpus --force` re-parses and re-embeds every source (about a minute per
100-page regulation PDF, a few seconds per decision), then run step 5 is not needed (ingest writes the index) but steps
8, 11 and 13 are.

## 15. Rollback

Pick the smallest that fixes the problem:
1. **Answers wrong but the rest fine:** set `STEWARDS_AGENT_MODE=planner` in `.env` and `dc up -d --no-deps worker-rag`.
   The old planner loop runs again (slower, more Claude calls); gates and cache stay.
2. **Gates misbehave** (for example everyone gets `visitor_limit`): raise `STEWARDS_VISITOR_PER_MINUTE`/`_PER_DAY` or
   remove `STEWARDS_VISITOR_SECRET` from `.env`, then `dc up -d --no-deps web`.
3. **Code rollback:** `git checkout <previous commit>`, then `dc run --rm web python manage.py migrate assistant 0001`
   (drops `assistant_chunkarticle` and the `is_changelog` column; chunks and embeddings are untouched), then steps 3
   and 7. Remove the beat entry by rebuilding from the old code (step 3).
4. **Database damaged** (unexpected): `make restore f=<dump from step 2>` (destructive, stops the app services while
   restoring; ask the user first).

## 16. Report to the user

One short message: what you ran (steps), pass/fail per step with the exact error for any failure, the regression
summary line (`passed/total`, median first token, cost), the health endpoint's `claude.code`, and whether step 12
showed `source=signed`. Decisions to ask about: running step 14, and the daily cap value if 300 seems wrong.
