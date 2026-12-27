"""Hourly refresh of the current season.

Results and standings are read DB-first and were never refreshed once stored, so new races and corrected standings
did not appear. This task re-pulls the schedule and both standings tables, fills finished races whose stored
results are missing or incomplete (FastF1 without the F1 live-timing login has no points, grid or status) from
Jolpica, and drops that season's Redis entries so the next request reads the new rows.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta

import requests
from celery import shared_task
from django.core.cache import caches
from django.utils import timezone

logger = logging.getLogger(__name__)

RACE_DONE_AFTER = timedelta(hours=3)  # race start + 3 h: classified results are published by then
JOLPICA_RESULTS_URL = "https://api.jolpi.ca/ergast/f1/{year}/{round}/results.json?limit=40"
HEADERS = {"User-Agent": "f1-project/1.0 (Django backend)", "Accept": "application/json"}
DRIVER_PAUSE_S = 3  # between drivers in refresh_driver_pages: Jolpica answers 429 to sustained bursts
BAD_STATUS = {"", "nan", "none", "unknown"}


def results_incomplete(rows) -> bool:
    if not rows:
        return True
    if all((r.get("points") or 0) == 0 for r in rows):
        return True
    return any(str(r.get("status") or "").strip().lower() in BAD_STATUS for r in rows)


def _to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def jolpica_rows(race: dict) -> list[dict]:
    """Map one Jolpica/Ergast race to the stored race-result row format."""
    rows = []
    results = race.get("Results", [])
    leader_laps = _to_int(results[0].get("laps")) if results else None
    for r in results:
        d = r.get("Driver", {})
        fl = r.get("FastestLap") or {}
        pos = _to_int(r.get("position"))
        laps = _to_int(r.get("laps")) or 0
        down = (leader_laps or 0) - laps
        status = r.get("status") or ""
        lapped = status == "Lapped" or status.startswith("+")
        # Jolpica gives lapped cars a time that is not a gap to the leader; show laps down instead.
        gap = ("LEADER" if pos == 1 else f"+{down} Lap{'s' if down > 1 else ''}" if lapped and down > 0
               else ((r.get("Time") or {}).get("time") or status))
        rows.append({
            "position": pos,
            "driver_number": _to_int(r.get("number")),
            "driver_name": f"{d.get('givenName', '')} {d.get('familyName', '')}".strip(),
            "team": (r.get("Constructor") or {}).get("name", "Unknown"),
            "points": _to_int(r.get("points")) or 0,
            "status": r.get("status") or "Unknown",
            "grid_position": _to_int(r.get("grid")),
            "laps": laps,
            "gap": gap,
            "fastest_lap": (fl.get("Time") or {}).get("time"),
            "fastest_lap_of_race": str(fl.get("rank")) == "1",
        })
    return rows


def jolpica_qualifying_rows(race: dict) -> list[dict]:
    """Map one Jolpica/Ergast qualifying table to the stored qualifying row format."""
    rows = []
    for r in race.get("QualifyingResults", []):
        d = r.get("Driver", {})
        rows.append({
            "position": _to_int(r.get("position")),
            "driver_number": _to_int(r.get("number")),
            "driver_name": f"{d.get('givenName', '')} {d.get('familyName', '')}".strip(),
            "team": (r.get("Constructor") or {}).get("name", "Unknown"),
            "q1_time": r.get("Q1") or None,
            "q2_time": r.get("Q2") or None,
            "q3_time": r.get("Q3") or None,
        })
    return rows


def fetch_jolpica_race(year: int, round_number: int, race_date: str | None, kind: str = "results"):
    """Jolpica race for (year, round), or None. kind is "results" or "qualifying". The date must match within a
    day, so a schedule that numbers rounds differently can never attach another race's results."""
    url = JOLPICA_RESULTS_URL.format(year=year, round=round_number).replace("/results.json", f"/{kind}.json")
    resp = requests.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    races = resp.json().get("MRData", {}).get("RaceTable", {}).get("Races", [])
    table = "Results" if kind == "results" else "QualifyingResults"
    if not races or not races[0].get(table):
        return None
    if race_date:
        gap = abs((date.fromisoformat(races[0]["date"]) - date.fromisoformat(race_date[:10])).days)
        if gap > 1:
            logger.warning("event=refresh_round_mismatch year=%s round=%s ours=%s jolpica=%s",
                           year, round_number, race_date, races[0]["date"])
            return None
    return races[0]


def clear_year_cache(year: int) -> int:
    cache = caches["default"]
    try:
        return cache.delete_pattern(f"*:{int(year)}:*") or 0
    except Exception as exc:  # noqa: BLE001  (non-redis backends in tests)
        logger.warning("event=refresh_cache_clear_failed error=%s", exc)
        return 0


def last_race_done(year: int, now: datetime) -> datetime | None:
    """When the results of the latest finished race of `year` were due, or None before the first race."""
    from api.models import SeasonSchedule

    sched = SeasonSchedule.objects.filter(year=year).first()
    starts = [r.get("session5_date_utc") for r in (sched.payload.get("races", []) if sched else [])]
    done = [datetime.fromisoformat(s.replace("Z", "+00:00")) + RACE_DONE_AFTER for s in starts if s]
    return max((d for d in done if d <= now), default=None)


