"""Drop the owner field from the Django state of the seven catalogue models (#898, state only).

Migration 0214 forbids an owner on the ten tables (CHECK user_id IS NULL), so the `user` column is always NULL. The
columns, their foreign keys, the old owner indexes and the old constraint predicates stay physically: the previous
release still reads and writes them while this one is deployed (see remove-owner-pr2 plan, section 4). Their
replacements are equivalent under that CHECK. Only the Play content index is created, because the old one starts
with the always-NULL owner column and cannot serve content lookups.
"""

import django.contrib.postgres.operations
from django.db import migrations, models
from django.db.models.functions import Lower


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("grow", "0215_validate_catalogue_owner_check"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveConstraint(model_name="criteria", name="unique_name_per_user"),
                migrations.RemoveConstraint(model_name="criteria", name="graph_criteria_reference_genre"),
                migrations.RemoveConstraint(model_name="criteria", name="unique_canonical_name"),
                migrations.RemoveIndex(model_name="criteria", name="criteria_user_name_idx"),
                migrations.RemoveIndex(model_name="criteria", name="criteria_user_uuid_idx"),
                migrations.RemoveIndex(model_name="play", name="grow_play_user_id_bc89eb_idx"),
                migrations.RemoveField(model_name="album", name="user"),
                migrations.RemoveField(model_name="artist", name="user"),
                migrations.RemoveField(model_name="criteria", name="user"),
                migrations.RemoveField(model_name="curationentry", name="user"),
                migrations.RemoveField(model_name="genreedgerule", name="user"),
                migrations.RemoveField(model_name="historyentry", name="user"),
                migrations.RemoveField(model_name="play", name="user"),
                migrations.AddIndex(
                    model_name="play",
                    index=models.Index(fields=["content_type", "content_uuid"], name="grow_play_content_caa0d0_idx"),
                ),
                migrations.AddConstraint(
                    model_name="criteria",
                    constraint=models.UniqueConstraint(
                        Lower("_name"),
                        condition=models.Q(("genre_graph_id__isnull", True), ("graph_node__isnull", True)),
                        name="unique_canonical_name",
                    ),
                ),
                migrations.AddConstraint(
                    model_name="criteria",
                    constraint=models.CheckConstraint(
                        condition=models.Q(("graph_node__isnull", True), ("type_id", 0), _connector="OR"),
                        name="graph_criteria_reference_genre",
                    ),
                ),
            ],
            database_operations=[
                django.contrib.postgres.operations.AddIndexConcurrently(
                    model_name="play",
                    index=models.Index(fields=["content_type", "content_uuid"], name="grow_play_content_caa0d0_idx"),
                ),
            ],
        ),
    ]
