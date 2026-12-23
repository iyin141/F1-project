"""Check every stored Chaos Point output for the faults the 2026-12-23 live test found, and a few more.

  python manage.py chaos_audit [--years 2023-2026] [--json out.json]

Read-only. Builds the race and drivers payloads in-process (no HTTP, no cache) for every race that has a baseline run
and checks:
  * runs stored for a round that is not in the stored schedule (v2.0 built 2026 R24, which does not exist)
  * driver predictions keyed "#<number>" (baseline runs built before driver codes were stored)
  * drivers with no position block although a simulator run exists for the race
  * payload_version 2, a known forecast stage, a validation block
  * Chaos Point: value inside its own band, and its sign agreeing with the percentile (above typical <=> above 50)
  * each driver's position distribution summing to 1
  * finished races in the scored seasons with no simulator run (warning)
Exits with an error when anything fails, so it can gate a deploy.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from api.chaos import service as S
from api.chaos.models import ChaosPrediction, ModelRun
from api.models import RaceResultData

STAGES = {"pre_qualifying", "post_qualifying", "post_race"}


def _years(text):
    if not text:
        return None
    if "-" in text:
        lo, hi = (int(x) for x in text.split("-"))
        return set(range(lo, hi + 1))
    return {int(x) for x in text.split(",") if x}


def _key(race_key):
    try:
        y, r = race_key.split("-")
        return int(y), int(r)
    except ValueError:
        return None


def audit(years=None) -> dict:
    fails, warns, checked = [], [], 0
    keyed = {}
    for run in ModelRun.objects.exclude(model__in=("backtest", "chaos_rolling")):
        k = _key(run.race_key)
        if k is None or (years and k[0] not in years):
            continue
        keyed.setdefault(k, []).append(run)
        if not S.in_schedule(*k):
            fails.append({"race": run.race_key, "check": "round_not_in_schedule", "detail": f"{run.model} run {run.id}"})
    finished = set(RaceResultData.objects.filter(session="R").values_list("year", "round_number"))
    for (y, r), runs in sorted(keyed.items()):
        rk = f"{y}-{r:02d}"
        base = next((x for x in runs if x.model == "beta_binomial"), None)
        hashed = sorted(set(ChaosPrediction.objects.filter(model_run__in=runs, scope="driver", entity__startswith="#")
                            .values_list("entity", flat=True)))
        if hashed:
            fails.append({"race": rk, "check": "hash_driver_keys", "detail": ",".join(hashed)})
        if base is None or not S.in_schedule(y, r):
            continue
        checked += 1
        block = S.model_block(base, forced=True)
        race = S.race_payload(y, r, base, block)
        if race.get("payload_version") != S.PAYLOAD_VERSION:
            fails.append({"race": rk, "check": "payload_version", "detail": str(race.get("payload_version"))})
        if (race.get("forecast") or {}).get("stage") not in STAGES:
            fails.append({"race": rk, "check": "forecast_stage", "detail": str(race.get("forecast"))})
        cp = race.get("chaos_point") or {}
        if "validation" not in cp:
            fails.append({"race": rk, "check": "validation_missing", "detail": ""})
        sim = S.sim_run(y, r)
        if sim is None:
            if (y, r) in finished:
                warns.append({"race": rk, "check": "no_simulator_run", "detail": "finished race without a chaos_sim run"})
            continue
        v, lo, hi, pct = cp.get("value"), cp.get("p10"), cp.get("p90"), cp.get("percentile")
        if v is not None:
            if lo is not None and hi is not None and not (lo - 1e-9 <= v <= hi + 1e-9):
                fails.append({"race": rk, "check": "value_outside_band", "detail": f"{v} not in [{lo}, {hi}]"})
            if pct is not None and ((v > 0 and pct < 50) or (v < 0 and pct > 50)):
                fails.append({"race": rk, "check": "sign_disagrees_with_percentile", "detail": f"value {v}, percentile {pct}"})
        drivers = S.drivers_payload(y, r, base, block)["drivers"]
        missing = [d["driver"] for d in drivers if not d.get("position")]
        if missing:
            fails.append({"race": rk, "check": "drivers_without_position", "detail": ",".join(missing)})
        for code, d in ((sim.metrics or {}).get("drivers") or {}).items():
            total = sum(d.get("position_dist") or [])
            if abs(total - 1) > 0.01:
                fails.append({"race": rk, "check": "position_dist_sum", "detail": f"{code} {total:.3f}"})
    roll = ModelRun.objects.filter(model="chaos_rolling").order_by("-created_at", "-id").first()
    info = {"rolling_run": roll.id if roll else None, "validated": (roll.metrics or {}).get("validated") if roll else None,
            "verdict": (roll.metrics or {}).get("verdict") if roll else None}
    if roll is None:
        warns.append({"race": "-", "check": "no_rolling_run", "detail": "run manage.py chaos_rolling"})
    return {"races_checked": checked, "failures": fails, "warnings": warns, "info": info}


class Command(BaseCommand):
    help = "Audit stored Chaos Point outputs (identity, schedule, payload fields, score vs percentile)."

    def add_arguments(self, p):
        p.add_argument("--years", default="", help="e.g. 2023-2026 (default: every stored race)")
        p.add_argument("--json", default="", help="also write the full result to this file")

    def handle(self, *a, **o):
        res = audit(_years(o["years"]))
        for f in res["failures"]:
            self.stdout.write(f"FAIL {f['race']} {f['check']}: {f['detail']}")
        for w in res["warnings"]:
            self.stdout.write(f"WARN {w['race']} {w['check']}: {w['detail']}")
        self.stdout.write(f"rolling: {json.dumps(res['info'])}")
        self.stdout.write(f"checked {res['races_checked']} races: {len(res['failures'])} failures, {len(res['warnings'])} warnings")
        if o["json"]:
            with open(o["json"], "w", encoding="utf-8") as fh:
                json.dump(res, fh, indent=2)
        if res["failures"]:
            raise CommandError(f"{len(res['failures'])} chaos audit failures")
