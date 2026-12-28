import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.db.models import Count
from django.utils.dateparse import parse_datetime
from the_music_tree_genre_graph import GenreGraph, GraphValidationError
from the_music_tree_genre_kit.genre_graph.assignments import assignment_snapshot, register_evidence
from the_music_tree_genre_kit.genre_graph.models import (
    GenreGraphAssignmentState,
    GenreGraphAttributionRevision,
    GenreGraphDataset,
    GenreGraphNode,
    GenreGraphRevision,
)
from the_music_tree_genre_kit.genre_graph.publication import publish_staged_attributions
from the_music_tree_genre_kit.genre_graph.storage import (
    GRAPH_CONTRACT_VERSION,
    GraphRevisionConflict,
    current_payload,
    graph_write_transaction,
    merge_graph_nodes,
    replace_track_attributions,
    replace_validated_graph,
)
from the_music_tree_grow_contracts.curation_lists import COLUMN_CHOICES, QID_PATTERN

from grow.bulk_import.progress import report_step
from grow.curation.essential_songs import apply_essential_songs
from grow.curation.identity import Resolution, chain_operations, resolve_pairs
from grow.curation.local_genres import GENERATED_OVERVIEW_PREFIX
from grow.curation.rows import KEY_SEPARATOR, lock_writes
from grow.genre_graph.cardinality import check_classification_cardinality
from grow.genre_graph.closure_projection import project_genre_closures
from grow.genre_graph.curation_export import load_curation_export, parse_curation_exported_on
from grow.genre_graph.locations import project_genre_locations
from grow.genre_graph.models import GenreGraphImport
from grow.genre_graph.overview_names import label_holders, resolve_overview_names
from grow.genre_graph.overview_transfers import (
    OVERVIEW_REPLACEMENT_PREFIX,
    OVERVIEW_REPLACEMENT_RATIONALE,
    apply_overview_transfers,
    check_overview_transfers,
    curated_overview_replacements,
    move_essential_songs,
    overview_replacements,
)
from grow.genre_graph.parents import project_classification_parents
from grow.genre_graph.roots import partition_roots, unplaced_descendants
from grow.genre_graph.song_materialization import SongMaterialization, membership_maintenance
from grow.genre_graph.tmt_ids import assign_tmt_ids
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion
from grow.model.song.Song import Song

DATASET_KEY = "grow"
MERGE_OPERATIONS = COLUMN_CHOICES["genre_merges"]["operation"]
_NO_REFERENCE_DATASET = "Import the reference graph with an explicit identity mapping first"


@dataclass
class GraphPublicationStats:
    songs_changed: int = 0
    retired_song_candidates: int = 0
    unchanged: bool = False


def validate_song_attributions(attributions: object) -> None:
    if not isinstance(attributions, dict):
        raise GraphValidationError("Song attributions must be an object")
    if len(attributions) > 1:
        raise GraphValidationError("A song can have at most one directly assigned genre")


def _normalized_graph(payload: dict) -> GenreGraph:
    graph = GenreGraph(payload)
    normalized = graph.to_payload()
    # These arrays are sets of decisions; producer iteration order is not a new revision.
    for node in normalized["nodes"]:
        if "locations" in node:
            for location in node["locations"]:
                location["sources"].sort()
            node["locations"].sort(key=lambda row: (row["kind"], row["placeId"]))
    for field in ("nodes", "relations", "globalRoots"):
        normalized[field].sort(key=lambda row: json.dumps(row, sort_keys=True))
    return graph if normalized == payload else GenreGraph(normalized)


def _curation_state() -> CurationSyncState:
    try:
        state = CurationSyncState.objects.select_for_update().get(pk=1)
        GenreTreeVersion.objects.select_for_update().get(pk=1)
    except (CurationSyncState.DoesNotExist, GenreTreeVersion.DoesNotExist) as error:
        raise GraphValidationError(
            "Reference graph import requires the curation and tree-version singletons"
        ) from error
    return state


def reference_graph_revision() -> UUID | None:
    return GenreGraphDataset.objects.filter(pk=DATASET_KEY).values_list("revision", flat=True).first()


def _is_replay(current: GenreGraphDataset, graph: GenreGraph, retirements: dict) -> bool:
    """The graph is the one `current` holds and its receipt carries the same retirements: a retry of that import."""
    receipt = GenreGraphImport.objects.filter(pk=current.revision).first()
    if receipt is None or receipt.retirements != retirements:
        return False
    return current_payload(current) == graph.to_payload()


def reference_graph_import_is_stale(*, payload: dict, expected_revision: UUID | None, retirements: dict | None) -> bool:
    """Fail-fast twin of the revision check in `import_reference_graph`; the worker repeats it under its locks."""
    current = GenreGraphDataset.objects.filter(pk=DATASET_KEY).first()
    if current is None or expected_revision is None:
        return (current is None) != (expected_revision is None)
    if current.revision == expected_revision:
        return False
    return not _is_replay(current, _normalized_graph(payload), retirements or {})


