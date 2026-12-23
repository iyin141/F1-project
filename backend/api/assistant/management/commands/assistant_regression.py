"""Run the regression set (evals/regression.jsonl) through the REAL pipeline and score it. VM only: it starts the
`claude` CLI (one call per question, about 3-5 cents each) and needs the corpus in Postgres.

  python manage.py assistant_regression                 # all cases
  python manage.py assistant_regression --only R02 R07  # some cases
  python manage.py assistant_regression --limit 3
  python manage.py assistant_regression --warm-on-pass   # after every deploy: re-save the example answers only if all pass

Prints one line per case and writes evals/results/<timestamp>_regression.json. Exit code 1 if any case fails.
"""
import json
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from api.assistant import regression


class Command(BaseCommand):
    help = "Score the stewards regression set against the live pipeline (costs Claude usage)."

    def add_arguments(self, p):
        p.add_argument("--only", nargs="*", default=[])
        p.add_argument("--limit", type=int, default=0)
        p.add_argument("--out", default="")
        p.add_argument("--warm-on-pass", action="store_true",
                       help="when every case passes, rebuild the saved example answers (warm_examples --force)")

    def handle(self, *a, only, limit, out, warm_on_pass, **kw):
        from api.assistant.agent import run_agent
        from api.assistant.llm import ClaudeRunner

        cases = [c for c in regression.load_cases() if not only or c["id"] in only]
        if limit:
            cases = cases[:limit]
        rows = []
        for case in cases:
            events, t0, first = [], time.monotonic(), [None]

            def emit(ev, events=events, t0=t0, first=first):
                if ev.get("type") == "token" and first[0] is None:
                    first[0] = round(time.monotonic() - t0, 1)
                events.append(ev)

            res = run_agent(case["question"], case.get("year"), case.get("round"), runner=ClaudeRunner(), emit=emit)
            res.pop("_evidence", None)
            cites = next((e["citations"] for e in events if e["type"] == "citations"), [])
            row = regression.score_case(case, res, cites, first[0])
            row["total_s"] = round(time.monotonic() - t0, 1)
            if not res:
                row["ok"], row["error"] = False, next((e for e in events if e["type"] == "error"), {})
            rows.append(row)
            bad = [k for k, v in row["checks"].items() if not v]
            self.stdout.write(f"{'PASS' if row['ok'] else 'FAIL'} {case['id']} status={row['status']} "
                              f"first_token={row['first_token_s']}s total={row['total_s']}s articles={row['articles'][:4]} "
                              f"years={row['years']} cost={row.get('cost_usd')}" + (f" failed={bad}" if bad else ""))
        passed = sum(r["ok"] for r in rows)
        ft = sorted(r["first_token_s"] for r in rows if r["first_token_s"] is not None)
        summary = {"passed": passed, "total": len(rows), "median_first_token_s": ft[len(ft) // 2] if ft else None,
                   "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 3)}
        self.stdout.write(json.dumps(summary))
        path = Path(out) if out else regression.PATH.parent / "results" / f"{time.strftime('%Y%m%d-%H%M%S')}_regression.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"summary": summary, "rows": rows}, indent=1), encoding="utf-8")
        self.stdout.write(f"wrote {path}")
        if passed < len(rows):
            if warm_on_pass:
                self.stdout.write("example answers NOT rebuilt: fix the failing cases first (the old saved answers stay)")
            raise CommandError(f"{len(rows) - passed} regression case(s) failed")
        if warm_on_pass:
            from django.core.management import call_command

            call_command("warm_examples", "--force", stdout=self.stdout)
