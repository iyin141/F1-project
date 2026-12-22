"""Fill the chaos data set for every finished race of the given seasons, then rebuild labels, features and predictions.

  python manage.py chaos_backfill --years 2018-2026 [--skip-ingest] [--skip-predict] [--codes-only] [--simulate]

Safe to rerun: a race whose pit stops already carry durations and whose results already have causes is not reloaded.
Retirement causes: FastF1 only says "Retired" from 2023 on, so the cause is read from Jolpica (to 2022) or the
race classification table on Wikipedia (2023 on, CC BY-SA) and stored as results[i]["retirement_cause"].
Driver codes (2026-12-22 rebuild): Jolpica's three-letter code is stored as results[i]["driver_code"], so a driver with
no pit stop or position row (a lap-1 crash) is no longer keyed "#<number>". --codes-only does just that pass.
"""
import io
import json
import time
import urllib.parse
import urllib.request
from datetime import date

import pandas as pd
from django.core.management.base import BaseCommand
from fastf1.exceptions import RateLimitExceededError

from api.management.commands import populate_schedule
from api.models import IncidentData, PitStopData, RaceResultData, SeasonSchedule, TrackStatusData, WeatherData
from api.results.services.race import get_race_session_results
from api.services import store
from api.services.fastf1_runtime import fastf1
from api.services.unified_service import (IncidentExtractor, PitStopExtractor, PositionExtractor,
                                          TrackStatusExtractor, WeatherExtractor)

EXTRACT = [(PitStopExtractor, store.store_pit_stop_data), (TrackStatusExtractor, store.store_track_status_data),
           (IncidentExtractor, store.store_incident_data), (PositionExtractor, store.store_position_data),
           (WeatherExtractor, store.store_weather_data)]
UA = {"User-Agent": "f1-chaos-data/1.0"}


def _get(url):
    for wait in (5, 30, 0):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return json.load(r)
        except Exception:  # noqa: BLE001
            if not wait:
                raise
            time.sleep(wait)


def jolpica_results(year, rnd):
    """{car number: Jolpica result row}."""
    races = _get(f"https://api.jolpi.ca/ergast/f1/{year}/{rnd}/results.json?limit=40")["MRData"]["RaceTable"]["Races"]
    return {int(r["number"]): r for r in (races[0]["Results"] if races else []) if r.get("number", "").isdigit()}


def jolpica_rows(jolpica):
    """Result rows built from Jolpica alone, for the rare session FastF1 returns without car numbers (2018 R1)."""
    return [{"position": int(j["position"]), "driver_number": n, "driver_code": (j.get("Driver") or {}).get("code"),
             "grid_position": int(j["grid"]), "points": int(float(j["points"])),
             "driver_name": f"{j['Driver']['givenName']} {j['Driver']['familyName']}", "team": j["Constructor"]["name"],
             "status": j["status"], "laps": int(j["laps"]), "gap": None, "fastest_lap": None, "fastest_lap_of_race": False}
            for n, j in jolpica.items()]


def fill_results(results, jolpica):
    """FastF1 without Ergast leaves status (and sometimes position / grid) as NaN for many races."""
    for r in results:
        j = jolpica.get(r.get("driver_number"), {})
        if not r.get("driver_code") and (j.get("Driver") or {}).get("code"):
            r["driver_code"] = j["Driver"]["code"]
        if not isinstance(r.get("status"), str) or not r["status"].strip():
            r["status"] = j.get("status") or "Unknown"
        for key, src in (("position", "position"), ("grid_position", "grid"), ("points", "points")):
            if r.get(key) in (None, 0) and j.get(src):
                r[key] = int(float(j[src]))
        for key, val in list(r.items()):
            if isinstance(val, float) and val != val:  # NaN is not valid JSON
                r[key] = None
    return sorted(results, key=lambda r: r.get("position") or 99)