def reference_dataset() -> GenreGraphDataset:
    dataset = _reference_dataset_or_none()
    if dataset is None:
        raise GraphValidationError(_NO_REFERENCE_DATASET)
    return dataset


def _reference_dataset_or_none() -> GenreGraphDataset | None:
    dataset = GenreGraphDataset.objects.filter(pk=DATASET_KEY).first()
    if dataset is None:
        return None
    # The v8 projections remain readable until Gold replaces them. Never parse a v8 archive as v9.
    if dataset.contract_version not in (8, GRAPH_CONTRACT_VERSION):
        raise GraphValidationError(
            f"Stored reference graph is not in contract {GRAPH_CONTRACT_VERSION}: re-import required"
        )
    return dataset


def reference_overview_flags(identities: Iterable[str]) -> dict[str, bool]:
    """`identities` that are active nodes of the stored reference graph -> isOverview, empty before its first import.
    Read from the `is_overview` column: since contract 6 an overview's node state is "regional", like a regional
    genre's. Only the asked nodes: curation writes call this several times, and the graph holds thousands."""
    if _reference_dataset_or_none() is None:
        return {}
    nodes = GenreGraphNode.objects.filter(dataset_id=DATASET_KEY, is_active=True, identity__in=set(identities))
    return dict(nodes.values_list("identity", "is_overview"))


def _legacy_genres(identities) -> dict[str, UUID]:
    """A graph identity left unmapped adopts the legacy genre whose wikidata_id is that identity (the Gold id).

    Never by label, never a genre another identity already owns, and never when the id is ambiguous."""
    wanted = set(identities)
    if not wanted:
        return {}
    found: dict[str, list[tuple[UUID, str | None]]] = {}
    for pk, wikidata_id, genre_graph_id in Genre.objects.filter(wikidata_id__in=wanted).values_list(
        "pk", "wikidata_id", "genre_graph_id"
    ):
        found.setdefault(wikidata_id, []).append((pk, genre_graph_id))
    result = {}
    for identity, rows in found.items():
        if len(rows) > 1:
            raise GraphValidationError(f"Several genres share the wikidata_id {identity}; map it explicitly")
        pk, owner = rows[0]
        if owner is not None:
            raise GraphValidationError(f"Genre with wikidata_id {identity} already belongs to identity {owner}")
        result[identity] = pk
    return result


def _bindings(graph: GenreGraph, mapping: dict, existing: dict) -> dict:
    if not isinstance(mapping, dict) or set(mapping) != graph.node_ids:
        raise GraphValidationError("Mapping must name every semantic identity exactly once")
    result = {}
    legacy = _legacy_genres(
        identity for identity, value in mapping.items() if value is None and identity not in existing
    )
    for identity, value in mapping.items():
        if value is None:
            result[identity] = existing.get(identity) or legacy.get(identity) or uuid4()
        else:
            try:
                result[identity] = UUID(str(value))
            except (ValueError, TypeError, AttributeError) as error:
                raise GraphValidationError(f"Invalid genre UUID for {identity}") from error
        if identity in existing and result[identity] != existing[identity]:
            raise GraphValidationError(f"Cannot rebind an existing semantic identity: {identity}")
    if len(set(result.values())) != len(result):
        raise GraphValidationError("Different semantic identities cannot share a genre UUID")
    return result


def _validate_provenance(provenance) -> None:
    if (
        not isinstance(provenance, dict)
        or set(provenance) != {"decisionId", "source", "rationale"}
        or any(not isinstance(value, str) or not value.strip() for value in provenance.values())
    ):
        raise GraphValidationError("Explicit decisionId, source and rationale provenance is required")


# The whole prefix is reserved for Gold's automatic overview replacement: an unknown version, a mismatched identity or
# a foreign source is rejected rather than imported as an ordinary decision.
def _validate_overview_replacement(identity: str, decision: dict, graph: GenreGraph) -> None:
    target = decision["target"]
    provenance = decision["provenance"]
    # The source is the active stored overview: a generated node with an unknown namespace is not replaceable.
    if not identity.startswith(GENERATED_OVERVIEW_PREFIX) or not reference_overview_flags({identity}).get(identity):
        raise GraphValidationError(f"Overview replacement must retire a generated regional overview: {identity}")
    if target is None or not re.fullmatch(QID_PATTERN, target):
        raise GraphValidationError(f"Overview replacement must target a Wikidata genre (QID): {identity}")
    if not graph.node(target)["isOverview"]:
        raise GraphValidationError(f"Overview replacement must target a Wikidata overview: {identity}")
    expected = f"{OVERVIEW_REPLACEMENT_PREFIX}v1:{identity}:{target}"
    if (
        provenance["decisionId"] != expected
        or provenance["source"] != "gold"
        or provenance["rationale"] != OVERVIEW_REPLACEMENT_RATIONALE
    ):
        raise GraphValidationError(f"Overview replacement must be decided as {expected!r} by gold: {identity}")


def _stored_merges() -> dict[str, dict]:
    """The stored genre_merges rows by key, with their reason, for checking a curated retirement against its rule."""
    rows = CurationEntry.objects.filter(list_name="genre_merges").values_list("key", "values", "reason")
    return {key: {**values, "reason": reason} for key, values, reason in rows}


