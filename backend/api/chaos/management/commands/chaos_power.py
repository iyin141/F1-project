"""Power check: could a backtest of this many races detect a real chaos effect at all? (open question b)

  python manage.py chaos_power [--from-data] [--races 180] [--reps 30] [--sims 800]

Plants a known chaos effect in synthetic seasons and counts how often the paired test (chaos on vs off) finds it.
--from-data takes the effect size from the stored races (fitted kappa, neutralisation rates, retirement rate), so the
answer is about this data set, not a made-up one. Run it before reading anything into chaos_rolling's verdict: with
low power, "not validated" means "cannot tell", not "no effect".
"""
import json

from django.core.management.base import BaseCommand

from api.chaos import history as H
from api.chaos import rolling as RO


class Command(BaseCommand):
    help = "Synthetic power check for the Chaos Point backtest."

    def add_arguments(self, p):
        p.add_argument("--from-data", action="store_true")
        p.add_argument("--races", type=int, default=0, help="races per synthetic backtest (default: races in --seasons, else 180)")
        p.add_argument("--seasons", default="2023-2026", help="with --from-data and no --races: count the stored races in these seasons")
        p.add_argument("--reps", type=int, default=30)
        p.add_argument("--sims", type=int, default=800)

    def handle(self, *a, **o):
        settings, n = {}, o["races"]
        if o["from_data"]:
            races = H.load_races()
            settings = RO.power_settings_from_history(races)
            if not n:
                lo, _, hi = o["seasons"].partition("-")
                n = sum(int(lo) <= r["year"] <= int(hi or lo) for r in races)
            self.stdout.write(f"effect size from {len(races)} stored races: {json.dumps(settings)}")
        res = RO.power_check(n_races=n or 180, reps=o["reps"], n_sims=o["sims"], **settings)
        self.stdout.write(json.dumps(res, indent=2))
        verdict = "enough" if res["power"] >= 0.8 else "NOT enough"
        self.stdout.write(f"power {res['power']:.0%} at {res['n_races']} races: {verdict} to show a gain of this size")