def wikipedia_causes(year, event_name):
    q = urllib.parse.urlencode({"action": "parse", "page": f"{year} {event_name}", "prop": "text",
                                "format": "json", "formatversion": 2, "redirects": 1})
    html = _get("https://en.wikipedia.org/w/api.php?" + q)["parse"]["text"]
    best, best_laps = {}, -1
    for t in pd.read_html(io.StringIO(html)):
        t.columns = [str(c[-1] if isinstance(c, tuple) else c).split("[")[0].strip() for c in t.columns]
        cols = {c.lower().replace(" ", ""): c for c in t.columns}
        no, tr, laps = cols.get("no."), cols.get("time/retired"), cols.get("laps")
        if not (no and tr and laps):
            continue
        most = pd.to_numeric(t[laps], errors="coerce").max()
        if most > best_laps:  # the Grand Prix table, not the sprint one on the same page
            best_laps = most
            best = {int(n): str(v).split("[")[0].strip() for n, v in zip(pd.to_numeric(t[no], errors="coerce"), t[tr])
                    if pd.notna(n)}
    return best


def _retired(status):
    s = str(status or "").strip().lower()
    return not (s in ("finished", "lapped", "disqualified", "did not start", "did not qualify") or s.startswith("+"))


def add_causes(row, event_name):
    """Store a cause on every retired driver. Returns the number of drivers still without one."""
    results = row.payload.get("results", [])
    todo = [r for r in results if _retired(r.get("status")) and not r.get("retirement_cause")]
    if not todo:
        return 0
    causes = ({n: j.get("status") for n, j in jolpica_results(row.year, row.round_number).items()} if row.year <= 2022
              else wikipedia_causes(row.year, event_name))
    for r in todo:
        c = causes.get(r.get("driver_number"), "")
        if c and not any(ch.isdigit() for ch in c) and c.lower() not in ("nan", "retired", "dnf"):
            r["retirement_cause"] = c
    row.save()
    return sum(not r.get("retirement_cause") for r in todo)


def add_codes(row) -> int:
    """Store Jolpica's driver code on every result row that lacks one. Returns rows still without a code."""
    results = row.payload.get("results", [])
    if all(r.get("driver_code") for r in results):
        return 0
    jol = jolpica_results(row.year, row.round_number)
    for r in results:
        code = (jol.get(r.get("driver_number"), {}).get("Driver") or {}).get("code")
        if code and not r.get("driver_code"):
            r["driver_code"] = code
    row.save()
    return sum(not r.get("driver_code") for r in results)


def _complete(year, rnd):
    pit = PitStopData.objects.filter(year=year, round_number=rnd, session="R").first()
    rows = (pit.payload or {}).get("data", []) if pit else []
    return (any(r.get("stop_duration_seconds") for r in rows)
            and TrackStatusData.objects.filter(year=year, round_number=rnd, session="R").exists())


def ingest(year, rnd):
    res = RaceResultData.objects.filter(year=year, round_number=rnd, session="R").first()
    has_results = bool(res and any(r.get("driver_number") for r in res.payload.get("results", [])))
    if has_results and _complete(year, rnd):
        return
    session = fastf1.get_session(year, rnd, "R")
    session.load(laps=True, telemetry=False, weather=True, messages=True)
    if not has_results:
        results = get_race_session_results(session)
        if not results:
            raise ValueError("no results")
        jolpica = jolpica_results(year, rnd)
        if not any(r.get("driver_number") for r in results):
            results = jolpica_rows(jolpica)
        results = fill_results(results, jolpica)
        done = session.laps.groupby("DriverNumber")["LapNumber"].max()
        for r in results:
            r["laps"] = r["laps"] or int(done.get(str(r["driver_number"]), 0))
        store.store_race_results(year, rnd, "R", results)
    for cls, save in EXTRACT:
        try:
            rows = cls(session=session, year=year, round_number=rnd, session_type="R").extract().get("data", [])
            if rows:
                save(year, rnd, "R", rows)
        except Exception as exc:  # noqa: BLE001
            print(f"  {year} R{rnd} {cls.__name__}: {exc}", flush=True)


