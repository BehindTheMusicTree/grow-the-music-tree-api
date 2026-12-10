# Hand-reviewed: the schema operations are Django's; the backfill copies the id derivation of
# grow/genre_graph/tmt_ids.py instead of importing it, so later changes to the application code cannot rewrite history.

import hashlib
from uuid import uuid4

import django.db.models.deletion
from django.db import migrations, models

NAMESPACE = "the-music-tree/genre/"
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
BITS = 50
PREFIX = "tmtg_"


def mint(identity, attempt=0):
    seed = f"{NAMESPACE}{identity}" if attempt == 0 else f"{NAMESPACE}{identity}#{attempt}"
    value = int.from_bytes(hashlib.sha256(seed.encode()).digest(), "big") >> (256 - BITS)
    return PREFIX + "".join(ALPHABET[(value >> shift) & 31] for shift in range(BITS - 5, -1, -5))


def backfill(apps, schema_editor):
    """Give every bound reference genre its id; the ones whose identity was retired keep no id but a redirect to the
    genre that absorbed them, as the retirement decisions recorded (no retroactive carrying of ids).

    Only the retirement decisions of past imports are known, so the transport rules (R2/R3) of later revisions do not
    apply to history."""
    criteria = apps.get_model("grow", "Criteria")
    graph_import = apps.get_model("grow", "GenreGraphImport")
    redirect = apps.get_model("grow", "GenreTmtIdRedirect")
    tree_version = apps.get_model("grow", "GenreTreeVersion")
    alias = schema_editor.connection.alias

    bound = list(
        criteria.objects.using(alias)
        .filter(user__isnull=True, genre_graph_id__isnull=False)
        .values_list("pk", "genre_graph_id", "graph_node__is_active")
    )
    if not bound:
        return
    if any(active is None for _, _, active in bound):
        raise RuntimeError("A bound reference genre has no graph node: the reference graph is inconsistent")

    row_of = {identity: pk for pk, identity, _ in bound}
    inactive = {identity for _, identity, active in bound if not active}
    absorbed_by = {}
    for receipt in graph_import.objects.using(alias).order_by("created_on"):
        for identity, decision in (receipt.retirements or {}).items():
            absorbed_by[identity] = decision["target"]

    def final_genre(identity):
        current = identity
        seen = {current}
        while current in inactive and absorbed_by.get(current) is not None:
            current = absorbed_by[current]
            if current in seen:
                raise RuntimeError(f"Retirement cycle through {identity}")
            seen.add(current)
        if current not in row_of:
            raise RuntimeError(f"Retirement target {current} has no genre row")
        return row_of[current]

    taken = set()
    updates = []
    redirects = []
    for pk, identity, active in sorted(bound, key=lambda row: row[1]):
        attempt = 0
        while (candidate := mint(identity, attempt)) in taken:
            attempt += 1
        taken.add(candidate)
        if active or absorbed_by.get(identity) is None:
            updates.append((pk, candidate))
        else:
            redirects.append(redirect(tmt_id=candidate, genre_id=final_genre(identity)))
            updates.append((pk, None))
    for pk, value in updates:
        criteria.objects.using(alias).filter(pk=pk).update(tmt_id=value)
    redirect.objects.using(alias).bulk_create(redirects)
    tree_version.objects.using(alias).filter(pk=1).update(token=uuid4())


class Migration(migrations.Migration):
    dependencies = [
        ("grow", "0196_retire_place_relation_overrides"),
    ]

    operations = [
        migrations.AddField(
            model_name="criteria",
            name="tmt_id",
            field=models.CharField(max_length=16, null=True, unique=True),
        ),
        migrations.CreateModel(
            name="GenreTmtIdRedirect",
            fields=[
                ("tmt_id", models.CharField(max_length=16, primary_key=True, serialize=False)),
                (
                    "genre",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="tmt_id_redirects",
                        to="grow.criteria",
                    ),
                ),
            ],
            options={
                "db_table": "grow_genre_tmt_id_redirect",
            },
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