def _validate_curated_retirement(
    identity: str,
    decision: dict,
    rules: dict[str, dict],
    links: dict[str, tuple[str, str | None]],
    resolution: Resolution,
) -> None:
    """A curated retirement names the operation of the stored rule that retires its source: the rule to the source's
    direct target, with the same provenance. Its target is the effective identity of that rule's merge chain."""
    provenance = decision["provenance"]
    rule = rules.get(identity)
    if (
        decision["operation"] not in MERGE_OPERATIONS
        or decision["target"] is None
        or identity in resolution.conflicts
        or rule is None
        or resolution.targets.get(identity) != decision["target"]
        or rule.get("operation") != decision["operation"]
        or rule.get("decision_id") != provenance["decisionId"]
        or rule.get("decision_source") != provenance["source"]
        or rule.get("reason") != provenance["rationale"]
    ):
        raise GraphValidationError(f"Curated retirement must match its genre_merges rule: {identity}")
    if decision["operation"] == "replace" and any(
        operation != "replace" for operation in chain_operations(identity, links, decision["target"])
    ):
        raise GraphValidationError(f"A replace cannot be followed by a merge in its chain: {identity}")


def _validate_retirements(decisions, retired: set, graph: GenreGraph) -> None:
    if not isinstance(decisions, dict) or set(decisions) != retired:
        raise GraphValidationError("Retirements must name every removed identity exactly once")
    merges = _stored_merges()
    rules = {key.split(KEY_SEPARATOR, 1)[0]: rule for key, rule in merges.items()}
    pairs: list[tuple[str, str]] = []
    links: dict[str, tuple[str, str | None]] = {}
    for key, rule in merges.items():
        source, target = key.split(KEY_SEPARATOR, 1)
        pairs.append((source, target))
        links[source] = (target, rule.get("operation"))
    # resolve_pairs reads every pair: a source with several targets is a conflict, which `links` alone would hide.
    resolution = resolve_pairs(pairs)
    merged_sources = set(rules)
    for identity, decision in decisions.items():
        if not isinstance(decision, dict) or set(decision) not in (
            {"target", "provenance"},
            {"target", "provenance", "operation"},
        ):
            raise GraphValidationError(
                f"Retirement requires an explicit target (identity or null) and provenance: {identity}"
            )
        if decision["target"] is not None and (
            not isinstance(decision["target"], str) or decision["target"] not in graph.node_ids
        ):
            raise GraphValidationError(f"Retirement target must be a retained semantic identity: {identity}")
        _validate_provenance(decision["provenance"])
        if decision["provenance"]["decisionId"].startswith(OVERVIEW_REPLACEMENT_PREFIX):
            if "operation" in decision:
                raise GraphValidationError(f"Overview replacement takes no merge operation: {identity}")
            _validate_overview_replacement(identity, decision, graph)
        elif "operation" in decision:
            _validate_curated_retirement(identity, decision, rules, links, resolution)
        elif identity in merged_sources:
            raise GraphValidationError(f"A curated merge source is retired with its operation only: {identity}")


def _kit_retirements(decisions: dict) -> dict:
    """The kit's storage keeps a target and its provenance only; the operation is grow's and stays in the receipt."""
    return {identity: {"target": d["target"], "provenance": d["provenance"]} for identity, d in decisions.items()}


def _project_display_tree(graph, bindings: dict) -> dict:
    """Map each bound genre pk to its (parent pk, root pk) from the graph's display parents."""
    projected = {}
    for identity, pk in bindings.items():
        parent = graph.node(identity).get("displayParentId")
        root = parent
        visited = {identity}
        while root is not None:
            if root in visited:
                raise GraphValidationError("Display-parent projection contains a cycle")
            visited.add(root)
            next_parent = graph.node(root).get("displayParentId")
            if next_parent is None:
                break
            root = next_parent
        projected[pk] = (bindings[parent] if parent else None, bindings[root] if root else pk)
    return projected


@dataclass(frozen=True)
class KeptGenre:
    genre: Genre
    kept_parent_id: UUID | None
    root_accepted: bool


def _place_kept_genres(genres: dict, kept: set, nodes: dict) -> list[KeptGenre]:
    """Keep each unbound genre grow holds in the tree under its parent, if that parent is still in the graph.

    A kept genre whose parent is gone becomes a root that no `global_roots` entry accepts: the alert tells the
    curator, and grow never edits the curation. Only kept genres move: bound genres were projected from the graph."""
    inactive_nodes = {node.pk for node in nodes.values() if not node.is_active}
    before = {pk: (genres[pk].parent_id, genres[pk].root_id) for pk in kept}
    placed = []
    for pk in kept:
        genre = genres[pk]
        parent = genres.get(genre.parent_id) if genre.parent_id else None
        if parent is None or parent.graph_node_id in inactive_nodes:
            genre.parent_id = None
        placed.append(genre)
    for genre in placed:
        visited = {genre.pk}
        root = genre
        while root.parent_id is not None:
            if root.parent_id in visited:
                genre.parent_id = None
                root = genre
                break
            visited.add(root.parent_id)
            root = genres[root.parent_id]
        genre.root_id = root.pk
    changed = [genre for genre in placed if before[genre.pk] != (genre.parent_id, genre.root_id)]
    Genre.objects.bulk_update(changed, ["parent", "root"], batch_size=250)
    return [KeptGenre(genre, genre.parent_id, False) for genre in placed]