def ti_fallback(year, rnd, event_name):
    """Race control and weather from TracingInsights (MIT) for races the F1 archive refuses to serve."""
    done = []
    for model, name, save in ((IncidentData, "rcm", store.store_incident_data), (WeatherData, "weather", store.store_weather_data)):
        old = model.objects.filter(year=year, round_number=rnd, session="R").first()
        if old and old.payload.get("data"):
            continue
        d = _get(f"https://raw.githubusercontent.com/TracingInsights/{year}/main/{urllib.parse.quote(event_name)}/Race/{name}.json")
        cols = [dict(zip(d, vals)) for vals in zip(*d.values())]
        clean = lambda v: None if v in ("None", "nan", "") else v  # noqa: E731
        if name == "rcm":
            rows = [{"lap_number": int(m["lap"]) if clean(m["lap"]) is not None else None,
                     "message_type": str(clean(m["flag"]) or "UNKNOWN").replace(" ", "_"), "flag": clean(m["flag"]) or "UNKNOWN",
                     "scope": clean(m["scope"]), "sector": int(m["sector"]) if clean(m["sector"]) is not None else None,
                     "drivers_involved": [str(m["dNum"])] if clean(m["dNum"]) else [], "message_text": m["msg"] or "",
                     "timestamp_seconds": None, "impact_on_race": "unknown"} for m in cols]
        else:
            rows = [{"lap_number": None, "driver_code": None, "track_temp_c": clean(w["wTT"]), "air_temp_c": clean(w["wAT"]),
                     "humidity_pct": clean(w["wH"]), "wind_speed_ms": clean(w["wWS"]),
                     "wind_direction_deg": clean(w["wWD"]), "rainfall": bool(clean(w["wR"]))} for w in cols]
        save(year, rnd, "R", rows)
        done.append(f"{name}:{len(rows)}")
    return done


def finished_races(year):
    if not SeasonSchedule.objects.filter(year=year).exists():
        populate_schedule.run(year)
    sched = SeasonSchedule.objects.filter(year=year).first()
    today = date.today().isoformat()
    return [r for r in (sched.payload.get("races", []) if sched else []) if r.get("round") and str(r.get("date"))[:10] < today]


class Command(BaseCommand):
    help = "Backfill race data, retirement causes, chaos labels, features and predictions."

    def add_arguments(self, p):
        p.add_argument("--years", default="2018-2026")
        p.add_argument("--skip-ingest", action="store_true")
        p.add_argument("--skip-predict", action="store_true")
        p.add_argument("--codes-only", action="store_true", help="only store Jolpica driver codes on stored results, then relabel")
        p.add_argument("--simulate", action="store_true", help="also store a post-race simulator run per race (slow: seconds per race)")

    def handle(self, *a, **o):
        from api.chaos import tasks as T

        lo, _, hi = o["years"].partition("-")
        races = [(y, r) for y in range(int(lo), int(hi or lo) + 1) for r in finished_races(y)]
        say = lambda m: print(m, flush=True)  # noqa: E731
        for y, race in (races if o["codes_only"] else []):
            row = RaceResultData.objects.filter(year=y, round_number=race["round"], session="R").first()
            try:
                say(f"codes {y} R{race['round']}: {'no results' if row is None else str(add_codes(row)) + ' still missing'}")
            except Exception as exc:  # noqa: BLE001
                say(f"codes {y} R{race['round']} FAILED: {exc}")
        for y, race in ([] if o["skip_ingest"] or o["codes_only"] else races):
            rnd = race["round"]
            try:
                while True:
                    try:
                        ingest(y, rnd)
                        break
                    except RateLimitExceededError:  # FastF1 allows 500 calls an hour
                        say(f"ingest {y} R{rnd} rate limited, waiting 10 min")
                        time.sleep(600)
                row = RaceResultData.objects.filter(year=y, round_number=rnd, session="R").first()
                missing = add_causes(row, race["name"]) if row else "no results"
                if row:
                    add_codes(row)
                try:
                    ti_fallback(y, rnd, race["name"])
                except Exception as exc:  # noqa: BLE001
                    say(f"  {y} R{rnd} TracingInsights fallback: {exc}")
                say(f"ingest {y} R{rnd} ok, retirements without cause: {missing}")
            except Exception as exc:  # noqa: BLE001
                say(f"ingest {y} R{rnd} FAILED: {type(exc).__name__}: {exc}")
        unmapped = set()
        for y, race in races:
            unmapped.update(T.build_labels(y, race["round"]).get("unmapped_statuses", []))
        say(f"labels done. unmapped causes: {sorted(unmapped)}")
        say(f"features: {T.build_features()}")
        if o["skip_predict"]:
            return
        for y, race in races:
            say(f"baseline {y} R{race['round']}: {T.run_baseline(y, race['round'])['status']}")
        if o["simulate"]:
            for y, race in races:
                say(f"simulation {y} R{race['round']}: {T.run_simulation(y, race['round'])['status']}")
