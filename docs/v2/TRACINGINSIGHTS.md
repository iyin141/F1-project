# TracingInsights data provider

FastF1 stays the primary source. When FastF1 has no usable data for a session (load fails, no laps, or laps without car or
position data when the caller asked for telemetry, which is how sessions look since the live feed needs an F1 login), the API reads the
TracingInsights files instead and answers on the same URLs with the same response shapes. The response says which source
answered: header `X-Data-Source: fastf1|tracinginsights` and, for JSON objects, a `data_source` key.

## Source tag on responses

`api/middleware_source.py` sets the tag for `/<year>/<round>/` URLs. The process that loaded the session registers its source;
when nothing is registered (answer served from the cache or DB filled by a worker), the source is decided from disk:
`tracinginsights` when `TRACINGINSIGHTS_DIR` is set, TracingInsights has the race (`available(year, round, "R")`) and FastF1's
cache (`backend/f1_cache/<year>/`, `/app/f1_cache` in the container) has no loaded session for that event; otherwise `fastf1`.
A FastF1 folder counts only when it holds `car_data.ff1pkl` (a failed load leaves a folder without it). Event match is by name,
ignoring case, spaces, punctuation and the date prefix of the folder name.

## Switch

| Variable | Meaning |
|---|---|
| `TRACINGINSIGHTS_DIR` | Folder holding `<year>/<Event>/<Session>/...`. Unset = feature off (plain FastF1). |
| `TRACINGINSIGHTS_MODE` | `fallback` (default: FastF1 first) or `prefer` (TracingInsights first, used for comparisons). |

Code: `backend/api/session/tracinginsights.py` (provider, `FallbackSession`, `wrap_get_session`), hooked in
`backend/api/session/runtime.py`; header from `backend/api/middleware_source.py`. Tests: `api/tests/test_tracinginsights.py`
(fixture: 2022 Abu Dhabi race, `api/tests/fixtures/tracinginsights/`). FastF1 cache entries are never faked.

## Source

Only github.com/TracingInsights (repos `2018` to `2026`, MIT/Apache) plus the small repos already in `~/f1-raw-data/repos`.
The tracinginsights.com download page is not used (its terms forbid bots). The GitHub recursive tree API returns HTTP 500 on
these repos, so events are pulled with a blobless sparse clone per event (`/tmp/ti_pull.sh` on the VM, radio mp3 excluded,
`.git` dropped), one season at a time, stopping when free disk drops below 25 GB.

Repo size (GitHub API): 2018 16.7 GB, 2019 18.4, 2020 16.9, 2021 21.0, 2022 18.0, 2023 18.5, 2024 19.0, 2025 15.2, 2026 5.3 (growing).
One event is about 430 to 630 MB of JSON (about 2,800 files, per-driver per-lap telemetry).

## Field mapping (TracingInsights -> FastF1 names)

Laps (`session_laptimes.json`): time LapTime, lap LapNumber, compound Compound, stint Stint, s1/s2/s3 Sector1-3Time,
life TyreLife, pos Position, status TrackStatus, pb IsPersonalBest, sesT Time, drv Driver, dNum DriverNumber,
pout/pin PitOutTime/PitInTime, s1T/s2T/s3T Sector1-3SessionTime, vi1/vi2/vfl/vst SpeedI1/I2/FL/ST, fresh FreshTyre, team Team,
lST LapStartTime, lSD LapStartDate, del Deleted, delR DeletedReason, ff1G FastF1Generated, iacc IsAccurate.
Telemetry (`<DRIVER>/<lap>_tel.json`): rpm RPM, speed Speed, gear nGear, throttle Throttle, brake Brake, drs DRS, distance Distance,
rel_distance RelativeDistance, x/y/z X/Y/Z; `time` is seconds from lap start (`SessionTime` = LapStartTime + Time).
Weather (`weather.json`): wT Time (s), wAT AirTemp, wH Humidity, wP Pressure, wR Rainfall, wTT TrackTemp, wWD WindDirection, wWS WindSpeed.
Race control (`rcm.json`): time, cat Category, msg Message, status, flag, scope, sector, dNum RacingNumber, lap.
Track status and total laps come from `session_info.json`; drivers/teams from `drivers.json`; corners from `corners.json`.
Round number -> event folder: chronological order of the non-testing events (or the FastF1 event name when FastF1 knows it).

## Known gaps

- No results table in the files: `results` is built from `drivers.json` plus each driver's last lap (Position, Laps). GridPosition,
  ClassifiedPosition, Time, Status and Points are empty.
- Mini sectors (`ms1-3`) and per-lap weather columns are not mapped.
- `Telemetry.add_distance` is a no-op (Distance is already in the files); `merge_channels` returns a copy.
- Weather has about one sample per minute, as in FastF1.

## Comparison with FastF1 (2022, both sources, run on the VM 2026-11-30)

Script compared `session.laps`, weather, race control and results from the FastF1 cache against the TracingInsights files.

| Session | Laps FF1 / TI | Drivers | Drivers with equal lap count | Best-lap difference (max) | Weather rows / mean air temp | Race control msgs | Winner |
|---|---|---|---|---|---|---|---|
| 2022 R1 Bahrain, Race | 1125 / 1125 | 20 / 20 | 20 | 0.000 s | 163 / 163, 23.62 / 23.62 | 60 / 60 | LEC / LEC |
| 2022 R1 Bahrain, Qualifying | 256 / 256 | 20 / 20 | 20 | 0.000 s | 78 / 78, 19.44 / 19.44 | 17 / 17 | LEC / LEC |
| 2022 R10 British, Race | 815 / 815 | 20 / 20 | 20 | 0.000 s | 203 / 203, 18.25 / 18.25 | 66 / 66 | SAI / SAI |

VER fastest lap: same time and lap number in all sessions (1:30.681 lap 13 in Bahrain, 1:32.354 lap 44 at Silverstone).
Telemetry of that lap: same top speed (322 and 307 km/h); TracingInsights has about twice the samples (705 vs 336; it merges car and
position streams) and a lap `Distance` 0.1 to 0.2 % longer (5347 vs 5336 m). Expect small differences in distance-based charts.

## Coverage on the VM (FastF1 cache vs TracingInsights)

FastF1 cache holds 2021 to 2026 (plus 2010 to 2017 partial); TracingInsights adds the gap seasons. Pulled so far: 2022 (all 22 races
+ pre-season test), 2021 (partial, not needed: FastF1 has it), 2020, 2019, 2018, and on 2026-11-30 2024 and 2026 (FastF1 cache lacks
car/position data for 2024 rounds 1-9 and most 2026 rounds; 2024 R8 track map now builds from TracingInsights). 25 GB free-disk floor.
