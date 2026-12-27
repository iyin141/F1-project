"""Race history for features and the baseline: a loader (DB -> plain race dicts) and `Counts`, the running
(successes, trials) tally per hierarchy level. Races are processed in (year, round) order and a race is added to
the tally only AFTER its own row is built, which is what makes the history leakage-free.

Race dict (what tests build by hand):
  year, round, circuit (slug or schedule location), ctype ('street'|'permanent'|'hybrid'|None), profile {numeric traits},
  total_laps, weather {...}, drivers {code: {team, grid}}, agg (labels.aggregate_labels output),
  events [{type, lap, end_lap}] (SC/VSC/red), incidents [{driver, lap}] (accident/collision retirements), lane [pit-lane seconds].
  Driver dict (v2): team, cid (lineage id), grid, number, finish (position), status, laps, outcome (finish|dnf|excluded).
"""
import logging
import statistics
from collections import defaultdict

from . import labels as L
from . import lineage as LN

RACE_TARGETS = L.TARGETS  # race and lap_window scopes
DRIVER_TARGETS = ["dnf_mechanical", "dnf_incident", "slow_stop", "unlucky_stop"]  # sc_vsc_red is not a driver trait
logger = logging.getLogger(__name__)
PRIOR_M = 8.0  # ponytail: one fixed shrinkage strength (pseudo-races) for every level; tune per level from the backtest
TEAM_ONLY = ("dnf_mechanical",)  # a car failure belongs to the car: team level only, never the driver (decision 4)
_FINISHED = ("finished", "lapped")
_EXCLUDED = ("disqualified", "excluded", "did not start", "did not qualify", "did not prequalify", "withdrew")


def race_key(r) -> tuple:
    return (r["year"], r["round"])


# ---- loading -----------------------------------------------------------------------------------------------

def _weather(rows) -> dict:
    def mean(k):
        v = [r[k] for r in rows if r.get(k) is not None]
        return sum(v) / len(v) if v else None
    return {"track_temp_c": mean("track_temp_c"), "air_temp_c": mean("air_temp_c"), "humidity_pct": mean("humidity_pct"),
            "wind_speed_ms": mean("wind_speed_ms"),
            "rain_frac": (sum(bool(r.get("rainfall")) for r in rows) / len(rows)) if rows else None}


def circuit_lookup():
    """CircuitIndex over the seed file and CircuitProfile rows."""
    from .circuits import load_index

    return load_index()


_WARNED = set()


def _warn_once(key, msg, *args):
    if key not in _WARNED:  # once per process: endpoints call this on every request
        _WARNED.add(key)
        logger.warning(msg, *args)


def driver_ids(results, rows) -> dict:
    """driver number -> 3-letter code. The results row's own `driver_code` (stored by chaos_backfill from Jolpica) wins;
    pit-stop / position rows fill the rest. Without either a driver is keyed `#<number>`, which splits their history:
    exactly the lap-1 crash victims, who have no pit stop. tests/test_identity.py fails on that."""
    ids = {}
    for r in rows:
        if r.get("driver_number") is not None and r.get("driver_code"):
            ids[r["driver_number"]] = r["driver_code"]
    for r in results:
        if r.get("driver_number") is not None and r.get("driver_code"):
            ids[r["driver_number"]] = r["driver_code"]
    return ids


def outcome_of(r) -> str:
    """'finish' (ranked), 'dnf' (retired, classified or not), 'excluded' (DSQ, DNS: left out of ranking and scoring)."""
    s = str(r.get("status") or "").strip().lower()
    if s in _FINISHED or s.startswith("+"):
        return "finish"
    if s in _EXCLUDED:
        return "excluded"
    if s in ("", "unknown", "nan") and not r.get("retirement_cause"):
        return "finish" if r.get("position") else "excluded"
    return "dnf"


