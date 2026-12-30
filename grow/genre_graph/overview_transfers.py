"""Automatic overview replacement: Gold decides a `LOCAL:region-*` overview is replaced by one Wikidata overview, on the
curation it read. Grow applies that only while the live curation rows naming the source or the target are still the
ones it read, checked under the curation write lock before any write."""

import json
from collections import Counter
from collections.abc import Mapping
from typing import Any

from django.core.exceptions import ValidationError
from django.db.models import Q
from the_music_tree_genre_graph import GraphValidationError
from the_music_tree_grow_contracts.curation_lists import (
    CURATION_LISTS,
    GENRE_ALIAS_LIST,
    ITEM_ID_COLUMNS,
)

from grow.curation.edges import edge_rules
from grow.curation.essential_songs import LIST_NAME as ESSENTIAL_SONGS_LIST
from grow.curation.export_snapshot import curation_export_body, resolve_export_places
from grow.curation.rows import KEY_SEPARATOR, InvalidRow
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.GenreEdgeRule import GenreEdgeRule

OVERVIEW_REPLACEMENT_PREFIX = "gold:overview-replacement:"
OVERVIEW_REPLACEMENT_RATIONALE = "unique Wikidata overview anchored on the same geographic entity"
EDGE_SECTION = "edges"
EDGE_KEY_COLUMNS = ("decision_id",)
OVERVIEW_RESOLUTIONS_LIST = "synthetic_overview_resolutions"


def overview_replacements(retirements: Mapping[str, dict[str, Any]]) -> dict[str, str]:
    """Source -> target of the automatic replacements. The namespace is validated before this runs."""
    return {
        source: decision["target"]
        for source, decision in retirements.items()
        if decision["provenance"]["decisionId"].startswith(OVERVIEW_REPLACEMENT_PREFIX)
    }


def curated_overview_replacements(retirements: Mapping[str, dict[str, Any]], export: CurationExport) -> dict[str, str]:
    """Return Gold's retained targets only for explicit replacements still backed by the exported rule."""
    candidates = {
        source: decision["target"]
        for source, decision in retirements.items()
        if source.startswith("LOCAL:region-")
        and "operation" not in decision
        and decision["target"] is not None
        and decision["provenance"]["decisionId"].startswith(f"{OVERVIEW_RESOLUTIONS_LIST}:{source}:")
    }
    if not candidates or export.snapshot is None:
        return {}
    exported = {
        row["item_id"]: row
        for row in export.snapshot.get(OVERVIEW_RESOLUTIONS_LIST, [])
        if row["item_id"] in candidates and row["action"] == "replace"
    }
    return {
        entry.key: candidates[entry.key]
        for entry in CurationEntry.objects.filter(list_name=OVERVIEW_RESOLUTIONS_LIST, key__in=exported)
        if entry.csv_row == exported[entry.key]
    }


def _key(section: str, row: dict[str, Any]) -> str:
    columns = EDGE_KEY_COLUMNS if section == EDGE_SECTION else CURATION_LISTS[section].key
    return KEY_SEPARATOR.join(str(row[column]) for column in columns)


def _touching(body: Mapping[str, Any], identities: frozenset[str]) -> Counter[tuple[str, str, str]]:
    """The rows naming an identity in an item column, as (section, key, row); a row that appears, disappears or
    changes in any column is a difference, whatever its position."""
    rows: Counter[tuple[str, str, str]] = Counter()
    for section, section_rows in body.items():
        if not isinstance(section_rows, list):
            continue
        for row in section_rows:
            if any(row.get(column) in identities for column in ITEM_ID_COLUMNS):
                rows[(section, _key(section, row), json.dumps(row, sort_keys=True))] += 1
    return rows


def _pair_of(row: dict[str, Any], transfers: Mapping[str, str]) -> tuple[str, str]:
    touched = {row.get(column) for column in ITEM_ID_COLUMNS}
    # Every compared row names a source or a target: `_touching` selected it for those identities.
    return next((source, target) for source, target in transfers.items() if source in touched or target in touched)


def check_overview_transfers(retirements: Mapping[str, dict[str, Any]], export: CurationExport) -> None:
    """Refuses the automatic replacements when the live curation differs from the export they were decided on, for
    the rows naming their sources or targets. Unrelated edits pass. Call under the curation write lock, before writes."""
    transfers = overview_replacements(retirements)
    if not transfers:
        return
    if export.snapshot is None or export.genre_alias_revisions is None:
        raise GraphValidationError(
            f"Overview replacements need the full curation export they were decided on, which "
            f"{export.exported_on.isoformat()} does not carry"
        )
    live, live_revisions = curation_export_body()
    identities = frozenset(transfers) | frozenset(transfers.values())
    # Resolved like the live rows: a redirect published since the export is not an edit.
    exported_rows = _touching(resolve_export_places(export.snapshot), identities)
    live_rows = _touching(live, identities)
    diverging = [*(exported_rows - live_rows).keys(), *(live_rows - exported_rows).keys()]
    for section, key, row in exported_rows | live_rows:
        if section == GENRE_ALIAS_LIST and export.genre_alias_revisions.get(key) != live_revisions.get(key):
            diverging.append((section, key, row))
    if diverging:
        section, key, row = min(diverging, key=lambda change: (change[0], change[1]))
        source, target = _pair_of(json.loads(row), transfers)
        raise GraphValidationError(
            f"Overview replacement {source} -> {target} refused: {section} {key!r} changed since the curation export "
            f"{export.exported_on.isoformat()} it was decided on; export again and decide again"
        )


def _essential_entries(item_id: str) -> list[CurationEntry]:
    return sorted(
        CurationEntry.objects.filter(list_name=ESSENTIAL_SONGS_LIST, key__startswith=f"{item_id}{KEY_SEPARATOR}"),
        key=lambda entry: int(entry.values["position"]),
    )


