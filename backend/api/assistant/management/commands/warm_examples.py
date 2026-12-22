"""Answer the page's example questions with the real pipeline and keep them in the answer cache for 7 days, so the
first click on each example button is instant and free. VM only (one `claude` call per example).

  python manage.py warm_examples            # skip examples already cached for this corpus version
  python manage.py warm_examples --force    # answer again

The examples are the cases marked "example": true in evals/regression.jsonl (keep them in step with the buttons in
the frontend's features/stewards/Stewards.tsx). Re-run after every re-ingest: the corpus version is part of the key.
"""
from django.core.management.base import BaseCommand

from api.assistant import cache as answer_cache
from api.assistant import regression


class Command(BaseCommand):
    help = "Pre-compute the stewards example answers into the answer cache (costs Claude usage)."

    def add_arguments(self, p):
        p.add_argument("--force", action="store_true")

    def handle(self, *a, force, **kw):
        from api.assistant.agent import run_agent
        from api.assistant.llm import ClaudeRunner

        answer_cache.reset_corpus_version()
        for case in regression.example_cases():
            key = answer_cache.answer_key(case["question"], case.get("year"), case.get("round"))
            if answer_cache.get_cached(key) and not force:
                self.stdout.write(f"cached  {case['id']} {case['question']}")
                continue
            events: list[dict] = []
            res = run_agent(case["question"], case.get("year"), case.get("round"), runner=ClaudeRunner(), emit=events.append)
            stored = answer_cache.store(key, events, ttl=answer_cache.EXAMPLE_TTL)
            self.stdout.write(f"{'stored' if stored else 'SKIPPED'} {case['id']} status={res.get('status')} "
                              f"citations={res.get('citations')} cost={res.get('cost_usd')} {case['question']}")
