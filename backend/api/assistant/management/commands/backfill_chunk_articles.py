"""Build the article index (ChunkArticle rows) and changelog flags from the chunk text already stored.

  python manage.py backfill_chunk_articles              # every ingested source
  python manage.py backfill_chunk_articles --source 12  # one source
  python manage.py backfill_chunk_articles --dry-run    # counts only, writes nothing

No PDF parsing and no re-embedding, so it takes seconds and never touches the vectors. Idempotent: each source's
spans are deleted and recreated in one transaction.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from api.assistant.articles import articles_in_text, is_changelog_text
from api.assistant.ingest import index_chunk_articles
from api.assistant.models import DocumentSource


class Command(BaseCommand):
    help = "Rebuild the stewards article index from stored chunk text (no re-embedding)."

    def add_arguments(self, p):
        p.add_argument("--source", type=int, help="only this DocumentSource id")
        p.add_argument("--dry-run", action="store_true", help="print counts without writing")

    def handle(self, *a, source, dry_run, **kw):
        qs = DocumentSource.objects.filter(ingested_at__isnull=False).order_by("year", "doc_type", "pk")
        if source:
            qs = qs.filter(pk=source)
        total_spans = total_log = 0
        for src in qs:
            if dry_run:
                texts = list(src.chunks.values_list("text", flat=True))
                res = {"spans": sum(len(articles_in_text(t)) for t in texts),
                       "changelog_chunks": sum(is_changelog_text(t) for t in texts)}
            else:
                with transaction.atomic():
                    res = index_chunk_articles(src)
            total_spans += res["spans"]
            total_log += res["changelog_chunks"]
            self.stdout.write(f"{src.pk:5} {src.year} {src.doc_type:18} spans={res['spans']:5} "
                              f"changelog_chunks={res['changelog_chunks']:3} {src.title[:60]}")
        self.stdout.write(f"TOTAL sources={qs.count()} spans={total_spans} changelog_chunks={total_log}"
                          + (" (dry run, nothing written)" if dry_run else ""))
