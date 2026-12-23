# Chaos Point v2: architecture, findings and ordered fixes

Status: implemented on branch `chaos/rebuild-v2` (2026-12-22), unit-tested on synthetic data, **not yet run on real
data**. The council record behind every choice here is `COUNCIL.md`; the earlier decisions it builds on are in the
review Doc "Chaos Point option (c): architecture review and small-data fixes" (Decisions section). VM steps:
`VM_RUNBOOK.md`. The step-by-step build instructions a coding agent follows: `IMPLEMENTATION_PROMPT.md`.

## What Chaos Point is now

**Chaos Point (forecast)** = how much safety cars, crashes and failures are expected to scatter the finishing order,
compared with a typical race, in positions. The simulator stores the raw score: mean over drivers of the standard
deviation of the simulated classification rank with chaos on, minus the same with chaos off (`raw_value`). The served
`value` is that raw score minus the median raw score of the other forecast races, so above zero = more chaotic than a
typical race, and its sign always agrees with the percentile.

Why centred (v2.1, 2026-12-23): the live check found the raw score below zero for all 84 races checked while the
percentiles ran from 23 to 100 (2024 R8: -0.11 and "more chaotic than 87%"). That is built into the raw score, not a
ranking bug: chaos off gives every car the field-average retirement risk, and risk spread evenly scatters the order
more than the same total risk concentrated on the fragile cars (and kappa ** (n - n_bar) averages above 1). The raw
zero therefore means nothing; the ranking was right (no pair of races out of order). The model-doubt band (p10/p90
over pace bootstrap refits) is shifted the same way. With fewer than 10 other races there is no typical race, and
`value` is null while `raw_value` is still given.

**Gate.** `validation.validated` is true only when the rolling backtest shows chaos on beating chaos off on per-driver
log score (paired test on per-race totals, one-sided p < 0.05). Until then the number is shown as unproven.

**Realised chaos (after the race)** = how surprising the actual classification was under the pace-only model:
mean |actual rank - expected rank| and the share of chaos-off simulations that were less surprising.

**Checkable numbers** beside it (Outsider): chance of any SC/VSC/red, expected retirements, chance the winner starts
outside the top 3.

**When.** After qualifying only (`forecast.stage = post_qualifying`), from stored qualifying. Before that the payload
says `awaiting_grid`; event probabilities (the v1 targets) are still served.

## Findings in v1, worst first

| # | Finding | Where | Fixed by |
|---|---|---|---|
| 1 | Nothing produced finishing positions, so the accepted definition of Chaos Point could not be computed; `chaos_index` was an untested sum of probabilities | `service.race_payload` | pace + simulator, `chaos_point` block, gate |
| 2 | Leave-one-season-out fitted the 2019 fold on 2022-2026 rows: every reported metric was optimistic | `backtest.run_fold` | rolling origin |
| 3 | Served Kumo saw a `year` column the backtest dropped: the scored model was not the served one | `ml_tasks.run_kumo` vs `backtest.DROP_FEATURES` | `features.model_columns` shared |
| 4 | Live forecasts used the previous race's grid | `history.target_race` | grid from stored qualifying, else none |
| 5 | Race-day weather (measured during the race) was a feature; live rows had none | `features._static` | removed; circuit rain rate from earlier races |
| 6 | `total_laps = max(laps)` gave away red-flag and rain-shortened races | `history.load_races`, `features` | race length expected from earlier races |
| 7 | Drivers without a pit or position row (lap-1 crashes) were keyed `#NN`, splitting the incident history | `history.load_races`, `tasks.build_labels` | Jolpica driver code on results |
| 8 | Mechanical failures were partly charged to drivers | `history.drv_chain` | team level only, split at 2026 for a new power unit |
| 9 | Renamed teams started from nothing | raw team strings | `lineage.py` + `team_lineage.yaml` |
| 10 | Isotonic calibration needed 200 live points: identity forever | `ml_tasks.calibrate_and_store` | Platt, 60 points |
| 11 | Mon/Wed schedule never saw a real grid | `celery.py` | Saturday 23:00 UTC run + qualifying fetch |

## Layers

```
data (stored results, qualifying, labels)
   |
   v
history.py      race dicts: drivers {team, cid, grid, number, finish, status, laps, outcome}, events, incidents
lineage.py      team name -> constructor id; mechanical key split at 2026 for a new power unit
   |
   +--> features.py / baseline.py / backtest.py / ml_tasks.py   event probabilities (v1 targets, leak-free, rolling)
   |
   +--> pace.py        weighted Plackett-Luce: grid term + driver + constructor + era steps; season-stratified bootstrap
   +--> simulate.py    hazards (team mechanical, driver incident, lap-1 by grid band, incident -> neutralisation link q,
   |                   background neutralisations per circuit), kappa shuffle, modes on / off / grid, realised chaos
   +--> scoring.py     position log score, RPS, Diebold-Mariano with HLN correction
   +--> rolling.py     forecast(), evaluate() (rolling origin), tune(), power_check()
   |
   v
tasks.run_simulation -> ModelRun(model="chaos_sim", size=stage)   frozen once the race has a result
chaos_rolling        -> ModelRun(model="chaos_rolling")           validated, verdict, tuned params
service.py           payload_version 2: forecast, chaos_point, per-driver position block; chaos_index unchanged
```

