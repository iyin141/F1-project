# Chaos Point council, 2026-12-22

Five advisors answered one framed question independently, five reviewers judged their answers blind (as A to E), and
the chairman (the session that ran the council) wrote the verdict. The framed question is summarised first; the
advisors' own points and the reviews follow in full substance, then the verdict.

## The question

Rebuild Chaos Point: findings (what is wrong with the code, worst first), a new architecture, and an ordered fix list a
coding agent can execute, with what must run on the VM. Fixed by earlier decisions (accepted 2026-12-22): Plackett-Luce
pace with time decay and race bootstrap, grid as input; one fixed constructor jump at 2022 and 2026; independent driver
and team retirement rates plus an incident to SC/VSC/red link and a lap-1 multi-car crash; mechanical failures to the
team, with a flag for 2026's new suppliers; per-driver position log score with RPS, paired test per race; benchmarks of
a probabilistic finish = grid and the model with chaos off. Chaos Point = the extra spread beyond pace, counted only if
chaos on beats chaos off; forward-in-time testing only. Open: forecast timing, whether ~180 races can show a gain, the
fate of LightGBM and Kumo, driver vs car, frontend compatibility.

## The advisors

Letters are the anonymous labels the reviewers saw.

### The Executor (A)
- Blocking: `history.load_races` keeps only team and grid per driver, so no pace model can train; `target_race` copies
  the last race's grid; race-day weather is in training rows but `{}` live; leave-one-season-out trains on later
  seasons; raw team strings; `chaos_index` is an untested sum of probabilities.
- Architecture: `lineage.py` + YAML, `pace.py`, `hazards.py`, `simulate.py`, `scoring.py`, `rolling.py`; service keeps
  payload keys, `chaos_index` becomes the spread gain with a `validated` flag.
- This PR: add finish/laps/status/constructor to races; drop weather; stub with grid None; rolling harness with a test
  that no future race reaches a fit; pace recovering known strengths; simulator on a seeded toy season; scoring against
  hand values; snapshot test of the payload; Kumo and LightGBM behind flags.
- Timing: forecast before qualifying with grid priors from pace.

### The Contrarian (B)
- The served model is not the backtested one: `backtest` drops `year`, `run_kumo` does not, so production Kumo sees a
  calendar year no training row had.
- Leaks beyond weather: `total_laps = max(laps)` exposes red-flag and rain-shortened races (and the window count);
  the grid is real in training but copied live.
- Identity: drivers without a pit or position row (lap-1 crash victims) are keyed `#NN`, splitting exactly the incident
  rows; teams have no lineage.
- Calibration never switches on: 200 live points is about nine seasons at race scope.
- Must have: one feature path for serving and backtest; scheduled laps; forecast after qualifying only; Kumo and
  LightGBM out of serving; `chaos_index` versioned. Run the power check (open question b) before building the simulator.

### The Outsider (C)
- Nobody can say what a Chaos Point of 4.2 means; the v1 index has no unit, and "extra spread beyond pace" describes the
  model's insides. The "conservative" band is just per-driver bands added up.
- Print the forecast moment on the page; never borrow a grid. Lead with numbers a fan can check on Sunday: chance of
  SC/VSC/red, expected retirements, chance the winner starts outside the top 3. Show Chaos Point as a percentile against
  past races, with a public scorecard and one line on whether chaos beats finish = grid.
- First: delete the weather and the grid copy; decide timing; check power; keep `chaos_index` and add plain fields.

### The First Principles Thinker (D)
- The five event classifiers are not Chaos Point; they are inputs to a simulator that does not exist. Nothing measures
  finishing positions.
- Findings: no label for what Chaos Point claims (a lap-70 SC that changes nothing counts as chaos); every metric invalid
  (leave-one-season-out); train/live mismatch; mechanical DNFs on drivers, no lineage.
- Architecture built backwards from the measurement; Chaos Point forecast = spread on minus off; **realised chaos** after
  the race = how surprising the result was under chaos off. Gate: show it only when on beats off; else "unproven".
  After qualifying only; retire LightGBM and Kumo from serving. If 180 races cannot detect a gain, ship realised chaos as
  a descriptive stat and drop the forecast claim.

### The Expansionist (E)
- The simulator matters more than the number: the same engine gives points and championship odds and counterfactuals.
- One engine, two grids (before qualifying from simulated pace, after from the real grid); scoreboard as a feature;
  LightGBM and Kumo as challengers on the SC hazard only; power check by planting a known effect; `chaos_index` redefined
  as positions; five PRs.