def _report_kept_genres(kept: list[KeptGenre]) -> None:
    """Replace the `genre_not_in_graph` alerts by those of the genres kept now, so a fixed one disappears.

    A kept genre has no graph node, so no song can resolve to it: the alert carries no song count."""
    reason = CurationReviewItem.Reason.GENRE_NOT_IN_GRAPH
    CurationReviewItem.objects.filter(reason=reason).delete()
    CurationReviewItem.objects.bulk_create(
        CurationReviewItem(
            column="item_id",
            item_id=k.genre.wikidata_id or "",
            reason=reason,
            evidence={
                "genreUuid": str(k.genre.pk),
                "name": k.genre.name,
                "keptParentUuid": str(k.kept_parent_id) if k.kept_parent_id else None,
                "rootAccepted": k.root_accepted,
            },
        )
        for k in kept
    )


def _drop_cardinality_alerts() -> None:
    """Cardinality is refused before publication: what a previous revision reported is obsolete."""
    CurationReviewItem.objects.filter(reason=CurationReviewItem.Reason.CLASSIFICATION_CARDINALITY).delete()


def _report_root_mismatches(payload: dict) -> None:
    """Replace the `unexpected_root` and `missing_root` alerts by those of this graph, which is published all the same."""
    reasons = (CurationReviewItem.Reason.UNEXPECTED_ROOT, CurationReviewItem.Reason.MISSING_ROOT)
    CurationReviewItem.objects.filter(reason__in=reasons).delete()
    partition = partition_roots(payload)
    names = {node["id"]: node["name"] for node in payload["nodes"]}
    unplaced = unplaced_descendants(payload, partition)
    items = [
        CurationReviewItem(
            column="item_id",
            item_id=node_id,
            reason=CurationReviewItem.Reason.UNEXPECTED_ROOT,
            evidence={"name": names[node_id], "unplacedDescendants": unplaced[node_id]},
        )
        for node_id in sorted(partition.unexpected)
    ]
    for node_id in sorted(partition.missing):
        parents = sorted(
            relation["parentId"]
            for relation in payload["relations"]
            if relation["type"] == "classification" and relation["childId"] == node_id
        )
        evidence = {"role": partition.roles[node_id], "parentIds": parents}
        if node_id in names:
            evidence["name"] = names[node_id]
        items.append(
            CurationReviewItem(
                column="item_id", item_id=node_id, reason=CurationReviewItem.Reason.MISSING_ROOT, evidence=evidence
            )
        )
    CurationReviewItem.objects.bulk_create(items)


def _project_overview_names(nodes: list[dict]) -> dict[str, str]:
    curated = dict(
        CurationEntry.objects.filter(list_name="label_overrides").values_list("key", "values__display_label")
    )
    names, findings = resolve_overview_names(nodes, curated)
    reason = CurationReviewItem.Reason.OVERVIEW_NAME_AMBIGUOUS
    CurationReviewItem.objects.filter(reason=reason).delete()
    # The item names an overview still waiting for a curated label; regular genres sharing the label stay in the evidence only.
    undecided = {node["id"] for node in nodes if node["isOverview"] and node["id"] not in curated}
    CurationReviewItem.objects.bulk_create(
        CurationReviewItem(
            column="item_id",
            item_id=next(member for member in finding.members if member in undecided),
            reason=reason,
            evidence=asdict(finding),
        )
        for finding in findings
    )
    return names


def overview_label_state() -> tuple[list[dict], dict[str, str]] | None:
    """Nodes and curated label overrides the overview labels are judged on, read from the live graph; None without one."""
    if not GenreGraphDataset.objects.filter(pk=DATASET_KEY).exists():
        return None
    nodes = current_payload(reference_dataset())["nodes"]
    curated = dict(
        CurationEntry.objects.filter(list_name="label_overrides").values_list("key", "values__display_label")
    )
    return nodes, curated


def _live_local_names(nodes: list[dict], curated: dict[str, str]) -> dict[str, str]:
    """Names the uncurated `LOCAL:` non-overview genres show now. Renaming one writes no label override, so its payload
    name stays stale until the next import."""
    identities = [
        node["id"]
        for node in nodes
        if node["id"].startswith("LOCAL:") and not node["isOverview"] and node["id"] not in curated
    ]
    return dict(Genre.objects.filter(genre_graph_id__in=identities).values_list("genre_graph_id", "_name"))


