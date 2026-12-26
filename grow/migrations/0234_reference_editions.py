"""Changesets and immutable reference editions (#1026).

The reference singletons start owned by the pipeline, with no edition. Triggers make published rows immutable;
TRUNCATE stays possible for transactional tests. Reversible as long as no edition exists.
"""

import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

IMMUTABLE_TABLES = ["grow_reference_content", "grow_region_edition", "grow_genre_edition"]

CREATE_TRIGGERS = [
    """
    CREATE FUNCTION grow_reference_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION '% on % refused: published reference history is immutable', TG_OP, TG_TABLE_NAME
            USING ERRCODE = 'integrity_constraint_violation';
    END $$
    """,
    """
    CREATE FUNCTION grow_reference_revision_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        -- Lock first: a `status` filter would be pushed below the lock and skip a draft being published. The
        -- check is a second statement, whose snapshot shows that publication once the lock is granted.
        PERFORM 1 FROM grow_reference_changeset WHERE uuid IN (OLD.changeset_id, NEW.changeset_id) FOR SHARE;
        IF EXISTS (
            SELECT 1 FROM grow_reference_changeset
            WHERE uuid IN (OLD.changeset_id, NEW.changeset_id) AND status <> 'draft'
        ) THEN
            RAISE EXCEPTION '% on % refused: published reference history is immutable', TG_OP, TG_TABLE_NAME
                USING ERRCODE = 'integrity_constraint_violation';
        END IF;
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END $$
    """,
    *[
        f"CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION grow_reference_immutable()"
        for table in IMMUTABLE_TABLES
    ],
    "CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON grow_reference_changeset "
    "FOR EACH ROW WHEN (OLD.status = 'published') EXECUTE FUNCTION grow_reference_immutable()",
    "CREATE TRIGGER immutable BEFORE INSERT OR UPDATE OR DELETE ON grow_reference_revision "
    "FOR EACH ROW EXECUTE FUNCTION grow_reference_revision_immutable()",
]

DROP_TRIGGERS = [
    *[
        f"DROP TRIGGER immutable ON {table}"
        for table in [*IMMUTABLE_TABLES, "grow_reference_changeset", "grow_reference_revision"]
    ],
    "DROP FUNCTION grow_reference_revision_immutable()",
    "DROP FUNCTION grow_reference_immutable()",
]


