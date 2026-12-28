from django.db import migrations, models


def delete_nodeless_genre_alerts(apps, schema_editor):
    apps.get_model("grow", "CurationReviewItem").objects.filter(reason="genre_not_in_graph").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0240_guard_genre_view_weight_token"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="curationreviewitem",
            name="curation_review_item_rule_xor_list_key",
        ),
        migrations.RunPython(delete_nodeless_genre_alerts, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="curationreviewitem",
            name="reason",
            field=models.TextField(
                choices=[
                    ("redirect_conflict", "Redirect Conflict"),
                    ("missing", "Missing"),
                    ("not_in_tree", "Not In Tree"),
                    ("invalid_rule", "Invalid Rule"),
                    ("unreached_genre", "Unreached Genre"),
                    ("synthetic_overview_superseded", "Synthetic Overview Superseded"),
                    ("synthetic_overview_orphaned", "Synthetic Overview Orphaned"),
                    ("synthetic_overview_renamed", "Synthetic Overview Renamed"),
                    ("overview_name_ambiguous", "Overview Name Ambiguous"),
                    ("classification_cardinality", "Classification Cardinality"),
                    ("unexpected_root", "Unexpected Root"),
                    ("missing_root", "Missing Root"),
                    ("alias_target_missing", "Alias Target Missing"),
                    ("alias_target_ineligible", "Alias Target Ineligible"),
                    ("alias_source_auto_resolved", "Alias Source Auto Resolved"),
                    ("redundant_place_anchor", "Redundant Place Anchor"),
                    ("unknown_place_anchor", "Unknown Place Anchor"),
                    ("unknown_origin_place", "Unknown Origin Place"),
                ]
            ),
        ),
        migrations.AddConstraint(
            model_name="curationreviewitem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("rule__isnull", False), ("list_name__isnull", True), ("key__isnull", True)),
                    models.Q(("rule__isnull", True), ("list_name__isnull", False), ("key__isnull", False)),
                    models.Q(
                        ("rule__isnull", True),
                        ("list_name__isnull", True),
                        ("key__isnull", True),
                        models.Q(
                            ("reason__startswith", "synthetic_overview_"),
                            (
                                "reason__in",
                                [
                                    "classification_cardinality",
                                    "overview_name_ambiguous",
                                    "unexpected_root",
                                    "missing_root",
                                ],
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="curation_review_item_rule_xor_list_key",
            ),
        ),
    ]
