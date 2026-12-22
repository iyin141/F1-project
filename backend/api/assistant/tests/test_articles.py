"""Article index: parsing article numbers back out of stored chunk text, changelog pages, ingest and backfill."""
import pytest
from django.core.management import call_command

from api.assistant import ingest
from api.assistant.articles import (ArticleSpan, articles_in_text, contains_article, is_changelog_text,
                                    normalise_article, segment)
from api.assistant.chunking import chunk_pages
from api.assistant.fetch import Candidate, store_pdf
from api.assistant.models import ChunkArticle, DocChunk, DocumentSource
from api.assistant.tests.pdf_fixture import make_pdf
from api.assistant.tests.test_ingest import FakeEmbedder


@pytest.mark.parametrize("raw,want", [
    ("Article 33.4", "33.4"), ("article 33.4.", "33.4"), ("b1.9.5", "B1.9.5"), ("Art. C4", "C4"),
    ("APPENDIX B2", "B2"), (" C4.1 ", "C4.1"), ("54", "54"),
])
def test_normalise_article(raw, want):
    assert normalise_article(raw) == want


MASS = ("ARTICLE C4: MASS\n"
        "C4.1 Minimum mass The mass of the car must not be less than 724kg at all times during the Competition.\n"
        "C4.2 Ballast Ballast can be used provided it is secured.\n"
        "C4.5.2 The mass of the power unit must not be less than 185kg.")


def test_spans_of_letter_prefixed_articles_and_offsets():
    spans = articles_in_text(MASS)
    assert [s.number for s in spans] == ["C4", "C4.1", "C4.2", "C4.5.2"]
    assert segment(MASS, spans[1]).startswith("C4.1 Minimum mass") and "Ballast" not in segment(MASS, spans[1])
    assert segment(MASS, spans[-1]).endswith("185kg.")
    assert spans[-1].end == len(MASS)


def test_plain_numbers_and_paren_headings_of_older_rules():
    text = "33) STARTING PROCEDURE\n33.4 Should a driver be unable to start, he must raise his arm.\n33.5 Next rule."
    assert [s.number for s in articles_in_text(text)] == ["33", "33.4", "33.5"]


def test_numbers_inside_sentences_are_not_articles():
    text = "The gap was a 33.4 second margin and car 44 led.\nNo article here 1.5 laps."
    assert articles_in_text(text) == []


def test_contains_article_parent_and_exact():
    nums = ["C4", "C4.1", "C4.5.2"]
    assert contains_article(nums, "C4.1") and contains_article(nums, "c4.5") and not contains_article(nums, "C5")


def test_changelog_detection():
    assert is_changelog_text("SUMMARY OF CHANGES\n54.3 penalty points wording")
    lines = "\n".join(f"Article {i}.1 amended to clarify" for i in range(3))
    assert is_changelog_text(lines)
    assert not is_changelog_text(MASS)


PAGES = [["ARTICLE C4: MASS", "C4.1 Minimum mass The mass of the car must not be less than 724kg.",
          "C4.2 Ballast Ballast can be used provided it is secured."]]


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("STEWARDS_DATA_DIR", str(tmp_path))
    src, _ = store_pdf(Candidate("https://www.fia.com/c.pdf", "technical_regs", 2026, "", "2026 Technical"), make_pdf(PAGES), tmp_path)
    return src


@pytest.mark.django_db
def test_ingest_writes_the_article_index(source):
    res = ingest.ingest_source(source, embed=FakeEmbedder())
    nums = list(ChunkArticle.objects.order_by("start").values_list("number", flat=True))
    assert {"C4", "C4.1", "C4.2"} <= set(nums) and res["spans"] == len(nums)
    assert set(ChunkArticle.objects.values_list("year", flat=True)) == {2026}
    a = ChunkArticle.objects.get(number="C4.1")
    assert a.chunk.text[a.start:a.end].startswith("C4.1 Minimum mass")


@pytest.mark.django_db
def test_backfill_rebuilds_without_reembedding(source):
    emb = FakeEmbedder()
    ingest.ingest_source(source, embed=emb)
    ChunkArticle.objects.all().delete()
    DocChunk.objects.update(text="SUMMARY OF CHANGES\nC4.1 amended")
    call_command("backfill_chunk_articles", "--dry-run")
    assert ChunkArticle.objects.count() == 0                       # dry run writes nothing
    call_command("backfill_chunk_articles")
    assert emb.calls == 1                                          # no second embedding pass
    assert DocChunk.objects.filter(is_changelog=True).count() == DocChunk.objects.count()
    call_command("backfill_chunk_articles")                        # idempotent
    assert ChunkArticle.objects.count() == DocChunk.objects.count()  # one "C4.1" span per rewritten chunk