def overview_label_conflicts(
    state: tuple[list[dict], dict[str, str]] | None, labels: dict[str, str], vacated: tuple[str, ...] = ()
) -> dict[str, str]:
    """Refused keys of a write batch (key -> holder id) judged on `state`, as `overview_label_state` read it, with the
    live names of the uncurated `LOCAL:` genres as they stand when this is called."""
    if state is None or not labels:
        return {}
    nodes, curated = state
    return label_holders(nodes, curated, labels, vacated, live_names=_live_local_names(nodes, curated))


def overview_label_conflict(key: str, label: str, previous_key: str | None = None) -> str | None:
    """Id of the node already shown as `label` if `key` takes it, else None, read from the live graph. `previous_key`
    is the key of the entry this write moves, if any."""
    vacated = () if previous_key is None else (previous_key,)
    return overview_label_conflicts(overview_label_state(), {key: label}, vacated).get(key)


def refresh_overview_names() -> None:
    """Called under the curation write lock. Do not lock the dataset after it.

    Removing an override restores the current raw payload, which can still contain a Silver label until the next run.
    """
    if not GenreGraphDataset.objects.filter(pk=DATASET_KEY).exists():
        return
    names = _project_overview_names(current_payload(reference_dataset())["nodes"])
    changed = []
    for genre in Genre.objects.filter(genre_graph_id__in=names).only("genre_graph_id", "_name"):
        name = names[genre.genre_graph_id]
        if genre._name != name:
            genre._name = name
            changed.append(genre)
    if changed:
        Genre.objects.bulk_update(changed, ["_name"], batch_size=250)
        GenreTreeVersion.objects.filter(pk=1).update(token=uuid4())


def _publish_revision(
    *,
    dataset,
    graph,
    bindings: dict,
    genres: dict,
    retirements: dict,
    exported_on,
    state,
    kept: frozenset | None = None,
) -> None:
    """Record the receipt of a graph revision just written and project it onto the genre rows.

    Shared by the explicit import and by a node merge: both own their locks and their validation."""
    GenreGraphImport.objects.create(
        revision=dataset.revision,
        mapping={identity: str(pk) for identity, pk in bindings.items()},
        retirements=retirements,
        curation_exported_on=exported_on,
    )
    with report_step("publish_graph_revision"):
        payload = graph.to_payload()
        names = _project_overview_names(payload["nodes"])
        nodes = {node.identity: node for node in dataset.nodes.all()}
        # Bind first so distinct concepts can use the same display label.
        # An adopted legacy row is bound for the first time here, so a rename hands it the id like a new row.
        unbound = {pk for pk in bindings.values() if pk not in genres or genres[pk].genre_graph_id is None}
        projection = []
        bound = []
        for identity, pk in bindings.items():
            if pk in genres:
                genre = genres[pk]
                if (genre.graph_node_id, genre.genre_graph_id, genre.wikidata_id) != (
                    nodes[identity].pk,
                    identity,
                    identity,
                ):
                    genre.graph_node = nodes[identity]
                    genre.genre_graph_id = identity
                    genre.wikidata_id = identity
                    bound.append(genre)
        Genre.objects.bulk_update(bound, ["graph_node", "genre_graph_id", "wikidata_id"], batch_size=250)
        labels = []
        umbrellas = []
        for identity, pk in bindings.items():
            data = graph.node(identity)
            genre = genres.get(pk)
            tree_name = "global" if graph.state(identity) == "global" else "regional"
            name = names.get(identity, data["name"])
            umbrella = data.get("isUmbrella", False)
            if genre is None:
                genre = Genre(
                    uuid=pk,
                    criteria_ptr_id=pk,
                    graph_node=nodes[identity],
                    genre_graph_id=identity,
                    wikidata_id=identity,
                    _name=name,
                    tree_name=tree_name,
                    is_umbrella=umbrella,
                )
                genre.root = genre
                genre.save()
            else:
                # The complete semantic graph was validated above; legacy per-node saves
                # would validate a temporary display projection while bindings are rebuilt.
                if (genre._name, genre.tree_name) != (name, tree_name):
                    genre._name = name
                    genre.tree_name = tree_name
                    labels.append(genre)
                if genre.is_umbrella != umbrella:
                    genre.is_umbrella = umbrella
                    umbrellas.append(genre)
            genres[pk] = genre
        Genre.objects.bulk_update(labels, ["_name", "tree_name"], batch_size=250)
        Genre.objects.bulk_update(umbrellas, ["is_umbrella"], batch_size=250)
        assign_tmt_ids(bindings=bindings, unbound=unbound, genres=genres, retirements=retirements)
        for pk, (parent_id, root_id) in _project_display_tree(graph, bindings).items():
            genre = genres[pk]
            if (genre.parent_id, genre.root_id) != (parent_id, root_id):
                genre.parent_id = parent_id
                genre.root_id = root_id
                projection.append(genre)
        Genre.objects.bulk_update(projection, ["parent", "root"], batch_size=250)
        placed = _place_kept_genres(genres, set(kept), nodes) if kept is not None else None
        project_classification_parents(payload)
        project_genre_locations(graph)
        project_genre_closures(DATASET_KEY)
    if placed is not None:
        _report_kept_genres(placed)
    _drop_cardinality_alerts()
    _report_root_mismatches(payload)
    state.applied_export_on = exported_on
    state.save(update_fields=["applied_export_on"])
    GenreTreeVersion.objects.filter(pk=1).update(token=uuid4())