def race_meta(year, rnd, lookup, schedule=None) -> dict:
    """Circuit identity and traits for a race from the stored schedule (works for a race with no results yet).
    `circuit_matched` is False when the schedule has no such round or no seed circuit matches; both are logged loudly.
    `schedule` is the year's list of races when the caller already has it."""
    from api.models import SeasonSchedule

    if schedule is None:
        sched = SeasonSchedule.objects.filter(year=year).first()
        schedule = sched.payload.get("races", []) if sched else []
    race = next((r for r in schedule if r.get("round") == rnd), {})
    loc, name = race.get("location") or "", race.get("name") or ""
    p, how = lookup.match(loc, name)
    if p is None:
        why = "no schedule row" if not race else f"location={loc!r} name={name!r}"
        _warn_once((year, rnd, loc, name), "[chaos] UNMATCHED CIRCUIT %s R%s (%s): circuit features will be empty; add an alias to "
                   "api/chaos/data/circuits.yaml (or store the %s schedule)", year, rnd, why, year)
    prof = {k: p.get(k) for k in ("length_m", "corners", "wall_proximity", "overtaking_index", "elevation_range_m")} if p else {}
    return {"year": year, "round": rnd, "location": loc, "circuit": p["slug"] if p else (loc or name or "unknown"),
            "ctype": p.get("circuit_type") if p else None, "profile": prof, "circuit_matched": p is not None,
            "event_name": name}


def load_races(up_to=None) -> list[dict]:
    """Every race with a stored result, ordered. `up_to` = (year, round) inclusive bound. Tables are read in one query
    each: endpoints call this on a cache miss, and five queries per race took seconds."""
    from api.models import PitStopData, PositionData, RaceResultData, SeasonSchedule, WeatherData

    from .models import RaceEventLabel
    from .tasks import _rows

    lookup, out, smap = circuit_lookup(), [], L.load_status_map()
    bound = {"year__lte": up_to[0]} if up_to else {}

    def payload_rows(model):
        return {(y, n): list((p or {}).get("data", [])) for y, n, p in
                model.objects.filter(session="R", **bound).values_list("year", "round_number", "payload")}

    all_stops, all_weather, labels = payload_rows(PitStopData), payload_rows(WeatherData), defaultdict(list)
    for e in RaceEventLabel.objects.filter(**bound).values("year", "round_number", "type", "driver", "lap", "end_lap"):
        labels[(e.pop("year"), e.pop("round_number"))].append(e)
    schedules = {s.year: s.payload.get("races", []) for s in SeasonSchedule.objects.filter(**bound)}
    for rr in RaceResultData.objects.filter(session="R", **bound).order_by("year", "round_number"):
        y, n = rr.year, rr.round_number
        if up_to and (y, n) > up_to:
            break
        results = list((rr.payload or {}).get("results", []))
        if not results:
            continue
        stops = all_stops.get((y, n), [])
        coded = all(r.get("driver_code") for r in results)  # a result row's own code wins, so positions add nothing
        ids = driver_ids(results, stops if coded else stops + _rows(PositionData, y, n))
        drivers = {}
        for r in results:
            code = ids.get(r.get("driver_number"), f"#{r.get('driver_number')}")
            drivers[code] = {"team": r.get("team") or "", "cid": LN.constructor_id(r.get("team")), "grid": r.get("grid_position"),
                             "number": r.get("driver_number"), "finish": r.get("position"), "status": r.get("status"),
                             "laps": r.get("laps"), "outcome": outcome_of(r)}
        total = max((r.get("laps") or 0 for r in results), default=0)
        evs = labels.get((y, n), [])
        out.append({**race_meta(y, n, lookup, schedules.get(y, [])), "total_laps": total, "drivers": drivers, "stage": "post_race",
                    "grid_source": "race_result", "entry_source": "race_result",
                    "weather": _weather(all_weather.get((y, n), [])),
                    "agg": L.aggregate_labels(evs, total, list(drivers)),
                    "events": [e for e in evs if e["type"] in L.NEUTRAL],
                    "incidents": [{"driver": e["driver"], "lap": e["lap"]} for e in evs
                                  if e["type"].startswith("dnf_") and L.target_of(e["type"], smap) == "dnf_incident"],
                    "lane": [s["stop_duration_seconds"] for s in stops if s.get("stop_duration_seconds")]})
    return out