def refuse_to_drop_editions(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model in ("RegionEdition", "GenreEdition"):
        if apps.get_model("grow", model).objects.using(alias).exists():
            raise RuntimeError("Reversing 0234 would destroy published reference editions")


def create_singletons(apps, schema_editor):
    alias = schema_editor.connection.alias
    apps.get_model("grow", "ReferenceState").objects.using(alias).create(id=1)
    ownership = apps.get_model("grow", "ReferenceOwnership")
    ownership.objects.using(alias).bulk_create(
        ownership(domain=domain, owner="pipeline") for domain in ("places", "genres", "tags")
    )


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0233_curation_entity_kind_subdivision"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReferenceContent",
            fields=[
                ("sha256", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("body", models.BinaryField()),
                ("size", models.PositiveBigIntegerField()),
            ],
            options={
                "db_table": "grow_reference_content",
            },
        ),
        migrations.CreateModel(
            name="Changeset",
            fields=[
                ("uuid", models.UUIDField(default=uuid.uuid7, editable=False, primary_key=True, serialize=False)),
                ("reason", models.TextField()),
                (
                    "status",
                    models.CharField(
                        choices=[("draft", "Draft"), ("published", "Published"), ("abandoned", "Abandoned")],
                        default="draft",
                        max_length=16,
                    ),
                ),
                (
                    "origin",
                    models.CharField(
                        choices=[
                            ("manual", "Manual"),
                            ("proposal", "Proposal"),
                            ("import", "Import"),
                            ("revert", "Revert"),
                        ],
                        max_length=16,
                    ),
                ),
                ("created_on", models.DateTimeField(auto_now_add=True)),
                (
                    "author",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "published_by",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "reverts",
                    models.ForeignKey(
                        null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="grow.changeset"
                    ),
                ),
            ],
            options={
                "db_table": "grow_reference_changeset",
            },
        ),
        migrations.CreateModel(
            name="GenreEdition",
            fields=[
                ("number", models.PositiveIntegerField(primary_key=True, serialize=False)),
                ("rules_version", models.CharField(max_length=64)),
                ("published_on", models.DateTimeField(auto_now_add=True)),
                (
                    "changeset",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT, related_name="genre_edition", to="grow.changeset"
                    ),
                ),
                (
                    "content",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="+", to="grow.referencecontent"
                    ),
                ),
            ],
            options={
                "db_table": "grow_genre_edition",
            },
        ),
        migrations.AddField(
            model_name="changeset",
            name="base_genre_edition",
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="grow.genreedition"
            ),
        ),
        migrations.CreateModel(
            name="ReferenceOwnership",
            fields=[
                (
                    "domain",
                    models.CharField(
                        choices=[("places", "Places"), ("genres", "Genres"), ("tags", "Tags")],
                        max_length=16,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("owner", models.CharField(choices=[("pipeline", "Pipeline"), ("grow", "Grow")], max_length=16)),
            ],
            options={
                "db_table": "grow_reference_ownership",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("domain__in", ["places", "genres", "tags"])),
                        name="reference_ownership_domain",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("owner__in", ["pipeline", "grow"])), name="reference_ownership_owner"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="RegionEdition",
            fields=[
                ("number", models.PositiveIntegerField(primary_key=True, serialize=False)),
                ("rules_version", models.CharField(max_length=64)),
                ("published_on", models.DateTimeField(auto_now_add=True)),
                (
                    "changeset",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT, related_name="region_edition", to="grow.changeset"
                    ),
                ),
                (
                    "content",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="+", to="grow.referencecontent"
                    ),
                ),
            ],
            options={
                "db_table": "grow_region_edition",
            },
        ),
        migrations.AddField(
            model_name="genreedition",
            name="region_edition",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT, related_name="genre_editions", to="grow.regionedition"
            ),
        ),
        migrations.AddField(
            model_name="changeset",
            name="base_region_edition",
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="grow.regionedition"
            ),
        ),
        migrations.CreateModel(
            name="Revision",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("object_type", models.CharField(max_length=64)),
                ("object_id", models.CharField(max_length=255)),
                ("before", models.JSONField(null=True)),
                ("after", models.JSONField()),
                (
                    "changeset",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="revisions", to="grow.changeset"
                    ),
                ),
            ],
            options={
                "db_table": "grow_reference_revision",
            },
        ),
        migrations.CreateModel(
            name="ReferenceState",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False)),
                (
                    "current_genre",
                    models.ForeignKey(
                        null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="grow.genreedition"
                    ),
                ),
                (
                    "current_region",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="grow.regionedition",
                    ),
                ),
            ],
            options={
                "db_table": "grow_reference_state",
                "constraints": [
                    models.CheckConstraint(condition=models.Q(("id", 1)), name="reference_state_singleton"),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("current_genre__isnull", True), ("current_region__isnull", False), _connector="OR"
                        ),
                        name="reference_state_genre_needs_region",
                    ),
                ],
            },
        ),
        migrations.AddConstraint(
            model_name="changeset",
            constraint=models.CheckConstraint(
                condition=models.Q(("origin", "import"), ("author__isnull", False), _connector="OR"),
                name="reference_changeset_author",
            ),
        ),
        migrations.AddConstraint(
            model_name="changeset",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason", ""), _negated=True), name="reference_changeset_reason"
            ),
        ),
        migrations.AddConstraint(
            model_name="changeset",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["draft", "published", "abandoned"])),
                name="reference_changeset_status",
            ),
        ),
        migrations.AddConstraint(
            model_name="changeset",
            constraint=models.CheckConstraint(
                condition=models.Q(("origin__in", ["manual", "proposal", "import", "revert"])),
                name="reference_changeset_origin",
            ),
        ),
        migrations.AddConstraint(
            model_name="changeset",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("origin", "revert"), ("reverts__isnull", False)),
                    models.Q(models.Q(("origin", "revert"), _negated=True), ("reverts__isnull", True)),
                    _connector="OR",
                ),
                name="reference_changeset_reverts",
            ),
        ),
        migrations.AddIndex(
            model_name="revision",
            index=models.Index(fields=["object_type", "object_id"], name="reference_revision_object"),
        ),
        migrations.AddConstraint(
            model_name="revision",
            constraint=models.UniqueConstraint(
                fields=("changeset", "object_type", "object_id"), name="reference_revision_unique_object"
            ),
        ),
        migrations.RunSQL(CREATE_TRIGGERS, DROP_TRIGGERS),
        migrations.RunPython(create_singletons, migrations.RunPython.noop),
        # Last, so that it runs first on reversal.
        migrations.RunPython(migrations.RunPython.noop, refuse_to_drop_editions),
    ]