def _mbid(entry: CurationEntry) -> str:
    return entry.key.split(KEY_SEPARATOR)[1]


def _move_song_genres(source: str, target: str, actor: Any) -> None:
    for entry in list(CurationEntry.objects.filter(list_name="song_genre", values__genre_item_id=source)):
        CurationEntry.objects.update_instance(entry, actor=actor, values={**entry.values, "genre_item_id": target})


def _move_aliases(source: str, target: str, label: str, actor: Any) -> None:
    aliases = list(CurationEntry.objects.filter(list_name=GENRE_ALIAS_LIST, values__target_item_id=source))
    for alias in aliases:
        CurationEntry.objects.update_instance(
            alias, actor=actor, values={**alias.values, "target_item_id": target, "wikidata_genre_name": label}
        )


def _move_essential_songs(source: str, target: str, actor: Any) -> bool:
    """The target keeps its order and entries; the source's songs it lacks follow, in the source's order."""
    sources = _essential_entries(source)
    if not sources:
        return False
    targets = _essential_entries(target)
    held = {_mbid(entry) for entry in targets}
    incoming = []
    for entry in sources:
        CurationEntry.objects.delete_instance(entry, actor=actor)
        if _mbid(entry) not in held:
            held.add(_mbid(entry))
            incoming.append(entry)
    for position, entry in enumerate([*targets, *incoming], start=1):
        if entry.key.startswith(f"{target}{KEY_SEPARATOR}"):
            if int(entry.values["position"]) != position:
                CurationEntry.objects.update_instance(entry, actor=actor, values={**entry.values, "position": position})
        else:
            CurationEntry.objects.create(
                actor=actor,
                list_name=ESSENTIAL_SONGS_LIST,
                key=f"{target}{KEY_SEPARATOR}{_mbid(entry)}",
                values={**entry.values, "position": position},
                reason=entry.reason,
            )
    return True


def move_essential_songs(transfers: Mapping[str, str], *, actor: Any = None) -> dict[str, str]:
    """Return the transfers that had entries to move: the songs of any other source must stay on its row."""
    return {
        source: target for source, target in sorted(transfers.items()) if _move_essential_songs(source, target, actor)
    }


def _move_edges(source: str, target: str, actor: Any) -> None:
    rules = sorted(
        edge_rules().filter(Q(item_id=source) | Q(target_item_id=source)),
        key=lambda rule: (rule.relation, rule.item_id, rule.target_item_id),
    )
    for rule in rules:
        item_id = target if rule.item_id == source else rule.item_id
        target_item_id = target if rule.target_item_id == source else rule.target_item_id
        if item_id == target_item_id:
            raise GraphValidationError(
                f"Overview replacement {source} -> {target} refused: the {rule.relation} edge from {rule.item_id} "
                f"to {rule.target_item_id} would become a loop"
            )
        # The target's own rule wins over an identical one projected from the source, whatever its reason.
        twin = edge_rules().filter(relation=rule.relation, item_id=item_id, target_item_id=target_item_id).first()
        if twin is not None:
            if twin.action != rule.action:
                raise GraphValidationError(
                    f"Overview replacement {source} -> {target} refused: {rule.relation} {item_id} -> {target_item_id} "
                    f"is {rule.action} from the source and {twin.action} on the target"
                )
            GenreEdgeRule.objects.delete_instance(rule, actor=actor)
            continue
        refused = f"Overview replacement {source} -> {target} refused"
        try:
            GenreEdgeRule.objects.update_instance(
                rule,
                actor=actor,
                keep_overview_placement=True,
                # The import's graph, not yet stored, is what makes the target an overview.
                known_overviews=frozenset({target}),
                item_id=item_id,
                target_item_id=target_item_id,
            )
        except ValidationError as error:
            raise GraphValidationError(f"{refused}: {'; '.join(error.messages)}") from error
        except InvalidRow as error:
            raise GraphValidationError(f"{refused}: {'; '.join(error.errors.values())}") from error


def _refuse_broken_rule_set(touched: set[str], sources: set[str]) -> None:
    from grow.curation.rule_set import find_rule_set_violations, involving

    violations = involving(find_rule_set_violations(CurationEntry.objects.all(), edge_rules()), touched)
    # A source being merged is declared nowhere until the admin merge writes its rule, later in the same transaction.
    violations = [v for v in violations if not (v.kind == "undeclared_local" and v.items <= sources)]
    if violations:
        raise GraphValidationError(f"Overview replacement refused: {violations[0].message}")


def apply_overview_transfers(
    transfers: Mapping[str, str], target_labels: Mapping[str, str], *, actor: Any = None
) -> set[str]:
    """Moves the live references of each source onto its target, under the curation write lock and inside the import's
    transaction. Returns the targets whose essential songs changed. The import calls `check_overview_transfers` first,
    since it applies decisions taken on an export; the admin merge works on the live rows under the lock and doesn't.
    `target_labels` names each target from the incoming graph: the alias catalogue published before this import may
    not hold a target it has just created."""
    if not transfers:
        return set()
    if set(transfers) & set(transfers.values()):
        raise GraphValidationError("Overview replacement refused: a target is itself replaced")
    changed_targets: set[str] = set()
    for source, target in sorted(transfers.items()):
        _move_song_genres(source, target, actor)
        _move_aliases(source, target, target_labels[target], actor)
        if _move_essential_songs(source, target, actor):
            changed_targets.add(target)
        _move_edges(source, target, actor)
    _refuse_broken_rule_set(set(transfers) | set(transfers.values()), set(transfers))
    return changed_targets
