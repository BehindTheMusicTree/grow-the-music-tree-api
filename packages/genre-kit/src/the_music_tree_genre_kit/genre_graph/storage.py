"""Transactional graph replacement and SQL catalogue selection.

The current revision's payload is authoritative. Relational nodes and access rows are its index,
rebuilt in the same transaction; track attributions keep stable node keys.
"""

from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID, uuid4

from django.db import connection, transaction
from django.db.models import QuerySet
from the_music_tree_genre_graph import GenreGraph, GraphValidationError

from .assignments import replace_track_attributions, restore_track_attributions, validate_evidence
from .closure import analyze_nodes, replace_access
from .models import (
    GenreGraphAccess,
    GenreGraphAttribution,
    GenreGraphDataset,
    GenreGraphNode,
    GenreGraphRevision,
    GraphScope,
)
from .retirements import remap_retirements

GRAPH_CONTRACT_VERSION = 9


class GraphRevisionConflict(GraphValidationError):
    """A concurrent writer changed the graph the caller reviewed."""


def load_stored_graph(payload: dict, *, key: str) -> GenreGraph:
    """Parse a stored payload; one in an earlier contract needs a re-import, not a retry."""
    if payload.get("contractVersion") != GRAPH_CONTRACT_VERSION:
        raise GraphValidationError(
            f"Stored graph {key} is not in contract {GRAPH_CONTRACT_VERSION}: re-import required"
        )
    return GenreGraph(payload)


def current_payload(dataset: GenreGraphDataset) -> dict:
    """The payload of the dataset's current revision, read from its archive row."""
    try:
        return GenreGraphRevision.objects.values_list("payload", flat=True).get(
            dataset_id=dataset.pk, revision=dataset.revision
        )
    except GenreGraphRevision.DoesNotExist as error:
        raise GraphValidationError(f"Graph {dataset.pk} has no archive for its current revision") from error


def _metadata(payload: dict) -> dict:
    return {
        "contract_version": payload["contractVersion"],
        "curation_exported_on": datetime.fromisoformat(payload["curationExportedOn"]),
    }


def require_graph_write_context():
    if connection.vendor != "postgresql":
        raise GraphValidationError("Reference graphs require PostgreSQL")
    if getattr(connection, "graph_snapshot_depth", 0):
        raise GraphValidationError("Cannot write inside a graph read snapshot")
    with connection.cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        if cursor.fetchone()[0] != "read committed":
            raise GraphValidationError("Graph writes require READ COMMITTED isolation")


def replace_graph(
    *, key: str, payload: dict, expected_revision: UUID | None, retirements: Mapping | None = None
) -> GenreGraphDataset:
    """Create explicitly or replace a reviewed revision, retaining rollback artifacts.

    None means create-only, never overwrite an existing graph. A removed node
    requires an explicit retirement decision, even when it has no attributions.
    """
    _check_replace_context(key)
    return _replace_validated_graph(
        key=key, graph=GenreGraph(payload), expected_revision=expected_revision, retirements=retirements
    )


def _check_replace_context(key: str) -> None:
    if not key or len(key) > GenreGraphDataset._meta.get_field("key").max_length:
        raise GraphValidationError("A nonempty graph dataset key of at most 64 characters is required")
    require_graph_write_context()


def replace_validated_graph(
    *, key: str, graph: GenreGraph, expected_revision: UUID | None, retirements: Mapping | None = None
) -> GenreGraphDataset:
    """Publish an already validated graph using the same storage checks as replace_graph."""
    _check_replace_context(key)
    return _replace_validated_graph(key=key, graph=graph, expected_revision=expected_revision, retirements=retirements)


