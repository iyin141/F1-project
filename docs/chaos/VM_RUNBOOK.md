# VM runbook: Chaos Point v2

Everything in Chaos Point v2 that needs real data runs here, on the Oracle VM, in order. Stop at the first step whose
**Pass** is not met and report the output. Conventions as in `docs/v2/VM_RUNBOOK.md`: run from the repository root,
`dc` = `docker compose` (`alias dc='docker compose'`), never paste `.env` values into chats or logs.

What changed and why: `docs/chaos/ARCHITECTURE.md`. Data commands run in `worker-t3`: it mounts the `ml_features` volume
(`/features`, where feature files and reports must land) and has the chaos settings; `web` has neither. No database migration is needed (new runs reuse `ModelRun`).
Timings below were measured on a dev machine with synthetic data at real size (180 races, 20 drivers); expect the
aarch64 VM to be 2 to 4 times slower. Record your real timings in step 12.

## A. Fixes from the 2026-12-23 live test (run these first on a stack that already ran this runbook)

A live check of 84 races (2023-2026) on the deployed API found: (1) every raw Chaos Point was below zero while the
percentiles ranged 23 to 100, so 2024 R8 read -0.11 yet "more chaotic than 87%"; the score is now centred on the
typical race, so its sign matches the percentile; (2) baseline runs from 2026-12-04 still key some drivers `#<number>`
(2024 R8: #27, #31, #20, #11; 2026 R5: #41), so those drivers have no position block; (3) the stored 2026 schedule
lists round 1 twice (24 entries for 23 rounds) and a baseline run exists for 2026 R24, which does not exist; (4) past
races only have post-race runs, now labelled as hindcasts. The backend PR fixes (1), (3) going forward and the labels;
these steps repair the stored data. Then continue from step 0 only if this stack never ran the runbook.

A1. Deploy the fixes (after the PR "Chaos Point v2.1" is merged, or its branch `chaos/v2-fixes` to test first):

```bash
cd ~/F1-project && git fetch && git checkout All_Endpoints_integrated && git pull   # or: git checkout chaos/v2-fixes
make build && dc up -d --force-recreate web beat worker-t3
dc exec -T web python manage.py migrate --check
```

Pass: services healthy; `migrate --check` exits 0 (no migration in this PR).

A2. Repair the 2026 schedule (stored once per round from now on) and check every season for repeated rounds:

```bash
dc exec -T worker-t3 python manage.py populate_schedule --year 2026 --force
dc exec -T worker-t3 python manage.py shell -c "
from collections import Counter
from api.models import SeasonSchedule
for s in SeasonSchedule.objects.order_by('year'):
    c = Counter(r.get('round') for r in s.payload.get('races', []))
    print(s.year, len(c), 'rounds', 'REPEATED:' if any(v > 1 for v in c.values()) else 'ok', [k for k, v in c.items() if v > 1])"
```

Pass: every line ends `ok`; 2026 shows 23 rounds. For any other year that shows `REPEATED`, run
`populate_schedule --year <year> --force` and check again.

A3. List, then delete, chaos runs for rounds that are not in the schedule (2026 R24 at least):

```bash
dc exec -T worker-t3 python manage.py shell -c "
from api.chaos import service as S
from api.chaos.models import ModelRun
bad = [r for r in ModelRun.objects.exclude(model__in=['backtest','chaos_rolling']) if '-' in r.race_key and r.race_key.split('-')[0].isdigit() and not S.in_schedule(*map(int, r.race_key.split('-')))]
print([(r.model, r.race_key, r.id) for r in bad])"
```

If the list is what you expect (2026-24 runs only), delete them by the ids it printed:
`dc exec -T worker-t3 python manage.py shell -c "from api.chaos.models import ModelRun as M; print(M.objects.filter(id__in=[<ids>]).delete())"`.
Pass: running the listing again prints `[]`; `curl -s -o /dev/null -w '%{http_code}\n' -H "X-API-Key: $KEY" http://localhost/api/chaos/races/2026/24/` prints `404`.

A4. Rebuild the baseline predictions so no driver is keyed `#<number>` (driver codes were stored by step 4; the
baselines were not rebuilt):

```bash
dc exec -T worker-t3 python manage.py chaos_backfill --years 2018-2026 --skip-ingest 2>&1 | tee ~/chaos_rebase.log | tail -5
dc exec -T worker-t3 python manage.py shell -c "
from api.chaos.models import ChaosPrediction as P
print(sorted(set(P.objects.filter(entity__startswith='#').values_list('year','round_number','entity')))[:20])"
```

Pass: one `baseline <year> R<round>: ok` per race; the second command prints `[]`. If it lists rows, they belong to
races whose result rows still lack a code: run `chaos_backfill --years <year> --codes-only` for that year and repeat.

A5. Power check (not run yet; the rolling evaluation already ran and is validated: 51 of 93 races, p = 0.0045):

```bash
dc exec -T worker-t3 python manage.py chaos_power --from-data --seasons 2023-2026 --reps 30 --sims 800 | tee ~/chaos_power.txt
```

Pass: prints the effect size and `power NN% at N races`. Send it; it says how much the "validated" verdict can be trusted.

A6. Re-run the rolling evaluation on the rebuilt data (confirms the verdict did not depend on the `#` keys):

```bash
dc exec -T worker-t3 python manage.py chaos_rolling --seasons 2023-2026 --tune --tune-seasons 2022 --boot 3 --sims 1500 | tee ~/chaos_rolling_v21.txt
```

Pass: ends `VALIDATED: True|False (...)` and `saved ModelRun <id>`. Report if it flipped from True.

A7. Audit everything stored (new command; read-only, exits with an error on any fault):

```bash
dc exec -T worker-t3 python manage.py chaos_audit --years 2018-2026 --json /features/chaos_audit.json | tail -15
```

Pass: the last line reads `checked N races: 0 failures, ...`. Warnings `no_simulator_run` for 2018-2022 are expected
(simulator runs were made for 2023 on); to add them: step 9 with `r['year'] >= 2019`.

A8. API checks for the fixes:

```bash
KEY=$(grep '^INTERNAL_API_KEY=' .env | cut -d= -f2)
curl -s -H "X-API-Key: $KEY" "http://localhost/api/chaos/races/2024/8/" | python3 -c "
import json,sys; c=json.load(sys.stdin)['chaos_point']; print({k: c.get(k) for k in ('value','raw_value','typical_raw','direction','percentile','of_races','stage','stage_note')})"
curl -s -H "X-API-Key: $KEY" "http://localhost/api/chaos/races/2024/8/drivers/" | python3 -c "
import json,sys; d=json.load(sys.stdin); print('without position:', [r['driver'] for r in d['drivers'] if not r['position']])"
```

Pass: for 2024 R8 `value` is above 0 when `percentile` is above 50 (it was -0.11 at 87 before), `raw_value` keeps the
old number, `stage_note` starts with `hindcast`; `without position: []`.

A9. Frontend (repository `F1-PROJECT-FRONTEND`, PR "Show Chaos Point v2 on the race page"): deploy it the usual way
after merging, then open `/race/2024/8`. Pass: the Chaos meter card starts with a "Chaos Point" block showing a signed
value in positions, "more chaotic than N% of M races", a hindcast line, three numbers to check, and a badge that reads
"Backtested" while the latest `chaos_rolling` run is validated (it reads "Not proven" otherwise).

## 0. Back up

```bash
make backup && make backups | tail -3
```

Pass: a dump from the last minute is listed.

## 1. Get the code and rebuild

Before the PR is merged, test the branch; after merging, use the branch the VM normally deploys.

```bash
cd ~/F1-project && git fetch && git checkout chaos/rebuild-v2 && git pull
git log --oneline -1                     # note the commit
make build                               # web image (workers share it)
dc up -d --force-recreate web beat worker-t3
```

Pass: `dc ps` shows web, beat and worker-t3 healthy (about 2 min).
`dc exec -T web python -c "import api.chaos.pace, api.chaos.simulate, api.chaos.rolling; print('ok')"` prints `ok`.

## 2. Migrations (none expected)

```bash
dc exec -T web python manage.py migrate --check
```

Pass: exit 0, nothing to apply. If it lists a migration, stop: this branch should not add one.

## 3. Worker settings

`docker-compose.yml` now sets, on worker-t3: `CHAOS_ENABLE_KUMO=false` (Kumo no longer runs in the pipeline),
`CHAOS_SIM_N=4000`, `CHAOS_SIM_BOOT=8`, `CHAOS_FETCH_QUALIFYING=1`. The web service serves the baseline under
`model=auto`; `CHAOS_SERVE_KUMO=1` on web restores the v1 order (rollback only).

```bash
dc exec -T worker-t3 env | grep '^CHAOS_' | sort
dc exec -T web python manage.py shell -c "from f1_project.celery import app; print(sorted(app.conf.beat_schedule))"
```

Pass: the four `CHAOS_` values above appear; the schedule lists `chaos-refresh-after-qualifying`.

## 4. Driver codes on stored results, then labels and features

v1 keyed any driver without a pit or position row as `#<number>` (lap-1 crash victims). This stores Jolpica's code on
every result row (one Jolpica call per race that lacks codes; safe to rerun), then rebuilds labels, features and the
baseline predictions. (The first version of this step said `--skip-predict`; that left baseline runs keyed `#<number>`,
which the 2026-12-23 live test found. Section A below repairs it.)

```bash
dc exec -T worker-t3 python manage.py chaos_backfill --years 2018-2026 --codes-only 2>&1 | tee ~/chaos_codes.log | tail -20
```

Pass:
- The log has `labels done.`, a `features: {...'status': 'ok', 'version': 'f2-...'}` line (feature version 2) and one
  `baseline <year> R<round>: ok` line per race.
- `grep -c "still missing" ~/chaos_codes.log` lines all read `0 still missing` (list any that do not).
- No `#` keys remain:

```bash
dc exec -T worker-t3 python manage.py shell -c "
from api.chaos import history as H
bad = sorted({(r['year'], r['round'], c) for r in H.load_races() for c in r['drivers'] if c.startswith('#')})
print(len(bad), bad[:20])"
```

prints `0 []`. If not, send the list: those races need a code from another source.

## 5. Sanity of the new race dicts

```bash
dc exec -T worker-t3 python manage.py shell -c "
from collections import Counter
from api.chaos import history as H
races = H.load_races()
print('races', len(races), 'seasons', sorted({r['year'] for r in races}))
print('outcomes', Counter(d['outcome'] for r in races for d in r['drivers'].values()))
print('teams', Counter(d['cid'] for r in races for d in r['drivers'].values()).most_common(15))
print('races with <2 finishers', [ (r['year'], r['round']) for r in races if sum(d['outcome']=='finish' for d in r['drivers'].values()) < 2])"
```

Pass: about 180 races over 2018-2026; `dnf` is roughly 10 to 15% of driver-races; `excluded` is small; the team list
shows lineage ids only (`red_bull`, `racing_bulls`, `aston_martin`, `alpine`, `audi`, `mercedes`, `ferrari`, `mclaren`,
`williams`, `haas`, plus `cadillac` for 2026). An unexpected id means a team name missing from
`backend/api/chaos/data/team_lineage.yaml`: report it (the log also prints `team '...' is not in team_lineage.yaml`).
No race should have fewer than 2 finishers.

## 6. Power check (do this before reading any verdict)

```bash
dc exec -T worker-t3 python manage.py chaos_power --from-data --seasons 2023-2026 --reps 30 --sims 800 | tee ~/chaos_power.txt
```

About 15 s on the dev machine. Pass: it prints the effect size taken from the data (`kappa`, `n_bar`, `bg`, `q`,
`field_dnf`) and a final line `power NN% at N races: ...`.
- Power >= 80%: a "not validated" verdict in step 7 means the chaos layer really does not help.
- Power < 80%: "not validated" means "cannot tell". Keep the forecast labelled unproven and lean on realised chaos.
Send the whole output either way.

## 7. Rolling evaluation of the simulator (the gate)

Tunes the pace parameters on 2022 only, then forecasts every race of 2023-2026 from its past and scores chaos on, chaos
off and finish = grid.

```bash
dc exec -T worker-t3 python manage.py chaos_rolling --seasons 2023-2026 --tune --tune-seasons 2022 --boot 3 --sims 1500 \
  --out /features/chaos_rolling_2023-2026.json | tee ~/chaos_rolling.txt
dc cp worker-t3:/features/chaos_rolling_2023-2026.json ~/chaos_rolling_2023-2026.json
```

About 3 s per 20 races on the dev machine plus tuning (9 settings x 2022). Pass:
- Three lines `on:`, `off:`, `grid:` with a mean log score and RPS each, two paired-test lines, then
  `VALIDATED: True|False (...) races=N` and `saved ModelRun <id>`.
- `races` is close to the number of 2023-2026 races stored.
- Read it: `on` should beat `grid`; whether `on` beats `off` is the question. Record the verdict line as it is.

`/features` is the `ml_features` volume (worker-t3 and worker-ml), so the report survives the container.

## 8. Event-model backtest (rolling origin)

```bash
dc exec -T worker-t3 python manage.py chaos_backtest --seasons 2020-2026 --models beta_binomial,lightgbm | tee ~/chaos_backtest.txt
```

(`lightgbm` is only in the ml image; on worker-t3 it is skipped with a named reason, which is fine. To include it:
`dc --profile ml run --rm worker-ml python manage.py chaos_backtest --seasons 2020-2026 --models beta_binomial,lightgbm,kumo`.)

Pass: `beta_binomial: mean Brier ...` line, a report path ending `rolling_2020-2026.json`, and the Canada check line.
These numbers replace the 2026-11-25 smoke numbers in the README (they were leave-one-season-out and optimistic).

## 9. Simulator runs for recent races (fills the percentile)

Post-race runs for finished races (labelled `post_race`, real grid, with realised chaos). The percentile needs at
least 10.

```bash
dc exec -T worker-t3 python manage.py shell -c "
from api.chaos import history as H
from api.chaos.tasks import run_simulation
for r in H.load_races():
    if r['year'] >= 2023:
        print(r['year'], r['round'], run_simulation(r['year'], r['round'])['status'])" | tee ~/chaos_sims.txt | tail -5
```

Pass: every line ends `ok`; `grep -vc ' ok$' ~/chaos_sims.txt` prints 0.

## 10. The coming race: qualifying and the post-qualifying forecast

After qualifying of the next race (`Y`, `R` below), store qualifying and run the pipeline. Normally the Saturday 23:00
UTC beat run does this; this is the manual path.

```bash
Y=2027; R=1
dc exec -T worker-t3 python manage.py populate_race --year $Y --round $R --session Q
dc exec -T worker-t3 python manage.py shell -c "from api.chaos.tasks import run_baseline, run_simulation; print(run_baseline($Y,$R)['status'], run_simulation($Y,$R))"
```

Before qualifying, `run_simulation` returns `awaiting_grid` and stores nothing: that is correct.
Pass: after qualifying it returns `{'status': 'ok', 'stage': 'post_qualifying', ...}`.

## 11. API checks

```bash
KEY=$(grep '^INTERNAL_API_KEY=' .env | cut -d= -f2)
curl -s -H "X-API-Key: $KEY" "http://localhost/api/chaos/races/$Y/$R/" | python3 -c "
import json,sys; d=json.load(sys.stdin); print(d['payload_version'], d['forecast'], json.dumps(d['chaos_point'])[:600]); print('chaos_index', d['chaos_index'], d['model']['model'])"
curl -s -H "X-API-Key: $KEY" "http://localhost/api/chaos/races/$Y/$R/drivers/" | python3 -c "
import json,sys; d=json.load(sys.stdin); print(d['position_source']); print([(r['driver'], (r['position'] or {}).get('p_win')) for r in d['drivers']][:5])"
curl -s -H "X-API-Key: $KEY" "http://localhost/api/chaos/model/" | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin)['simulator'])[:600])"
```

Pass: `payload_version` 2; `forecast.stage` is `post_qualifying` (or `pre_qualifying` with `chaos_point.status`
`awaiting_grid` before qualifying); `chaos_point.validation.verdict` matches step 7; `chaos_index` still present and
`model.model` is `beta_binomial`; drivers show `position_source` and win probabilities; the model page shows the
`simulator` block. The frontend pages for chaos still load (they read the v1 keys).

## 12. Report back

Send: the commit from step 1; the outputs of steps 4 (tail and the `#` check), 5, 6, 7 and 8; the step 11 race payload;
and the wall-clock time of steps 6, 7 and 9 on the VM.

## Weekend check (first race weekend after deploying)

On Sunday morning:
```bash
dc logs --since 12h beat | grep chaos-refresh-after-qualifying
dc exec -T web python manage.py shell -c "from api.chaos.models import ModelRun as M; print(list(M.objects.filter(model='chaos_sim', size='post_qualifying').order_by('-created_at').values_list('race_key','created_at')[:3]))"
```
Pass: the Saturday run fired and the coming race has a `post_qualifying` run made before the race start. A race held on
a Saturday (Bahrain and Jeddah in 2024) is already over at 23:00 UTC: run step 10 by hand after its qualifying.

## Rollback

- Serve Kumo by default again: set `CHAOS_SERVE_KUMO=1` on web in `docker-compose.yml`, `dc up -d web`. Run Kumo in the
  pipeline again: `CHAOS_ENABLE_KUMO: "true"` on worker-t3.
- Code: `git checkout <previous commit>` (step 1 notes the current one), `make build`, `dc up -d --force-recreate web beat worker-t3`.
  The new runs (`chaos_sim`, `chaos_rolling`) are ignored by v1 code and can stay; to remove them:
  `dc exec -T web python manage.py shell -c "from api.chaos.models import ModelRun as M; print(M.objects.filter(model__in=['chaos_sim','chaos_rolling']).delete())"`.
- Driver codes added in step 4 are extra keys on result rows; v1 ignores them.