### Pace (`pace.py`)
strength = beta * -log(grid) + d[driver] + c[constructor] + step_2022[constructor] + step_2026[constructor].
Weights 0.5 ** (races ago / half_life). Ridge on abilities (rookies and new teams start at the average). Steps have a
Gaussian penalty with sd `jump_sd`, one number for both boundaries, tuned on 2022. Finishers only: under Plackett-Luce
the order of any subset follows the same model, so this is consistent if retiring is unrelated to pace; the lap-1 grid
band hazard covers the main exception. Pit-lane starts and unknown grids count as the back. Fit: L-BFGS on a padded,
vectorised likelihood with an analytic gradient (gradient checked against finite differences in the tests).

### Chaos layer and simulator (`simulate.py`)
Per simulated race: mechanical retirement (team Beta posterior, drawn per simulation), lap-1 incident (grid band Beta),
later incident (driver Beta x (1 - lap-1 share)); neutralisations = Binomial(incidents, q) + Poisson(circuit background
rate); survivors ordered by Plackett-Luce on strengths x kappa ** (n - n_bar) (Gumbel-max sampling); retirements ranked
after finishers by laps completed. Chaos off: field-average retirement rate for everyone, tau = 1. Grid baseline:
grid-only strengths, field-average retirements, tau = 1.

### Evaluation (`rolling.py`, `scoring.py`)
Every race of the scored seasons is forecast from races strictly before it. Per-driver categories P1..PD and DNF,
smoothed (alpha 0.5). Headline: mean log score; RPS beside it. Paired tests on per-race means: on vs off (the gate), on
vs grid, off vs grid. Tuning (half-life, jump sd) only on tuning seasons (default 2022); the command refuses overlap.

## API (backward compatible)

`/api/chaos/races/<y>/<r>/` keeps every v1 key (`chaos_index` keeps its meaning) and adds `payload_version: 2`,
`forecast {stage, grid_source, entry_source, note}`, `chaos_point {status, value, p10, p90, unit, percentile,
race{...}, realised, validation{validated, verdict}}`. `/drivers/` adds `forecast`, `position_source` and a `position`
block per driver (grid, expected rank on and off, p_win, p_podium, p_points, p_dnf, position_dist) or null. `/model/`
adds `simulator` (latest rolling evaluation). `auto` serves the Beta-Binomial baseline; Kumo only when asked, or with
`CHAOS_SERVE_KUMO=1` (rollback to v1 order). Driver profile: the mechanical row is the team's record (`level: team`).

## Ordered fix list

This PR (no database, unit tests only), in the order they were built:
1. Identity: `lineage.py` + `team_lineage.yaml`; `history.driver_ids` prefers the results row's `driver_code`;
   `chaos_backfill` stores Jolpica codes (`--codes-only` pass); `outcome_of`.
2. Mechanical failures to the team (`drv_chain(..., target, year)`), 2026 power-unit split.
3. Leaks: no race-day weather (circuit rain rate instead), expected race length, `model_columns` shared by backtest and
   Kumo, `era_2026`.
4. Grid: stored qualifying or nothing; `forecast.stage`.
5. Rolling-origin event backtest with two seasons of burn-in.
6. Platt calibration; Kumo out of default serving with a rollback switch.
7. Pace model, chaos layer, simulator, scoring, rolling evaluation, tuning, power check.
8. `run_simulation` (frozen forecasts), qualifying fetch, Saturday beat entry, chain step.
9. v2 payloads, serializers, model page.
10. Commands `chaos_rolling`, `chaos_power`; docs, README model card.

Follow-ups (each only after `chaos_rolling` has a verdict on real data):
- If DNFs per simulated race spread less than real ones: add the shared shock (decision 3's condition).
- If pace uncertainty is badly calibrated (rank PIT histogram): PyMC version of the pace model (decision 1's condition).
- Sprint races as extra pace data; grid penalties (starting grid instead of qualifying order).
- Pre-race forecast weather as a hazard input.
- Frontend: show `chaos_point` with its percentile, the checkable race numbers and the validation line.
- Points and championship odds from the same simulator (Expansionist), once validated.
- Retire LightGBM/Kumo code entirely if they never beat the baseline in the rolling event backtest.

## Known limits
- Qualifying order stands in for the grid; penalties are not applied (stated in the payload).
- kappa is fitted in-sample against the same pace fit (slightly optimistic); it is one number.
- About 20 red flags in the data: red flags are one severity of the neutralisation count, not modelled on their own.
- 2026 is short, so the 2026 step is checked, not tuned.
- Power on ~80-100 scored races is unknown until `chaos_power --from-data` runs.