def _validate_no_merged_source(graph) -> None:
    """`replace_graph` reactivates any inactive node the payload names, which would silently undo a merge."""
    keys = CurationEntry.objects.filter(list_name="genre_merges").values_list("key", flat=True)
    revived = sorted(tuple(key.split("\t")) for key in keys if key.split("\t")[0] in graph.node_ids)
    if revived:
        pairs = ", ".join(f"{source} -> {target}" for source, target in revived)
        raise GraphValidationError(
            f"The graph contains merged source nodes: {pairs}. Delete the genre_merges rule to undo a merge "
            "(attributions do not move back), or have the upstream graph emit the merge."
        )


def _check_global_roots(graph: GenreGraph, export: CurationExport) -> None:
    """The graph's `globalRoots` are what the export's `global_roots` list said, whatever was edited since."""
    try:
        expected = export.global_roots
    except ValueError as error:
        raise GraphValidationError(str(error)) from error
    declared = {root["nodeId"] for root in graph.to_payload()["globalRoots"]}
    if declared != expected:
        raise GraphValidationError(
            "globalRoots differ from the export's global_roots list: "
            f"only in the graph {sorted(declared - expected)}, only in the export {sorted(expected - declared)}"
        )


@transaction.atomic
def import_reference_graph(
    *,
    payload: dict,
    mapping: dict,
    expected_revision: UUID | None,
    curation_exported_on,
    retirements: dict | None = None,
    restoring: bool = False,
    publication_stats: GraphPublicationStats | None = None,
):
    """Cut over explicitly; labels never resolve identities and no song is discarded.

    A restore replays an archived revision whose export may be purged or predate snapshots, so it keeps that
    revision's recorded date and skips the export lookup and roots check (both held when it was first imported)."""
    graph = _normalized_graph(payload)
    check_classification_cardinality(graph, graph.to_payload())
    with report_step("lock_graph_sources"):
        lock_catalogue_sources()
    with report_step("lock_graph_dataset"):
        current = GenreGraphDataset.objects.select_for_update().filter(pk=DATASET_KEY).first()
    # A retry of the import that produced `current` (same graph and retirements) answers with it, whatever the
    # caller's stale basis. Restores and initial imports (`expected_revision=None`) never replay.
    replay = (
        not restoring
        and expected_revision is not None
        and current is not None
        and current.revision != expected_revision
        and _is_replay(current, graph, retirements or {})
    )
    if (current is None) != (expected_revision is None) or (
        current is not None and current.revision != expected_revision and not replay
    ):
        raise GraphRevisionConflict("Reference graph revision changed; reload before importing")
    # Taken before the curation state, the order `apply_alias_report` uses, so no curation write can land between
    # the checks below and the publication.
    with report_step("lock_graph_curation_writes"):
        lock_writes(CurationEntry.objects.all())
    _validate_no_merged_source(graph)
    with report_step("lock_graph_curation"):
        state = _curation_state()
    if restoring:
        exported_on = curation_exported_on
    else:
        export = load_curation_export(curation_exported_on)
        exported_on = export.exported_on
        if parse_curation_exported_on(payload.get("curationExportedOn")) != exported_on:
            raise GraphValidationError("Curation provenance must match the graph's curationExportedOn")
        _check_global_roots(graph, export)
    existing = dict(Genre.objects.filter(genre_graph_id__isnull=False).values_list("genre_graph_id", "pk"))
    bindings = _bindings(graph, mapping, existing)
    active = dict(
        Genre.objects.filter(graph_node__dataset_id=DATASET_KEY, graph_node__is_active=True).values_list(
            "genre_graph_id", "pk"
        )
    )
    retired = set(active) - graph.node_ids
    retirements = {} if retirements is None else retirements
    if not replay:
        _validate_retirements(retirements, retired, graph)
    genres = dict(Genre.objects.all().in_bulk())
    kept = frozenset({pk for pk, genre in genres.items() if genre.genre_graph_id is None} - set(bindings.values()))
    for identity, value in mapping.items():
        if value is not None and bindings[identity] not in genres:
            raise GraphValidationError(f"Mapping must reference an existing ownerless genre: {identity}")
        if bindings[identity] in genres and genres[bindings[identity]].genre_graph_id not in (None, identity):
            raise GraphValidationError(f"Genre UUID already belongs to another semantic identity: {identity}")
    if current is not None and current_payload(current) == graph.to_payload():
        if bindings != active:
            raise GraphValidationError("An unchanged graph cannot change its bindings")
        if publication_stats is not None:
            publication_stats.unchanged = True
        return current
    if current is None:
        # The first publication joins the whole catalogue in set-wise statements: keep sorts, hashes and the
        # temporary-table index builds in memory where possible, and let the serial sorts of ~16 M rows spill past
        # the server's 1 GB temp_file_limit (superuser-only: fails fast if the role cannot raise it).
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL work_mem = '256MB'")
            cursor.execute("SET LOCAL maintenance_work_mem = '512MB'")
            cursor.execute("SET LOCAL temp_file_limit = '60GB'")
    transferred: set[str] = set()
    cleared_sources: dict[str, int] = {}
    if not restoring:
        check_overview_transfers(retirements, export)
        transfers = overview_replacements(retirements)
        target_labels = {target: graph.node(target)["name"] for target in transfers.values()}
        transferred = apply_overview_transfers(transfers, target_labels)
        curated = curated_overview_replacements(retirements, export)
        moved = move_essential_songs(curated)
        transferred.update(moved.values())
        cleared_sources = {source: active[source] for source in transfers.keys() | moved.keys() if source in active}
    materialization = SongMaterialization(dataset_key=DATASET_KEY, initial=current is None)
    materialization.capture(retired)
    if publication_stats is not None:
        publication_stats.retired_song_candidates = materialization.candidate_count
    with membership_maintenance():
        with report_step("replace_graph"):
            dataset = replace_validated_graph(
                key=DATASET_KEY,
                graph=graph,
                expected_revision=expected_revision,
                retirements=_kit_retirements(retirements),
            )
        _publish_revision(
            dataset=dataset,
            graph=graph,
            bindings=bindings,
            genres=genres,
            retirements=retirements,
            exported_on=exported_on,
            state=state,
            kept=kept,
        )
        # The retired sources keep their row, so their essential songs are cleared by key, not deleted.
        for pk in cleared_sources.values():
            Genre.objects.set_essential_songs(Genre.objects.get(pk=pk), [])
        apply_essential_songs(sorted(transferred))
        changed = materialization.finish()
    if publication_stats is not None:
        publication_stats.songs_changed = changed
    dataset.refresh_from_db()
    return dataset


