import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Article index (plain Django operations, no RunSQL: runs the same on SQLite and Postgres). Existing chunks get
    their spans from `manage.py backfill_chunk_articles` (no re-embedding); new ingests write them directly."""

    dependencies = [
        ("assistant", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="docchunk",
            name="is_changelog",
            field=models.BooleanField(db_index=True, default=False,
                                      help_text="summary-of-changes page: article numbers here are references, not rule text"),
        ),
        migrations.CreateModel(
            name="ChunkArticle",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("number", models.CharField(db_index=True, help_text="normalised, e.g. '33.4' or 'B1.9.5'", max_length=40)),
                ("year", models.PositiveSmallIntegerField(db_index=True)),
                ("doc_type", models.CharField(max_length=24)),
                ("start", models.PositiveIntegerField()),
                ("end", models.PositiveIntegerField()),
                ("chunk", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="article_spans",
                                            to="assistant.docchunk")),
            ],
            options={
                "ordering": ["chunk_id", "start"],
                "indexes": [models.Index(fields=["number", "year"], name="assistant_chunkart_num_year")],
            },
        ),
    ]
