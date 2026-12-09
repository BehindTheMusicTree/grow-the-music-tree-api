"""Records the curation export the pinned graph claims to come from, as `GET curation/export/` would have.

A graph import checks its `curationExportedOn` and `globalRoots` against a stored export. A seeded database has no
curation of its own matching the pinned graph, so the seed stores the export the pipeline would have read."""

from django.utils.dateparse import parse_datetime

from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationSyncState import CurationSyncState


def record_graph_export(graph: dict) -> None:
    CurationSyncState.load()
    CurationExport.objects.update_or_create(
        exported_on=parse_datetime(graph["curationExportedOn"]),
        defaults={"snapshot": {"global_roots": [{"item_id": root["nodeId"]} for root in graph["globalRoots"]]}},
    )
