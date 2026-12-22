"""Rolling-origin evaluation of the race simulator: is Chaos Point worth anything?

  python manage.py chaos_rolling --seasons 2023-2026 [--tune --tune-seasons 2022] [--boot 3 --sims 1500]

Every race of the scored seasons is forecast from the races strictly before it, in three modes (chaos on, chaos off,
probabilistic finish = grid) and scored by per-driver log score and RPS. The paired test on per-race log scores decides
`validated` (chaos on must beat chaos off, one-sided p < 0.05). --tune first picks the pace parameters on the tuning
seasons only, so the scored seasons never choose them. The result is saved as ModelRun(model="chaos_rolling"); the
served Chaos Point reads `validated` and the tuned parameters from the newest one.
"""
import json
import time

from django.core.management.base import BaseCommand, CommandError

from api.chaos import history as H
from api.chaos import pace as P
from api.chaos import rolling as RO


def _years(text):
    if "-" in text:
        lo, hi = (int(x) for x in text.split("-"))
        return set(range(lo, hi + 1))
    return {int(x) for x in text.split(",") if x}


class Command(BaseCommand):
    help = "Rolling-origin evaluation of the Chaos Point simulator (chaos on vs off vs finish = grid)."

    def add_arguments(self, p):
        p.add_argument("--seasons", default="2023-2026", help="seasons to score")
        p.add_argument("--tune", action="store_true", help="tune pace parameters on --tune-seasons first")
        p.add_argument("--tune-seasons", default="2022")
        p.add_argument("--boot", type=int, default=3, help="pace bootstrap refits per race")
        p.add_argument("--sims", type=int, default=1500, help="simulated races per mode per race")
        p.add_argument("--min-history", type=int, default=20, help="skip races with fewer earlier races than this")
        p.add_argument("--out", default="", help="also write the full report (per-race rows) to this JSON file")
        p.add_argument("--no-save", action="store_true")

    def handle(self, *a, **o):
        from api.chaos.models import ModelRun
        from api.chaos.tasks import ROLLING_MODEL, _git_sha

        races = H.load_races()
        seasons = _years(o["seasons"])
        if not any(r["year"] in seasons for r in races):
            raise CommandError(f"no stored races in {sorted(seasons)}")
        t0 = time.time()
        params, tried = P.PaceParams(), []
        if o["tune"]:
            tune_seasons = _years(o["tune_seasons"])
            if tune_seasons & seasons:
                raise CommandError("tuning and scored seasons overlap: the score would be optimistic")
            params, tried = RO.tune(races, tuple(sorted(tune_seasons)), n_boot=0, n_sims=max(500, o["sims"] // 2),
                                    min_history=o["min_history"])
            self.stdout.write(f"tuned on {sorted(tune_seasons)}: {json.dumps(params.as_dict())}")
        res = RO.evaluate(races, seasons, params, n_boot=o["boot"], n_sims=o["sims"], min_history=o["min_history"])
        res.update({"seasons": sorted(seasons), "params": params.as_dict(), "tuning": tried, "seconds": round(time.time() - t0, 1)})
        for mode in RO.MODES:
            self.stdout.write(f"{mode:>4}: mean log score {res.get(f'mean_log_score_{mode}')}  RPS {res.get(f'mean_rps_{mode}')}")
        self.stdout.write(f"on vs off: {json.dumps(res.get('on_vs_off'))}")
        self.stdout.write(f"on vs grid: {json.dumps(res.get('on_vs_grid'))}")
        self.stdout.write(f"VALIDATED: {res['validated']}  ({res['verdict']})  races={res['races']}  {res['seconds']}s")
        if o["out"]:
            with open(o["out"], "w", encoding="utf-8") as fh:
                json.dump(res, fh, indent=2)
        if not o["no_save"]:
            slim = {k: v for k, v in res.items() if k != "rows"}
            slim["per_race"] = [{"year": r["year"], "round": r["round"], "chaos_point": r["chaos_point"],
                                 **{m: round(r[m]["log_score"], 5) for m in RO.MODES}} for r in res["rows"]]
            run, _ = ModelRun.objects.update_or_create(
                model=ROLLING_MODEL, size="", race_key=f"rolling-{min(seasons)}-{max(seasons)}",
                defaults={"context_rows": len(races), "git_sha": _git_sha(), "metrics": slim, "calibration": {}})
            self.stdout.write(f"saved ModelRun {run.id}")
