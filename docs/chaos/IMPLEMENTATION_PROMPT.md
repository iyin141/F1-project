# Implementation prompt: Chaos Point v2

You are a coding agent working in this repository (Django REST API, Celery, Postgres, `backend/api/chaos`). Build
Chaos Point v2 as specified in `docs/chaos/ARCHITECTURE.md`, following the steps below in order. Each step ends with
acceptance checks; do not start the next step until they pass. You have no database with real data and no access to the
production VM: everything that needs real data goes into `docs/chaos/VM_RUNBOOK.md`, never into a command you run.

Status: executed on branch `chaos/rebuild-v2` (2026-12-22). Keep this file as the specification and the checklist for
reviewing or redoing the work.

## Ground rules
- Python 3.13, numpy, scipy, pandas, scikit-learn only (all already in `backend/requirements.txt`). No new dependency.
- Tests: `cd backend && python -m pytest -q api/chaos` (sqlite test settings, network blocked by `conftest.py`).
  Lint: `cd backend && ruff check api/chaos`.
- Never import torch or sdm outside `api/chaos/ml_tasks.py` (a test checks this).
- Keep every existing API key. New fields only. `chaos_index` keeps its v1 meaning.
- Every new number that reaches the API says where it came from (`stage`, `grid_source`, `validation`).
- No migration is needed: new runs reuse `ModelRun` (`model="chaos_sim"`, `size=<stage>`; `model="chaos_rolling"`).

## Step 1. Identity
1. Add `backend/api/chaos/data/team_lineage.yaml` (constructor id -> names, incl. Toro Rosso/AlphaTauri/RB/Racing Bulls;
   Force India/Racing Point/Aston Martin; Renault/Alpine; Sauber/Alfa Romeo/Kick Sauber/Audi; Cadillac) with
   `new_pu_2026: [red_bull, racing_bulls, aston_martin, audi, cadillac]`.
2. Add `api/chaos/lineage.py`: `constructor_id(name)` (case/space-insensitive, unknown names slugged and logged once),
   `mech_key(team, year)` (`<id>@pu2026` from 2026 for a new-PU team), `era(year)` (0, 1 from 2022, 2 from 2026).
3. In `history.py`: `driver_ids(results, rows)` with the results row's own `driver_code` winning; `outcome_of(row)` ->
   finish / dnf / excluded; driver dicts gain `cid, number, finish, status, laps, outcome`; race dicts gain `incidents`.
   Use `driver_ids` in `tasks.build_labels` too.
4. `chaos_backfill`: store Jolpica `Driver.code` as `driver_code` on result rows (new rows and `add_codes` for stored
   ones); `--codes-only` flag.

Accept: renamed teams map to one id; a lap-1 crash victim with no pit/position row keeps its code; `outcome_of` handles
Finished, +N Laps, Lapped, causes, DSQ, DNS, Unknown-with-position.

## Step 2. Mechanical failures belong to the car
`drv_chain(code, team, target="", year=0)`: for `dnf_mechanical` -> `[("g",""), ("team", mech_key(team, year))]`;
otherwise `[("g",""), ("team", constructor_id(team)), ("d", code)]`. Update every caller (`Counts.update`, features,
baseline, driver profile). The driver profile's mechanical row reports the team's counts with `level: "team"`.

Accept: teammates have identical mechanical rates; a renamed team's rate equals the old name's.

## Step 3. Leaks
- Remove race-day weather from features; add `circ_rain_rate` from `Counts.rain_rate` (earlier races only).
- `total_laps` feature = `Counts.scheduled_laps(circuit)` (median of earlier races); `window_frac` uses it.
- `features.model_columns(df)` = features minus live-only minus `DROP_FEATURES=("year",)`; use it in `backtest.run_fold`
  AND `ml_tasks.run_kumo`. Add `era_2026`. Bump `FEATURE_VERSION` to "2".

Accept: existing leakage tests pass; the Kumo test asserts `year` never reaches the model.

## Step 4. Grid of an upcoming race
`history.qualifying_field(year, rnd, hist)` reads `QualifyingResultData` (codes via driver numbers seen in history).
`target_race` stub: with qualifying -> `stage="post_qualifying"`, `grid_source="qualifying"`; without -> the previous
race's entry list with every grid `None`, `stage="pre_qualifying"`. A finished race has `stage="post_race"`.

