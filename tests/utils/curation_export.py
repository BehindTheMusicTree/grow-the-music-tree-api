from django.urls import reverse
from django.utils.dateparse import parse_datetime
from rest_framework import status

from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationSyncState import CurationSyncState


def export_curation(pipeline_client) -> str:
    """Fetches the curation export as the pipeline does, returning its `exported_on` for the graph import."""
    response = pipeline_client.get(path=reverse("curation-export"))
    assert response.status_code == status.HTTP_200_OK, response.content
    return response.json()["exported_on"]


def record_export(exported_on, global_roots=()):
    """Stores an export as `GET curation/export/` would, for a graph or tree built from it."""
    CurationSyncState.load()
    when = parse_datetime(exported_on) if isinstance(exported_on, str) else exported_on
    snapshot = {"global_roots": [{"item_id": item_id} for item_id in global_roots]}
    return CurationExport.objects.update_or_create(exported_on=when, defaults={"snapshot": snapshot})[0]


def declare_local(genre):
    """Declares a `LOCAL:` node by an addition list, as the pipeline does: a merge naming it is refused otherwise."""
    item_id = f"LOCAL:{genre.pk}"
    CurationEntry.objects.create(
        user=None,
        list_name="genre_additions",
        key=item_id,
        values={
            "item_id": item_id,
            "is_overview": False,
            "label": genre.name,
            "decision_id": f"add-{item_id}",
            "decision_source": "gold",
            "reason": "test",
        },
    )


def record_graph_export(payload):
    """Stores the export a regional graph payload claims to come from, with the roots it declares."""
    return record_export(payload["curationExportedOn"], [root["nodeId"] for root in payload["globalRoots"]])


def apply_export(exported_on: str) -> None:
    """Marks an export as applied, as the graph import does once it has published."""
    state = CurationSyncState.load()
    state.applied_export_on = parse_datetime(exported_on)
    state.save(update_fields=["applied_export_on"])
