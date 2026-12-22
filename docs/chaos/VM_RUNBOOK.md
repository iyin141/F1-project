# VM runbook: Chaos Point v2

Everything in Chaos Point v2 that needs real data runs here, on the Oracle VM, in order. Stop at the first step whose
**Pass** is not met and report the output. Conventions as in `docs/v2/VM_RUNBOOK.md`: run from the repository root,
`dc` = `docker compose` (`alias dc='docker compose'`), never paste `.env` values into chats or logs.

What changed and why: `docs/chaos/ARCHITECTURE.md`. Data commands run in `worker-t3`: it mounts the `ml_features` volume
(`/features`, where feature files and reports must land) and has the chaos settings; `web` has neither. No database migration is needed (new runs reuse `ModelRun`).
Timings below were measured on a dev machine with synthetic data at real size (180 races, 20 drivers); expect the
aarch64 VM to be 2 to 4 times slower. Record your real timings in step 12.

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
every result row (one Jolpica call per race that lacks codes; safe to rerun), then rebuilds labels and features.

```bash
dc exec -T worker-t3 python manage.py chaos_backfill --years 2018-2026 --codes-only --skip-predict 2>&1 | tee ~/chaos_codes.log | tail -20
```

Pass:
- The log ends with `labels done.` and a `features: {...'status': 'ok', 'version': 'f2-...'}` line (feature version 2).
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