def stale_driver_pages(year: int, now: datetime) -> tuple[list[str], list[str]]:
    """(season codes, career codes) whose stored rows predate the latest race. For a day after a race a row is renewed
    every 12 h, not once, because Jolpica can publish late and stewards change results."""
    from api.models import DriverCareer, DriverSeasonBreakdown, F1Driver

    done = last_race_done(year, now)
    if done is None:
        return [], []
    cutoff = min(now - timedelta(hours=12), done + timedelta(hours=24))
    rows = DriverSeasonBreakdown.objects.filter(year=year)
    codes = set(rows.values_list("driver_code", flat=True))
    codes |= {c for c, seasons in F1Driver.objects.values_list("code", "seasons") if c and year in (seasons or [])}
    return (sorted(rows.filter(updated_at__lt=cutoff).values_list("driver_code", flat=True)),
            sorted(DriverCareer.objects.filter(driver_code__in=codes, updated_at__lt=cutoff).values_list("driver_code", flat=True)))


def refresh_season(year: int, now: datetime | None = None) -> dict:
    from api.management.commands import populate_constructor_standings, populate_schedule, populate_standings
    from api.models import QualifyingResultData, RaceResultData, SeasonSchedule
    from api.services.store import store_qualifying_results, store_race_results

    now = now or timezone.now()
    report: dict = {"year": year, "results_filled": [], "qualifying_filled": []}
    for name, fn in (("schedule", populate_schedule.run), ("driver_standings", populate_standings.run),
                     ("constructor_standings", populate_constructor_standings.run)):
        try:
            report[name] = fn(year, force=True)
        except Exception as exc:  # noqa: BLE001  one source down must not stop the others
            report[name] = f"failed: {exc}"
            logger.warning("event=refresh_failed part=%s year=%s error=%s", name, year, exc)

    sched = SeasonSchedule.objects.filter(year=year).first()
    for race in (sched.payload.get("races", []) if sched else []):
        start = race.get("session5_date_utc")
        rnd = race.get("round")
        if not start or not rnd:
            continue
        if datetime.fromisoformat(start.replace("Z", "+00:00")) + RACE_DONE_AFTER > now:
            continue
        rec = RaceResultData.objects.filter(year=year, round_number=rnd, session="R").first()
        rows = (rec.payload or {}).get("data") if rec else None
        qrec = QualifyingResultData.objects.filter(year=year, round_number=rnd).first()
        qrows = (qrec.payload or {}).get("data") if qrec else None
        try:
            if results_incomplete(rows):
                jr = fetch_jolpica_race(year, int(rnd), race.get("date"))
                if jr:
                    store_race_results(year, int(rnd), "R", jolpica_rows(jr))
                    report["results_filled"].append(int(rnd))
            if not qrows:
                jq = fetch_jolpica_race(year, int(rnd), race.get("date"), kind="qualifying")
                if jq:
                    store_qualifying_results(year, int(rnd), jolpica_qualifying_rows(jq))
                    report["qualifying_filled"].append(int(rnd))
        except Exception as exc:  # noqa: BLE001
            logger.warning("event=refresh_results_failed year=%s round=%s error=%s", year, rnd, exc)

    seasons, careers = stale_driver_pages(year, now)
    report["driver_pages_stale"] = len(seasons) + len(careers)
    if seasons or careers:
        refresh_driver_pages.delay(year)
    report["cache_keys_cleared"] = clear_year_cache(year)
    logger.info("event=refresh_current_season %s", report)
    return report


@shared_task(name="api.tasks.refresh_driver_pages", max_retries=0, queue="tier5_pagination")
def refresh_driver_pages(year: int) -> dict:
    """Renew stale driver season and career rows one after another (about 10 Jolpica requests per driver; its limit is
    500 an hour). The old rows stay served until replaced, and a failed driver stays stale for the next hourly run."""
    from api.drivers.services.champions_sync_service import ChampionsSyncService
    from api.workers.tier1_instant.populate_driver_career import populate_driver_career
    from api.workers.tier1_instant.populate_driver_season import populate_driver_season

    seasons, careers = stale_driver_pages(year, timezone.now())
    if careers:
        ChampionsSyncService().sync_year_champion(year)
    failed = []

    def done(rate_limited=False):
        report = {"year": year, "seasons": len(seasons), "careers": len(careers), "failed": failed, "rate_limited": rate_limited}
        logger.info("event=refresh_driver_pages %s", report)
        return report

    for fn, key, codes, extra in ((populate_driver_season, "driver_season", seasons, (year,)),
                                  (populate_driver_career, "driver_career", careers, ())):
        for code in codes:
            try:
                fn(":".join(map(str, (key, code, *extra))), code, *extra)
            except Exception as exc:  # noqa: BLE001  one driver failing must not stop the others
                failed.append(f"{key}:{code}")
                logger.warning("event=refresh_driver_failed key=%s code=%s error=%s", key, code, exc)
                if getattr(getattr(exc, "response", None), "status_code", None) == 429:
                    return done(rate_limited=True)  # the next hourly run carries on with the rows still stale
            time.sleep(DRIVER_PAUSE_S)
    return done()


@shared_task(name="api.tasks.refresh_current_season", max_retries=0, queue="tier1_instant")
def refresh_current_season(year: int | None = None) -> dict:
    return refresh_season(int(year or timezone.now().year))