# ---- running tally -----------------------------------------------------------------------------------------

def strata(window: int) -> str:
    return "first" if window == 1 else "rest"


class Counts:
    """(k successes, n trials) per (scope, target, level, name)."""

    def __init__(self, m=PRIOR_M):
        self.m = m
        self.c = defaultdict(lambda: [0, 0])
        self.lanes = defaultdict(list)  # circuit / "" -> pit-lane seconds seen so far
        self.laps = defaultdict(list)   # circuit / "" -> race lengths (laps) seen so far
        self.rain = defaultdict(lambda: [0, 0])  # circuit / "" -> (races with rain, races with weather)
        self.races = 0

    def _add(self, scope, t, lvl, name, k, n=1):
        cell = self.c[(scope, t, lvl, name)]
        cell[0] += k
        cell[1] += n

    def update(self, race):
        """Add one finished race. Call only after that race's own features are built."""
        self.races += 1
        circ, ct, agg = race["circuit"], race["ctype"], race["agg"]
        for t in RACE_TARGETS:
            for lvl, name in (("g", ""), ("t", ct), ("c", circ)):
                if lvl != "t" or ct:
                    self._add("race", t, lvl, name, int(agg["race"][t] > 0))
            for w in agg["windows"]:
                s = strata(w["window"])
                for lvl, name in (("g", ""), ("t", ct), ("c", circ)):
                    if lvl != "t" or ct:
                        self._add("win", t, lvl, f"{s}|{name}", int(w[t] > 0))
        for code, d in race["drivers"].items():
            for t in DRIVER_TARGETS:
                k = int(agg["drivers"].get(code, {}).get(t, 0) > 0)
                for lvl, name in drv_chain(code, d["team"], t, race["year"]):
                    self._add("drv", t, lvl, name, k)
        self.lanes[circ] += race["lane"]
        self.lanes[""] += race["lane"]
        if race.get("total_laps"):
            self.laps[circ].append(race["total_laps"])
            self.laps[""].append(race["total_laps"])
        rf = (race.get("weather") or {}).get("rain_frac")
        if rf is not None:  # read only AFTER the race: a past race's rain is history, this race's is a leak
            for key in (circ, ""):
                self.rain[key][0] += int(rf > 0)
                self.rain[key][1] += 1

    def rate(self, scope, t, chain, m=None):
        """Hierarchical Beta-Binomial. chain = [(level, name), ...] broad -> specific; the first must be ('g', '').
        Posterior of each level is its own Beta prior (parent posterior mean x strength m) updated with its counts,
        so a level with few trials stays near its parent. Returns (mean, a, b, n_trials_at_last_level)."""
        m = self.m if m is None else m
        k, n = self.c.get((scope, t) + chain[0], (0, 0))
        a, b = 1 + k, 1 + n - k  # uniform prior at the root
        last = n
        for lvl in chain[1:]:
            k, n = self.c.get((scope, t, lvl[0], lvl[1]), (0, 0))
            p = a / (a + b)
            a, b = m * p + k, m * (1 - p) + n - k
            last = n
        return a / (a + b), a, b, last

    def scheduled_laps(self, circ):
        """Race length to expect, from earlier races only: the circuit's median, else the field median. The laps a race
        actually ran (max laps in its results) give away a red-flag or rain-shortened race, so they are never a feature."""
        v = self.laps.get(circ) or self.laps.get("")
        return int(statistics.median(v)) if v else None

    def rain_rate(self, circ, m=4.0):
        """Share of earlier races here with rain, shrunk toward the field share (replaces race-day weather means)."""
        kg, ng = self.rain.get("", (0, 0))
        g = (kg + 1) / (ng + 2)
        k, n = self.rain.get(circ, (0, 0))
        return (k + m * g) / (n + m)

    def lane_rel(self, circ):
        """Circuit median pit-lane time over the global median, from earlier races only (None until both exist)."""
        c, g = self.lanes.get(circ), self.lanes.get("")
        return statistics.median(c) / statistics.median(g) if c and g else None


