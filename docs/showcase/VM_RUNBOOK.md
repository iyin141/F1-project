# VM runbook: get the project ready to share as an open-source showcase

For the agent that runs the Oracle VM. The user wants to publish F1 Control Room as an open-source showcase project,
not launch it as a product. Four jobs come before anything is shared: a license, a real frontend README, a clean-up of
both repos, and taking Ask the Stewards off the user's personal Claude login. Do them in this order. Stop at the first
step whose **Pass** is not met and report the output.

Background: the Dec 27 review ("F1 project review and launch plan" in the user's Claude Docs) found no license in
either repo, the create-next-app README on the frontend, AI working notes and test dumps in the repo roots, the VM's
address in a public doc, and the stewards assistant answering every visitor through the `claude` CLI logged in to the
user's subscription. Anthropic's terms say a product that serves other people must use an API key and may not route
requests through Pro or Max credentials on their behalf
(<https://code.claude.com/docs/en/legal-and-compliance>, "Authentication and credential use").

## 0. Rules

- Everything in section 0 of `docs/VM_TAKEOVER.md` still holds: the VM is shared, never print `.env` values or
  tokens, ask the user for a fresh GitHub token before any `git pull` or `git push`, and commit messages carry no
  Claude co-author or attribution lines.
- **Every repo change goes on a new branch and a pull request. Never merge, force-push, or push to
  `All_Endpoints_integrated` or `main` yourself.** The user merges.
- **Decisions that belong to the user, asked before you start the step:** which license (job 1), whether to delete or
  keep each file listed in job 3, and which demo option to use (job 4). Don't default.
- Report after each job: what changed, the PR link, and the decision you need.

Conventions as in `docs/v2/VM_RUNBOOK.md`: run from the repository root, `dc` = `docker compose`.

## 1. Add a license to both repos

Without a license the code is "all rights reserved", so it isn't open source yet.

1.1 Ask the user which license and the name to put on it. MIT is the usual choice for a portfolio project; Apache-2.0
also covers patents. The year is 2026 (or "2025-2026" if the user wants the project's start year too).

1.2 Backend (`~/F1-project`) and frontend (the frontend clone), each:

```bash
git fetch origin && git checkout -b showcase/license origin/<default branch>   # backend: All_Endpoints_integrated, frontend: main
# write LICENSE with the exact text from https://choosealicense.com/licenses/<mit|apache-2.0>/ and the user's name
git add LICENSE && git commit -m "Add LICENSE"
git push -u origin showcase/license
```

Open a PR for each. Add a "License" line at the end of each README in the same PR ("MIT, see LICENSE").

Pass: two open PRs, each adding only `LICENSE` and the README line. After the user merges, GitHub's repo page shows the
license in the About box.

## 2. Write a real frontend README

The frontend `README.md` is still the create-next-app template. Replace it on a branch `showcase/readme` in the
frontend repo. Keep it short; the backend `README.md` already holds the architecture, numbers and model card, so link
to it instead of copying.

Sections, in this order:

1. **Title and one line**: "F1 Control Room: Formula 1 race hub, telemetry lab, Chaos Point race forecasts and a cited
   stewards assistant." Then "Unofficial, not affiliated with Formula 1 or the FIA."
2. **Live demo** link and **backend repo** link (`https://github.com/iyin141/F1-project`).
3. **Screenshots**: 3 or 4 from `docs/v2-ui/screens/` (already in the repo): `race-hub-desktop.png`,
   `stewards-desktop.png`, `chaos-desktop.png`, `telemetry-lab-desktop.png`. Check each still matches the live site;
   retake any that don't with Playwright (`npm run build && npx playwright test` setup in `playwright.config.ts`) and
   keep the same file names.
4. **What's inside**: one line each for the race hub, telemetry lab, Chaos Point, Ask the Stewards and 3D replay.
5. **Run it locally without the backend**:
   ```bash
   npm ci
   NEXT_PUBLIC_API_MODE=mock npm run build && npm start   # every page works from the fixtures in Lib/mock
   ```
   Then **run it against a backend**: the server-side settings `BACKEND_URL` and `BACKEND_INTERNAL_API_KEY`, and
   `STEWARDS_VISITOR_SECRET` (same value as the backend's). Name the settings; never put a value in the README.
6. **Stack**: Next.js, React, uPlot, ECharts, react-three-fiber, deployed on Vercel.
7. **Tests**: `npm run lint`, `npm run test:unit`, Playwright e2e.
8. **License** (from job 1).

A 60-second screen recording of the stewards page and a race page helps more than any paragraph. The user records it
on their own computer; leave a placeholder line "Demo video: (link)" for them.

Pass: PR open; `npm run lint` and `npm run test:unit` pass on the branch; every command in the README was run once on
the VM and worked.

## 3. Clean up both repos

Ask the user about each file before deleting it. Proposed actions:

| Repo | File or folder | Proposed action | Why |
| --- | --- | --- | --- |
| backend | `docs/VM_TAKEOVER.md` line 10 | Replace the SSH line with "SSH details: ask the user" | It gives the VM's public IP address, user name and key path in a public repo |
| backend | `docs/v2/0001-docker-port.patch` (10 MB) | Delete | A 27,000-line patch nobody needs to read; it holds the user's personal email |
| backend | `docs/GO` | Delete | A one-off start signal for the takeover |
| frontend | `f1-build-log-v2 (1).html`, `f1-frontend-work-log.txt`, `CODEBASE_JOURNAL.md`, `FOLDER_STRUCTURE_JOURNAL.md`, `PHASE_3_GUIDE.html`, `UI_MIGRATION_CHECKLIST.md`, `f1_analysis_master_prompt.md` | Move to `docs/dev-notes/`, or delete | Working notes in the repo root |
| frontend | `yh.json`, `practice_test.json`, `quali_test.json`, `sprint_test.json`, `test_out.json` | Delete, or move to `e2e/fixtures/` if a test reads them (`git grep` first) | Test dumps in the repo root |
| frontend | `CLAUDE.md`, `AGENTS.md` | User's call: keep (they show the AI workflow) or move to `docs/dev-notes/` | |

Steps:

```bash
git checkout -b showcase/cleanup origin/<default branch>
git grep -n "<file name>"        # before moving or deleting each file: fix any link or import that points at it
git rm <file>   or   git mv <file> docs/dev-notes/
git commit -m "Tidy the repo root for publishing"
git push -u origin showcase/cleanup
```

Then two checks that change nothing in git:

3.1 The production `SECRET_KEY` must not be Django's default development key, which is in the backend's first commits.
Compare without printing either value:

```bash
python3 - <<'PY'
import re, subprocess
first = subprocess.run(["git", "log", "--all", "-p", "-S", "django-insecure-", "--", "backend/f1_project/settings.py"],
                       capture_output=True, text=True).stdout
old = set(re.findall(r"SECRET_KEY = '(django-insecure-[^']+)'", first))
env = dict(l.split("=", 1) for l in open(".env") if "=" in l and not l.startswith("#"))
print("SAME as the old default: rotate it" if env.get("SECRET_KEY", "").strip() in old else "different: fine")
PY
```

If it prints SAME, tell the user; rotating it signs everyone out of the Django admin and changes nothing else.

3.2 Future commits: ask the user to set GitHub's noreply address as their commit email
(GitHub Settings > Emails > "Keep my email addresses private"). Don't rewrite history: past commit emails are already
public and a rewrite breaks every clone and PR link.

Pass: PR open on each repo; backend tests (`make test`) and frontend `npm run lint` and `npm run test:unit` pass on the
branch; 3.1 printed "different: fine" or the user knows it didn't.

## 4. Take Ask the Stewards off the personal Claude login

**The user chooses option A, option C, or both. Ask which before you change anything.** Today every question that isn't
a saved answer runs the `claude` CLI on the user's subscription. Both options stop that.

### Option A: saved answers only (no model calls for visitors, $0 a month)

Visitors get the saved example answers instantly with citations. Any other question gets the matching regulation and
decision passages with no written answer: the existing passages-only ("degraded") mode, which runs no model call
(`api/assistant/tasks.py` passes `runner=None` when degraded).

A1. Refresh the saved answers first, while the model is still on. This is the user running the examples once
themselves; it costs about 12 cents of usage:

```bash
dc exec worker-rag python manage.py warm_examples --force
```

Pass: one `stored R..` line per example.

A2. Switch new questions to passages only. In `.env`:

```
STEWARDS_DAILY_QUESTIONS=0
```

then `dc up -d --no-deps web worker-rag`.

A3. Check:

```bash
curl -sS http://localhost/api/assistant/health -H "X-API-Key: $KEY" | python3 -m json.tool   # $KEY as in docs/stewards/VM_RUNBOOK.md section 9
```

then ask one example and one new question on the live stewards page. Pass: health shows `"degraded": true` and `"daily_limit": 0`; the example says "saved answer"; the new question
ends with status `degraded` and shows passages.

Limits of option A to tell the user:
- Saved answers last 7 days (`EXAMPLE_TTL` in `api/assistant/cache.py`). Until a code change keeps them longer, A1 has
  to be repeated weekly, which uses the subscription again. A small PR could make saved examples last until the corpus
  changes; ask whether they want it.
- More saved answers means marking more cases `"example": true` in `backend/api/assistant/evals/regression.jsonl` and
  matching buttons in the frontend: a code change, so a PR.
- The `probe_claude` beat task still makes about 12 tiny Haiku calls a day to check the login. It serves no visitor.

### Option C: a separate Claude API key with a hard cap

Visitors can ask their own questions until a daily cap; past it they get passages, as in option A.

**This needs a code change first.** The `claude` CLI is the wrong tool even with an API key: Anthropic's terms for
running Claude Code inside a product require each end user to sign in with their own credentials. The answer and
planner calls in `api/assistant/llm.py` (`ClaudeRunner`) have to move to the Claude API through the official
`anthropic` Python SDK. That is a backend PR, not VM work; don't start it unless the user asks. The setting names
below are proposals for that PR.

C1. The user creates a key in Claude Console (platform.claude.com) for a workspace used only by this demo, and sets a
monthly spend limit there. At about $0.04 a fresh answer (the app's own cost readout in December), 50 questions a day
is about $60 a month; a $20 limit is a reasonable start. The user checks current API prices before choosing.

C2. After the API-runner PR is merged and deployed (its release notes name the final settings), in `.env`:

```
ANTHROPIC_API_KEY=<from the user; never print it>
STEWARDS_LLM_BACKEND=api            # proposed name
STEWARDS_DAILY_QUESTIONS=50
STEWARDS_VISITOR_PER_DAY=5
```

C3. Turn on per-visitor limits, which are off today because the shared secret is missing (the health endpoint shows
`"signed": 0`). Generate one value (`openssl rand -hex 32`), put it in `.env` as `STEWARDS_VISITOR_SECRET`, and ask the
user to set the same value in the frontend's Vercel project settings and redeploy. Never write the value in a chat or
log.

C4. Make sure nothing can fall back to the subscription: point `CLAUDE_CONFIG_DIR` in `.env` at a new, empty folder
owned by uid 1000 (`mkdir -p ~/.claude-empty && sudo chown 1000:1000 ~/.claude-empty`). The compose file requires the
setting, so don't delete it. Leave the user's real `~/.claude` folder untouched. Then
`dc up -d --no-deps web worker-rag beat`.

C5. Run the regression set once on the new runner (`make stewards-check`, about 50 cents on the API key).

Pass: every regression line `PASS`; after a few questions on the live page, the health endpoint shows `signed` as the
only growing identity count; the Console usage page shows the spend; the subscription shows no new usage from the VM.

### Both

A then C: saved answers stay instant and free, and the API key only pays for questions nobody has asked before.

## 5. Report to the user

One message: each job's PR link, the license chosen, which files were deleted or moved, the 3.1 result, the demo
option in place with its health output, and anything that failed with the exact error.