## Peer reviews

| Reviewer | Strongest | Biggest blind spot | All five missed |
|---|---|---|---|
| 1 | B: the only one with new code defects; good order (identity and leaks, then power check). A second (`load_races` drops finish data) | C: presentation only; E: scope | grid vs qualifying order (penalties, pit-lane starts, DSQ); `slow_stop` and `unlucky_stop` orphaned; VM compute budget; block bootstrap and burn-in; sprints |
| 2 | D: works backwards from the claim, adds realised chaos and a fallback if power fails; merge B's findings into it | A: no power check; pre-qualifying "grid priors from pace" is the shelved qualifying model by the back door. E: scope | tuning on the scored folds leaks (nested rolling needed); orphaned stop targets; compute; sprints and classified non-runners; 2026 too short to check the jump |
| 3 | B (code findings, shared feature path, power first); D close | C: no code findings; E: scope | orphaned stop targets; cold start for new teams (Cadillac) and reserves; where a live entry list comes from; season-block bootstrap; shadow run with rollback; sprints |
| 4 | B, three bugs checked in code (`year`, `total_laps`, `#NN`) | C; E next | **chaos off must keep base-rate DNFs**, or its log score collapses and the gate is a formality; the Mon/Wed pipeline never sees a real grid, so after-qualifying needs a trigger; relabel `#NN` rows and invalidate old predictions |
| 5 | B (bugs confirmed); D's gate and realised chaos the best ideas | C | weather deleted with no replacement (circuit rain history); pit-lane starts (`grid=0`) and penalties; new teams; sprints; classified retirements break simple censoring; frozen forecasts stored when made |

Tally: strongest B 4, D 1. Blind spot C 4, A 1; E called scope creep by four.

## Verdict (chairman)

**Agreed by all five, high confidence.** Remove race-day weather and the grid copy; replace leave-one-season-out with
rolling origin; add team lineage and move mechanical failures to the team; build pace and a simulator, because Chaos
Point is defined on finishing positions and nothing in v1 produces them; keep `chaos_index` for the frontend.

**Clashes and how they were settled.**
- Forecast timing: A and E wanted a pre-qualifying forecast from simulated pace; B and D after qualifying only; C either,
  but printed. Settled: **after qualifying only**, from stored qualifying, with a new Saturday 23:00 UTC run so the
  pipeline actually sees the grid (reviewer 4). Before that the payload says `awaiting_grid`. A pre-qualifying grid is
  the shelved qualifying model under another name (reviewer 2).
- What `chaos_index` means: B, D and E wanted it redefined; C wanted plain fields beside it. Settled: **keep its v1
  meaning** (expected disruptive events, a count a fan can check), and add a separate `chaos_point` block in positions
  with a percentile and the checkable race numbers C asked for. Changing a field's scale under a live frontend is worse
  than adding one.
- LightGBM and Kumo: retire from default serving (B, D), keep as flagged challengers (A, E). Settled: **off by default**,
  still runnable and requestable, with `CHAOS_SERVE_KUMO=1` as the rollback.

**Blind spots that changed the design.**
- Chaos off keeps field-average retirements (reviewer 4). Without it the gate is meaningless.
- Driver identity from Jolpica codes; `total_laps` replaced by the race length expected from earlier races; the `year`
  column dropped from the served model as well (B).
- Rain: the circuit's rain rate in earlier races replaces race-day weather (reviewer 5).
- Frozen forecasts: a post-qualifying forecast is never overwritten once the race has a result (reviewer 5).
- Tuning is done on 2022 only and scored on 2023 on; the command refuses overlapping seasons (reviewer 2).
- Bootstrap resamples races within each season (reviewers 1 and 3).
- Pit-lane starts count as the back of the grid; qualifying order stands in for the grid and the payload says that
  penalties are not applied (reviewers 1 and 5).
- `slow_stop` and `unlucky_stop` stay as descriptive per-driver rates; they do not feed the simulator or Chaos Point.
- Realised chaos (D) is stored for every post-race run.
- Power check (B, C, D) ships as a command, unit-tested, to run on the VM before anyone reads the verdict.

**Not done, on purpose.** Championship odds and counterfactuals (E), a pre-qualifying forecast, sprint races, forecast
weather, a shared-shock model, betting odds, PyMC. Each is a follow-up once `chaos_rolling` has a verdict.

**The one thing to do first on the VM.** Run `chaos_power --from-data`. If power at the real race count is low, a
"not validated" from `chaos_rolling` means "cannot tell", and Chaos Point should be shown as realised chaos only.