Accept: no stub ever carries the previous race's grid.

## Step 5. Rolling-origin event backtest
`backtest.run_fold`: train on seasons `< held`, score `held`; feature tables built once per prior strength (shared
across folds); `MIN_TRAIN_SEASONS=2`; report `design="rolling_origin"`; file stem `rolling_...`; ModelRun race key
`rolling-<a>-<b>`. Update the command help.

Accept: a test proves relabelling later seasons changes no earlier fold's predictions.

## Step 6. Calibration and serving order
`ml_tasks.platt(ps, ys)` (logistic on logit p; None if slope <= 0); `CAL_MIN_POINTS=60`; method label `logistic`.
`service.auto_order()` = baseline only, unless `CHAOS_SERVE_KUMO=1` (v1 order, rollback). `model_block` reports the
baseline under auto as not a fallback.

Accept: Platt improves log loss on synthetic overconfident data and refuses a decreasing map.

## Step 7. Pace, chaos layer, simulator, scoring
- `pace.py`: `PaceParams(half_life=40, ridge=1, jump_sd=1, use_grid=True)`; `fit`, `bootstrap` (resample races within
  each season), `PaceFit.strengths(race)`.
- `simulate.py`: `fit_hazards`, `driver_rates`, `fit_kappa`, `simulate(mode in on/off/grid)`, `SimResult.spread`,
  `position_dist` (smoothed), `realised`.
- `scoring.py`: `race_scores` (log score, RPS), `dm_test` (HLN-corrected, one-sided).
- `rolling.py`: `forecast` (awaiting_grid without a grid; Chaos Point with bootstrap band), `evaluate`, `summarize`
  (`validated` gate), `tune`, `power_check`, `power_settings_from_history`.

Accept (tests in `test_pace_sim.py`): pace recovers true strengths (correlation > 0.95); analytic gradient matches
finite differences; 2022 step exists only from 2022; unknowns at 0; every simulated race is a full classification;
chaos off keeps retirements and scores finitely; teammates share the mechanical rate; kappa < 1 when neutralised races
are shuffled more; scores match hand values; DM test finds a consistent gain and not noise; rolling never passes a
future race; power check finds a strong effect and not a null one.

## Step 8. Task, schedule, pipeline
`tasks.run_simulation(year, round, force=False)`: awaiting_grid before qualifying (stores nothing); stores
`ModelRun(model="chaos_sim", size=stage)`; a post-qualifying run is frozen once the race has a result; post-race runs
include `realised`. Parameters from the newest `chaos_rolling` run (`tasks.tuned()`). Env: `CHAOS_SIM_N` (4000),
`CHAOS_SIM_BOOT` (8). `ensure_qualifying` (env `CHAOS_FETCH_QUALIFYING`, default on, never raises) is called by
`refresh_chaos` for the coming race. Chain: build_labels -> build_features -> run_baseline -> run_simulation [-> Kumo].
Beat: `chaos-refresh-after-qualifying`, Saturday 23:00 UTC.

Accept: awaiting -> ok -> post-race added while the post-qualifying metrics stay identical.

## Step 9. Payloads
Race: `payload_version: 2`, `forecast`, `chaos_point` (status ok / awaiting_grid / not_run, value, p10, p90, unit,
percentile with at least 10 other races, race numbers, realised, validation). Drivers: `forecast`, `position_source`,
`position` per driver. Model page: `simulator`. Serializers updated for the schema.

Accept: endpoint tests cover pre-qualifying (`awaiting_grid`, `chaos_index` still present) and post-qualifying.

## Step 10. Commands and docs
`chaos_rolling` (`--seasons`, `--tune --tune-seasons`, refuses overlap, `--boot`, `--sims`, `--min-history`, `--out`,
saves `chaos_rolling`), `chaos_power` (`--from-data`, `--races`, `--reps`, `--sims`), `chaos_backfill --simulate`.
Docs: `ARCHITECTURE.md`, `COUNCIL.md`, `VM_RUNBOOK.md`, README model card paragraph.

Final acceptance: `python -m pytest -q api/chaos` all green; `ruff check api/chaos` clean; no torch import outside
`ml_tasks.py`; a draft PR against the default branch, not merged.