@transaction.atomic
def _replace_validated_graph(
    *, key: str, graph: GenreGraph, expected_revision: UUID | None, retirements: Mapping | None
) -> GenreGraphDataset:
    stored = graph.to_payload()
    previous_revision = expected_revision
    if expected_revision is None:
        # The unique key arbitrates simultaneous first imports. get_or_create
        # handles the losing insert in a savepoint without breaking our transaction.
        dataset, created = GenreGraphDataset.objects.select_for_update().get_or_create(
            key=key, defaults=_metadata(stored)
        )
        if not created:
            raise GraphRevisionConflict(f"Graph dataset already exists: {key}")
    else:
        try:
            dataset = GenreGraphDataset.objects.select_for_update().get(pk=key)
        except GenreGraphDataset.DoesNotExist as error:
            raise GraphRevisionConflict(f"Graph dataset does not exist: {key}") from error
        if expected_revision != dataset.revision:
            raise GraphRevisionConflict(f"Graph revision changed for {key}; reload before replacing it")
        if current_payload(dataset) == stored:
            if retirements:
                raise GraphValidationError("Unchanged graphs cannot retire identities")
            return dataset
        dataset.revision = uuid4()
        dataset.membership_revision = uuid4()
        for field, value in _metadata(stored).items():
            setattr(dataset, field, value)
        dataset.save(update_fields=["revision", "membership_revision", "contract_version", "curation_exported_on"])
    existing = {node.identity: node for node in dataset.nodes.all()}
    stale = {identity for identity, node in existing.items() if node.is_active} - graph.node_ids
    decisions = {} if retirements is None else retirements
    if set(decisions) != stale:
        raise GraphValidationError("Retirements must name every removed identity exactly once")
    for identity, decision in decisions.items():
        if not isinstance(decision, dict) or set(decision) != {"target", "provenance"}:
            raise GraphValidationError(f"Explicit retirement target and provenance required: {identity}")
        if decision["target"] is not None and decision["target"] not in graph.node_ids:
            raise GraphValidationError(f"Retirement target must remain active: {identity}")
        validate_evidence(decision["provenance"])
    GenreGraphRevision.objects.create(
        dataset=dataset, revision=dataset.revision, payload=stored, retirements=dict(decisions)
    )
    created = [
        GenreGraphNode(
            dataset=dataset,
            identity=identity,
            is_umbrella=graph.node(identity).get("isUmbrella", False),
            is_overview=graph.node(identity)["isOverview"],
            state=graph.state(identity),
        )
        for identity in sorted(graph.node_ids - existing.keys())
    ]
    GenreGraphNode.objects.bulk_create(created)
    updated = []
    for identity in graph.node_ids & existing.keys():
        node = existing[identity]
        umbrella = graph.node(identity).get("isUmbrella", False)
        overview = graph.node(identity)["isOverview"]
        state = graph.state(identity)
        if (node.is_active, node.is_umbrella, node.is_overview, node.state) != (True, umbrella, overview, state):
            node.is_active = True
            node.is_umbrella = umbrella
            node.is_overview = overview
            node.state = state
            updated.append(node)
    GenreGraphNode.objects.bulk_update(updated, ["is_active", "is_umbrella", "is_overview", "state"])
    nodes = {node.identity: node for node in dataset.nodes.all()}
    remap_retirements(dataset=dataset, decisions=decisions, nodes=nodes, previous_revision=previous_revision)
    retired_count = dataset.nodes.filter(identity__in=stale).update(is_active=False)
    nodes = {identity: node for identity, node in nodes.items() if identity in graph.node_ids}
    if created or updated or retired_count:
        analyze_nodes()
    replace_access(dataset, graph, nodes)
    dataset.refresh_from_db(fields=["membership_revision"])
    return dataset


@transaction.atomic
def merge_graph_nodes(
    *,
    key: str,
    source: str,
    target: str,
    provenance: Mapping[str, str],
    expected_revision: UUID,
    operation: str = "merge",
) -> GenreGraphDataset:
    """Absorb ``source`` into ``target`` as one revision; attributions follow the retirement.

    Idempotent: a merge already applied returns the dataset without writing.
    """
    require_graph_write_context()
    try:
        dataset = GenreGraphDataset.objects.select_for_update().get(pk=key)
    except GenreGraphDataset.DoesNotExist as error:
        raise GraphRevisionConflict(f"Graph dataset does not exist: {key}") from error
    if expected_revision != dataset.revision:
        raise GraphRevisionConflict(f"Graph revision changed for {key}; reload before merging nodes")
    current = load_stored_graph(current_payload(dataset), key=key)
    merged = current.merged(source, target, provenance, operation=operation)
    if merged is current:
        return dataset
    return replace_graph(
        key=key,
        payload=merged.to_payload(),
        expected_revision=expected_revision,
        retirements={source: {"target": target, "provenance": dict(provenance)}},
    )