def reference_graph_node_name(identity: str) -> str:
    return _normalized_graph(current_payload(reference_dataset())).node(identity)["name"]


@transaction.atomic
def merge_reference_genres(
    *, source: Genre, target: Genre, provenance: dict, operation: str = "merge"
) -> GenreGraphDataset:
    """Absorb a concept into another as one graph revision: the kit moves relations and attributions through the
    retirement and the source's node turns inactive, so no genre binding is ever deleted. `replace` also hands the
    source's placement to the target."""
    if source.genre_graph_id is None or target.genre_graph_id is None:
        raise GraphValidationError("Both genres must be bound to a reference graph node to be merged")
    if operation not in MERGE_OPERATIONS:
        raise GraphValidationError(f"Unknown merge operation: {operation!r}")
    _validate_provenance(provenance)
    with report_step("lock_graph_sources"):
        lock_catalogue_sources()
    with report_step("lock_graph_dataset"):
        current = GenreGraphDataset.objects.select_for_update().filter(pk=DATASET_KEY).first()
    if current is None:
        raise GraphValidationError(_NO_REFERENCE_DATASET)
    lock_writes(CurationEntry.objects.all())
    with report_step("lock_graph_curation"):
        state = _curation_state()
    materialization = SongMaterialization(dataset_key=DATASET_KEY, initial=False)
    materialization.capture([source.genre_graph_id])
    with membership_maintenance():
        with report_step("replace_graph"):
            dataset = merge_graph_nodes(
                key=DATASET_KEY,
                source=source.genre_graph_id,
                target=target.genre_graph_id,
                provenance=provenance,
                expected_revision=current.revision,
                operation=operation,
            )
        if dataset.revision == current.revision:
            materialization.discard()
            return dataset
        graph = _normalized_graph(current_payload(dataset))
        check_classification_cardinality(graph, graph.to_payload())
        genres = dict(Genre.objects.all().in_bulk())
        bindings = {
            identity: pk
            for identity, pk in Genre.objects.filter(
                graph_node__dataset_id=DATASET_KEY, graph_node__is_active=True
            ).values_list("genre_graph_id", "pk")
            if identity in graph.node_ids
        }
        retirements = {
            source.genre_graph_id: {"target": target.genre_graph_id, "operation": operation, "provenance": provenance}
        }
        # A merge is not a new export: the curation provenance stays the one of the last import, or of the graph itself
        # when it was installed without one.
        exported_on = state.applied_export_on or dataset.curation_exported_on
        _publish_revision(
            dataset=dataset,
            graph=graph,
            bindings=bindings,
            genres=genres,
            retirements=retirements,
            exported_on=exported_on,
            state=state,
        )
        receipt = GenreGraphImport.objects.get(pk=dataset.revision)
        receipt.mapping = {**receipt.mapping, source.genre_graph_id: str(source.pk)}
        receipt.save(update_fields=["mapping"])
        materialization.finish()
    dataset.refresh_from_db()
    return dataset