def race_chain(race):
    return [("g", "")] + ([("t", race["ctype"])] if race["ctype"] else []) + [("c", race["circuit"])]


def win_chain(race, window):
    s = strata(window)
    return [("g", f"{s}|")] + ([("t", f"{s}|{race['ctype']}")] if race["ctype"] else []) + [("c", f"{s}|{race['circuit']}")]


def drv_chain(code, team, target="", year=0):
    """Driver-scope chain. Teams are keyed by stable constructor id (lineage), so renamed teams keep their history.
    Mechanical failures stop at the team (split at 2026 for a new power unit); the other targets go down to the driver."""
    if target in TEAM_ONLY:
        return [("g", ""), ("team", LN.mech_key(team, year))]
    return [("g", ""), ("team", LN.constructor_id(team)), ("d", code)]


def qualifying_field(year, rnd, hist) -> dict:
    """{code: driver dict} from stored qualifying results, grid = qualifying position (grid penalties are not applied:
    say so wherever the grid is shown). {} when qualifying is not stored yet. Codes come from the driver numbers seen in
    earlier races (latest wins)."""
    from api.models import QualifyingResultData

    q = QualifyingResultData.objects.filter(year=year, round_number=rnd).first()
    rows = ((q.payload or {}).get("results") or (q.payload or {}).get("data") or []) if q else []
    num2code = {}
    for r in hist:
        for code, d in r["drivers"].items():
            if d.get("number") is not None and not code.startswith("#"):
                num2code[d["number"]] = code
    out = {}
    for i, r in enumerate(sorted(rows, key=lambda r: r.get("position") or 99)):
        num = r.get("driver_number")
        code = r.get("driver_code") or num2code.get(num, f"#{num}")
        out[code] = {"team": r.get("team") or "", "cid": LN.constructor_id(r.get("team")), "grid": r.get("position") or i + 1,
                     "number": num, "finish": None, "status": None, "laps": None, "outcome": None}
    return out


def target_race(year, rnd):
    """(history, target) for predicting one race. history = stored races strictly before it. target = the race itself if
    it has a result, else a stub built from the schedule.

    The stub never borrows a grid: after qualifying it takes the field and grid from stored qualifying
    (stage post_qualifying); before that the field is the previous race's entry list with grid None (stage
    pre_qualifying), and anything that needs a grid (the simulator) waits. Copying the last race's grid was a leak."""
    key = (year, rnd)
    races = load_races(up_to=key)
    hist = [r for r in races if race_key(r) < key]
    if not hist:
        return [], None
    now = next((r for r in races if race_key(r) == key), None)
    if now:
        return hist, now
    meta = race_meta(year, rnd, circuit_lookup())
    laps = sorted(r["total_laps"] for r in hist)
    total = laps[len(laps) // 2]
    field = qualifying_field(year, rnd, hist)
    if field:
        drivers, stage, grid_src, entry_src = field, "post_qualifying", "qualifying", "qualifying"
    else:
        drivers = {c: {**d, "grid": None, "finish": None, "status": None, "laps": None, "outcome": None}
                   for c, d in hist[-1]["drivers"].items()}
        stage, grid_src, entry_src = "pre_qualifying", "none", "previous_race"
    return hist, {**meta, "total_laps": total, "drivers": drivers, "weather": {}, "events": [], "incidents": [], "lane": [],
                  "stage": stage, "grid_source": grid_src, "entry_source": entry_src,
                  "agg": L.aggregate_labels([], total, list(drivers))}


def outcome(race, scope, entity, target) -> int:
    """1 if the target happened for this entity in this (finished) race."""
    agg = race["agg"]
    if scope == "race":
        return int(agg["race"][target] > 0)
    if scope == "driver":
        return int(agg["drivers"].get(entity, {}).get(target, 0) > 0)
    return int(agg["windows"][int(entity[1:]) - 1][target] > 0) if int(entity[1:]) <= len(agg["windows"]) else 0