@contextmanager
def graph_read_snapshot():
    """Materialize response data inside one outermost read-only snapshot."""
    nested = getattr(connection, "graph_snapshot_depth", 0)
    if connection.vendor != "postgresql":
        raise GraphValidationError("Reference graphs require PostgreSQL")
    if connection.in_atomic_block and not nested:
        raise GraphValidationError("Graph reads require an outermost REPEATABLE READ snapshot")
    if nested:
        yield
        return
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        connection.graph_snapshot_depth = nested + 1
        try:
            yield
        finally:
            connection.graph_snapshot_depth = nested


@contextmanager
def graph_read_transaction(*, key: str):
    """Read a dataset and its response data in the same snapshot.

    Call ``current_payload(dataset)`` inside the block for a payload consistent with the dataset.
    """
    with graph_read_snapshot():
        yield GenreGraphDataset.objects.get(pk=key)


@contextmanager
def graph_write_transaction(*, key: str, expected_revision: UUID):
    """Lock datasets in key order after the consumer source gate, before tracks."""
    with transaction.atomic():
        require_graph_write_context()
        dataset = GenreGraphDataset.objects.select_for_update().get(pk=key)
        if dataset.revision != expected_revision:
            raise GraphRevisionConflict(f"Graph revision changed for {key}; reload before writing tracks")
        yield dataset


@transaction.atomic
def restore_graph(
    *, key: str, revision: UUID, expected_revision: UUID, retirements: Mapping | None = None
) -> GenreGraphDataset:
    archived = GenreGraphRevision.objects.get(dataset_id=key, revision=revision)
    load_stored_graph(archived.payload, key=key)
    return replace_graph(
        key=key, payload=archived.payload, expected_revision=expected_revision, retirements=retirements
    )


def effective_attributions(*, key: str) -> QuerySet:
    """Active attributions of a dataset; a track holds at most one node per dataset."""
    return GenreGraphAttribution.objects.filter(dataset_id=key, node__is_active=True)


def selected_attributions(
    *,
    node: GenreGraphNode,
    scope: GraphScope | str = GraphScope.EXTENDED,
    include_descendants: bool = True,
) -> QuerySet:
    """Attributions behind ``select_tracks``: those of ``node`` or, by default, its descendants.

    Issues no query until evaluated. Empty for an inactive node and for the expressions
    scope without descendants. Callers filter tracks on ``values("track_id")``.
    """
    try:
        scope = GraphScope(scope)
    except ValueError:
        raise GraphValidationError(f"Invalid selection scope {scope} for {node.identity}") from None
    attributions = effective_attributions(key=node.dataset_id)
    if not node.is_active or (scope == GraphScope.EXPRESSIONS and not include_descendants):
        return attributions.none()
    if include_descendants:
        descendants = GenreGraphAccess.objects.filter(
            dataset_id=node.dataset_id, ancestor_id=node.pk, scope=scope
        ).values("descendant_id")
        return attributions.filter(node_id__in=descendants)
    return attributions.filter(node_id=node.pk)


def select_tracks(
    tracks: QuerySet,
    *,
    node: GenreGraphNode,
    scope: GraphScope | str = GraphScope.EXTENDED,
    include_descendants: bool = True,
) -> QuerySet:
    """Tracks attributed to ``node`` or, by default, to any of its descendants.

    Issues no query until evaluated. The node must be read in the same snapshot that
    evaluates the result (see ``graph_read_snapshot``); an inactive node selects nothing.
    """
    attributions = selected_attributions(node=node, scope=scope, include_descendants=include_descendants)
    if not node.is_active or (GraphScope(scope) == GraphScope.EXPRESSIONS and not include_descendants):
        return tracks.none()
    return tracks.filter(pk__in=attributions.values("track_id"))


def tracks_needing_refinement(tracks: QuerySet, *, key: str) -> QuerySet:
    attributions = effective_attributions(key=key).filter(node__is_umbrella=True)
    return tracks.filter(pk__in=attributions.values("track_id"))
