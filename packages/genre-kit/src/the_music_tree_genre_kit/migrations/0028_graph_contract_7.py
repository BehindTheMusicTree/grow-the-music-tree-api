"""Graph contract 7: ``succession`` relates a predecessor overview to its successor and is not containment.

Gold stored each succession as a ``classification`` carrying the ``gold:lineage-succession`` decision. Datasets and
revisions are converted in place so stored graphs stay loadable and restorable. The migration is self-contained: it
does not import the graph package, whose contract keeps moving.

Reversing is exact only for graphs converted forward from contract 6: a succession created natively in contract 7
becomes a classification, which contract 6 may reject (a genre broader than its parent).
"""

from django.db import migrations

P = "the_music_tree_genre_kit_"
REVISION_TABLE = P + "genregraphrevision"
REVISION_GUARD = "genregraphrevision_immutable_update"
SUCCESSION_DECISION = "gold:lineage-succession"


def _with_umbrellas(payload):
    """An overview is umbrella when current or when it has a classification child (succession does not count)."""
    overviews = {node["id"] for node in payload["nodes"] if node["isOverview"]}
    members = {r["parentId"] for r in payload["relations"] if r["type"] == "classification"} & overviews
    payload["nodes"] = [
        {**node, "isUmbrella": node["overviewType"] == "current" or node["id"] in members}
        if node["isOverview"]
        else node
        for node in payload["nodes"]
    ]
    return payload


def to_v7(payload):
    if payload.get("contractVersion") != 6:
        return None
    overviews = {node["id"] for node in payload["nodes"] if node["isOverview"]}

    def retyped(relation):
        gold = relation.get("provenance", {}).get("decisionId") == SUCCESSION_DECISION
        if relation["type"] == "classification" and gold and {relation["childId"], relation["parentId"]} <= overviews:
            return {**relation, "type": "succession"}
        return relation

    result = {**payload, "contractVersion": 7, "relations": [retyped(r) for r in payload["relations"]]}
    return _with_umbrellas(result)


def to_v6(payload):
    if payload.get("contractVersion") != 7:
        return None
    classified = {(r["childId"], r["parentId"]) for r in payload["relations"] if r["type"] == "classification"}
    relations = []
    for relation in payload["relations"]:
        if relation["type"] == "succession":
            if (relation["childId"], relation["parentId"]) in classified:
                continue
            relation = {**relation, "type": "classification"}
        relations.append(relation)
    return _with_umbrellas({**payload, "contractVersion": 6, "relations": relations})


def _without_revision_guard(schema_editor, update):
    """Revisions are immutable (0021): lift the update trigger for this rewrite only."""
    postgresql = schema_editor.connection.vendor == "postgresql"
    schema_editor.execute(f"DROP TRIGGER {REVISION_GUARD}" + (f" ON {REVISION_TABLE}" if postgresql else ""))
    update()
    if postgresql:  # the function is kept, only the trigger is recreated
        schema_editor.execute(f"""CREATE TRIGGER {REVISION_GUARD} BEFORE UPDATE ON {REVISION_TABLE}
            FOR EACH ROW EXECUTE FUNCTION {REVISION_GUARD}()""")
    else:
        schema_editor.execute(f"""CREATE TRIGGER {REVISION_GUARD} BEFORE UPDATE ON {REVISION_TABLE}
            BEGIN SELECT RAISE(ABORT, 'Graph evidence and audit are immutable'); END""")


def _rewrite(model, alias, convert):
    for row in model.objects.using(alias).only("pk", "payload").iterator():
        if (converted := convert(row.payload)) is not None:
            model.objects.using(alias).filter(pk=row.pk).update(payload=converted)


def _convert(apps, schema_editor, convert):
    alias = schema_editor.connection.alias
    _rewrite(apps.get_model("the_music_tree_genre_kit", "GenreGraphDataset"), alias, convert)
    revision = apps.get_model("the_music_tree_genre_kit", "GenreGraphRevision")
    _without_revision_guard(schema_editor, lambda: _rewrite(revision, alias, convert))


def payloads_forward(apps, schema_editor):
    _convert(apps, schema_editor, to_v7)


def payloads_backward(apps, schema_editor):
    _convert(apps, schema_editor, to_v6)


class Migration(migrations.Migration):
    dependencies = [
        ("the_music_tree_genre_kit", "0027_graph_contract_6"),
    ]

    operations = [
        migrations.RunPython(payloads_forward, payloads_backward),
    ]