@transaction.atomic
def restore_reference_graph(
    *, revision: UUID, expected_revision: UUID, retirements: dict | None = None
) -> GenreGraphDataset:
    """Restore the archived graph and UUID bindings through the same validated write path.

    Removing a subsequently bound concept requires an explicit identity migration,
    just as a forward import does; a rollback must never silently discard songs.
    """
    lock_catalogue_sources()
    try:
        archived = GenreGraphRevision.objects.get(dataset_id=DATASET_KEY, revision=revision)
        receipt = GenreGraphImport.objects.get(pk=revision)
    except (GenreGraphRevision.DoesNotExist, GenreGraphImport.DoesNotExist) as error:
        raise GraphValidationError("No complete reference graph archive exists for this revision") from error
    identities = _normalized_graph(archived.payload).node_ids
    if not identities <= receipt.mapping.keys():
        raise GraphValidationError("The reference graph archive is missing identity bindings")
    return import_reference_graph(
        payload=archived.payload,
        mapping={identity: receipt.mapping[identity] for identity in identities},
        expected_revision=expected_revision,
        curation_exported_on=receipt.curation_exported_on,
        retirements=retirements,
        restoring=True,
    )


@transaction.atomic
def write_song_attributions(
    *,
    song_id: UUID,
    attributions: dict,
    expected_revision: UUID,
    expected_membership_revision: UUID,
    expected_assignment_revision: UUID | None,
) -> GenreGraphDataset:
    validate_song_attributions(attributions)
    lock_catalogue_sources()
    with graph_write_transaction(key=DATASET_KEY, expected_revision=expected_revision) as dataset:
        if dataset.membership_revision != expected_membership_revision:
            raise GraphRevisionConflict("Reference memberships changed; reload before assigning songs")
        Song.objects.select_for_update().get(pk=song_id)
        replace_track_attributions(
            key=DATASET_KEY,
            track_id=song_id,
            attributions=attributions,
            expected_revision=expected_revision,
            expected_assignment_revision=expected_assignment_revision,
        )
        dataset.refresh_from_db()
        return dataset


@transaction.atomic
def set_song_genre(song: Song, genre: Genre | None, *, provenance: dict) -> None:
    """Single writer entry for a song's direct genre: the `grow` attribution is its only authority. Gate and dataset
    locks are taken here, before the song row, in the canonical order."""
    lock_catalogue_sources()
    dataset = GenreGraphDataset.objects.select_for_update().filter(pk=DATASET_KEY).first()
    if dataset is None:
        raise GraphValidationError(_NO_REFERENCE_DATASET)
    attributions = {}
    if genre is not None:
        node = genre.graph_node
        if node is None or not node.is_active:
            raise GraphValidationError(f"{genre.name} has no active node in the reference graph")
        attributions[node.identity] = [provenance]
    state = GenreGraphAssignmentState.objects.filter(dataset=dataset, track_id=song.pk).first()
    write_song_attributions(
        song_id=song.pk,
        attributions=attributions,
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=state.revision if state else None,
    )


def song_genre(song: Song) -> Genre | None:
    """The song's effective genre, materialised on `grow_song.genre_id`."""
    return Song.objects.select_related("membership_genre").get(pk=song.pk).membership_genre


def song_attribution_state(song: Song) -> tuple[dict, UUID | None]:
    """The song's current attributions and assignment revision."""
    dataset = GenreGraphDataset.objects.filter(pk=DATASET_KEY).first()
    if dataset is None:
        raise GraphValidationError(_NO_REFERENCE_DATASET)
    state = GenreGraphAssignmentState.objects.filter(dataset=dataset, track_id=song.pk).first()
    return assignment_snapshot(dataset=dataset, track_id=song.pk), state.revision if state else None


@transaction.atomic
def restore_song_snapshot(song: Song, attributions: dict, *, expected_assignment_revision: UUID | None) -> None:
    """Puts back attributions captured by `song_attribution_state`; GraphRevisionConflict when the song's assignment
    revision moved since `expected_assignment_revision`."""
    lock_catalogue_sources()
    dataset = GenreGraphDataset.objects.select_for_update().get(pk=DATASET_KEY)
    write_song_attributions(
        song_id=song.pk,
        attributions=attributions,
        expected_revision=dataset.revision,
        expected_membership_revision=dataset.membership_revision,
        expected_assignment_revision=expected_assignment_revision,
    )


@transaction.atomic
def restore_song_attributions(
    *,
    song_id: UUID,
    revision: UUID,
    expected_revision: UUID,
    expected_membership_revision: UUID,
    expected_assignment_revision: UUID | None,
) -> GenreGraphDataset:
    lock_catalogue_sources()
    with graph_write_transaction(key=DATASET_KEY, expected_revision=expected_revision) as dataset:
        if dataset.membership_revision != expected_membership_revision:
            raise GraphRevisionConflict("Reference memberships changed; reload before restoring songs")
        Song.objects.select_for_update().get(pk=song_id)
        archived = GenreGraphAttributionRevision.objects.get(dataset=dataset, track_id=song_id, revision=revision)
        validate_song_attributions(archived.attributions)
        replace_track_attributions(
            key=DATASET_KEY,
            track_id=song_id,
            attributions=archived.attributions,
            expected_revision=expected_revision,
            expected_assignment_revision=expected_assignment_revision,
        )
        dataset.refresh_from_db()
        return dataset
