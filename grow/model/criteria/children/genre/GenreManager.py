import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from functools import partial
from typing import TYPE_CHECKING, Any
from uuid import UUID

from django.contrib.contenttypes.models import ContentType
from django.contrib.postgres.expressions import ArraySubquery
from django.contrib.postgres.search import TrigramWordSimilarity
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import CharField, Count, Exists, F, OuterRef, Q, QuerySet, TextField
from django.db.models.functions import Cast, Coalesce, JSONObject
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_genre_kit.criteria.children.genre.AbstractGenreManager import AbstractGenreManager
from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide
from the_music_tree_genre_kit.criteria.CriteriaTreeName import CriteriaTreeName
from the_music_tree_genre_kit.criteria.Fields import Fields
from the_music_tree_grow_contracts.curation_lists import (
    ADDITION_LISTS,
    EXCLUDED_GENRE_LISTS,
    GENERATED_ID_PREFIXES,
    GENRE_ALIAS_LIST,
    GLOBAL_ROOTS_LIST,
    ITEM_ID_COLUMNS,
)

from grow.curation.admin_rules import admin_provenance, invalid, upsert_admin_rule
from grow.curation.edges import (
    classification_asserts,
    edge_rules,
    find_edge_parent_rule,
    find_edge_rules,
    global_parents,
)
from grow.curation.local_genres import GENERATED_OVERVIEW_PREFIX
from grow.curation.rows import (
    EDGES_FILE,
    KEY_SEPARATOR,
    POP_SIDE_LIST,
    InvalidRow,
    find_item_rules,
    lock_writes,
)
from grow.curation.rule_set import MERGE_LIST, global_parent_map, known_kinds
from grow.genre_graph.models import CLASSIFICATION_SCOPE, GenreClosure
from grow.genre_music.source_gate import lock_catalogue_sources
from grow.genre_music.views import bulk_genre_views_count, genre_views_count
from grow.model.criteria.GenreTmtIdRedirect import GenreTmtIdRedirect
from grow.model.curation.CurationEntry import CurationEntry
from grow.model.curation.CurationEntryManager import OverviewLabelClash, deferred_overview_labels
from grow.model.curation.CurationExport import CurationExport
from grow.model.curation.CurationReviewItem import CurationReviewItem
from grow.model.curation.CurationSyncState import CurationSyncState
from grow.model.curation.GenreEdgeRule import GenreEdgeRule
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry
from grow.search.trigram import fold_query, match_rank

from ...Criteria import Criteria
from ...CriteriaManager import CriteriaManager

if TYPE_CHECKING:
    from .Genre import Genre

# Extension point: add future required root labels here (see ARCHITECTURE.md).
REQUIRED_ROOT_GENRE_NAMES: frozenset[str] = frozenset({"Mainstream Pop"})
# The lists whose rows an overview merge moves to the target; any other row naming the source blocks it.
OVERVIEW_MERGE_MOVED_LISTS = frozenset({"song_genre", GENRE_ALIAS_LIST, "essential_songs"})
# The length of `Criteria.genre_graph_id`, which holds a `LOCAL:` id once the node is imported.
ITEM_ID_MAX_LENGTH = 255


class PendingGenreNotFound(Exception):
    """No pending genre creation has this item id."""


class PendingGenreInUse(Exception):
    """The pending genre creation can't be cancelled; the message says why."""


class GenreManager(AbstractGenreManager, CriteriaManager):
    model: Genre

    def _is_required_root(self, instance: Genre) -> bool:
        from grow.genre_graph.models import GenreClassificationRoot

        return (
            instance.name in REQUIRED_ROOT_GENRE_NAMES
            and GenreClassificationRoot.objects.filter(genre_id=instance.pk).exists()
        )

    def _lock(self, instance: Genre) -> None:
        instance.is_manually_edited = True
        instance.save(update_fields=["is_manually_edited"])

    @staticmethod
    def _is_wikidata_item(instance: Genre) -> bool:
        """App-created genres (no wikidata_id) and the pipeline's synthetic `LOCAL:` items aren't in the Wikidata
        tree the curation lists apply to, so the lock alone keeps their edits. `essential_songs` is the exception:
        its rows are a genre's whole list, which curation writes and overview transfers rebuild from them alone."""
        return instance.wikidata_id is not None and instance.wikidata_id.startswith("Q")

    @staticmethod
    def _is_pipeline_item(instance: Genre) -> bool:
        """Wikidata items and the curated `LOCAL:` nodes: the ids the pipeline's edge rules can name."""
        return instance.wikidata_id is not None

    @staticmethod
    def _is_local_item(instance: Genre) -> bool:
        return instance.wikidata_id is not None and instance.wikidata_id.startswith("LOCAL:")

    def _mint_local_id(self, name: str) -> str:
        slug = re.sub(
            r"[^a-z0-9]+", "-", unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
        )
        slug = slug.strip("-") or "genre"
        # The generated prefixes are reserved; the bare word would reach one through its numeric suffix.
        if any(f"LOCAL:{slug}-".startswith(prefix) for prefix in GENERATED_ID_PREFIXES):
            slug = f"genre-{slug}"
        taken = set(
            CurationEntry.objects.filter(list_name__in=(*ADDITION_LISTS, GLOBAL_ROOTS_LIST)).values_list(
                "key", flat=True
            )
        )

        def with_suffix(suffix: str) -> str:
            # A trailing `-` left by the cut is refused by the item id pattern.
            return f"LOCAL:{slug[: ITEM_ID_MAX_LENGTH - len('LOCAL:') - len(suffix)].rstrip('-')}{suffix}"

        candidate, n = with_suffix(""), 1
        while candidate in taken or self.filter(wikidata_id=candidate).exists():
            n += 1
            candidate = with_suffix(f"-{n}")
        return candidate

    def declare_genre(self, name: str, parent_uuid: UUID, actor: Any) -> str:
        """Declares a genre under a global genre as curation only, for the next graph import to create; returns its
        item id. Must run in a transaction, so a refused placement drops the addition too."""
        lock_catalogue_sources(using=self.db)
        # Before the checks: the graph import takes the same lock.
        lock_writes(CurationEntry.objects.all())
        self._check_new_genre_name(name)
        parent = self.filter(uuid=parent_uuid).select_related("graph_node").first()
        if (
            parent is None
            or parent.tree_name != CriteriaTreeName.GLOBAL
            or parent.is_excluded
            or parent.graph_node is None
            or not parent.graph_node.is_active
        ):
            raise self._invalid("parent", "The parent must be a global genre of the reference graph, not excluded")
        item_id = self._mint_local_id(name)
        upsert_admin_rule(
            "genre_additions",
            {"item_id": item_id, "is_overview": False, "label": name},
            actor,
            provenance=admin_provenance(actor, "genre-addition"),
        )
        self._place_global_by_id(item_id, parent.genre_graph_id, actor)
        return item_id

    def _check_new_genre_name(self, name: str) -> None:
        pending = CurationEntry.objects.filter(list_name="genre_additions", values__label__iexact=name)
        pending_ids = set(pending.values_list("key", flat=True))
        imported_ids = set(self.filter(wikidata_id__in=pending_ids).values_list("wikidata_id", flat=True))
        # Case-insensitive: the unique constraint covers only rows without a graph node, so an imported genre is
        # protected by this check alone.
        if Criteria.objects.filter(name__iexact=name).exists() or pending_ids - imported_ids:
            raise self._invalid("name", "An object this name already exists")

    def imported_item_ids(self, item_ids: Iterable[str]) -> set[str]:
        """Those of the pipeline item ids an existing genre already carries."""
        ids = set(item_ids)
        if not ids:
            return set()
        rows = self.filter(Q(wikidata_id__in=ids) | Q(genre_graph_id__in=ids)).values_list(
            "wikidata_id", "genre_graph_id"
        )
        return ids & {value for row in rows for value in row}

    def cancel_declared_genre(self, item_id: str, actor: Any) -> None:
        """Drops a genre declaration no import has created or can still create. Must run in a transaction."""
        lock_catalogue_sources(using=self.db)
        lock_writes(CurationEntry.objects.all())
        entry = CurationEntry.objects.filter(list_name="genre_additions", key=item_id).first()
        if entry is None or entry.values.get("is_overview"):
            raise PendingGenreNotFound
        if self.imported_item_ids([item_id]):
            raise PendingGenreInUse(
                "This genre is already imported: exclude it, or merge it with a genre_merges curation entry"
            )
        placement = find_edge_parent_rule(item_id)
        other_edges = find_edge_rules(item_id).exclude(pk=placement.pk if placement else None)
        other_entries = find_item_rules(CurationEntry.objects.all(), item_id).exclude(pk=entry.pk)
        if other_edges.exists() or other_entries.exists():
            raise PendingGenreInUse("Other curation rules name this genre: remove them first")
        # An import of an export holding the declaration would create a genre nothing declares anymore.
        exports = CurationExport.objects.filter(snapshot__genre_additions__contains=[{"item_id": item_id}])
        applied_export_on = CurationSyncState.load().applied_export_on
        if applied_export_on is not None:
            exports = exports.filter(exported_on__gt=applied_export_on)
        if exports.exists():
            raise PendingGenreInUse("A pipeline run already read this genre: wait for its import")
        self._delete_item_rules(item_id, actor)

    @staticmethod
    def _delete_item_rules(
        item_id: str, actor: Any, after_edge: Callable[[GenreEdgeRule], None] = lambda _: None
    ) -> None:
        """Deletes a `LOCAL:` item's edges, then its addition, accepted root and essential songs."""
        for rule in list(find_edge_rules(item_id)):
            GenreEdgeRule.objects.delete_instance(rule, actor=actor)
            after_edge(rule)
        for entry in list(
            CurationEntry.objects.filter(
                Q(key=item_id, list_name__in=[*ADDITION_LISTS, GLOBAL_ROOTS_LIST])
                | Q(key__startswith=f"{item_id}{KEY_SEPARATOR}", list_name="essential_songs")
            )
        ):
            CurationEntry.objects.delete_instance(entry, actor=actor)

    def _lock_curation_writes(self, actor: Any) -> None:
        """Admin edits upsert curation rules after writing genre rows, and those writes take the source gate by
        trigger: take the gate, then the curation write lock, before them (see `lock_catalogue_sources`)."""
        if actor is not None:
            lock_catalogue_sources(using=self.db)
            lock_writes(CurationEntry.objects.all())

    @staticmethod
    def _invalid(field_name: str, message: str) -> AppValidationException:
        return invalid(field_name, message)

    def _upsert_rule(self, instance: Genre, list_name: str, actor: Any, **row: str) -> None:
        """Mirrors an admin edit of a wikidata item into the curation list the pipeline reads, so the next import
        reproduces it instead of only skipping the locked row."""
        if not self._is_wikidata_item(instance):
            return
        row = {"item_id": instance.wikidata_id, **row}
        upsert_admin_rule(list_name, row, actor)

    def _place_global(self, instance: Genre, parent_item_id: str | None, actor: Any) -> None:
        """Mirrors an admin global placement of a pipeline item: under a parent (a classification assert) or as an
        accepted root (the `global_roots` list). A global genre has one parent at most, so each replaces the other,
        and the parent the reference graph gives it is prohibited, or the sources would bring it back."""
        if not self._is_pipeline_item(instance):
            return
        former = self._graph_parents(instance.wikidata_id) if parent_item_id is not None else frozenset()
        self._place_global_by_id(instance.wikidata_id, parent_item_id, actor, former=former)

    @staticmethod
    def _graph_parents(item_id: str) -> frozenset[str]:
        """The item's parents in the reference graph; none before the first import or for an item it doesn't hold."""
        from grow.genre_graph.models import GenreClassificationParent

        # The published projection of the graph's parents: reparsing the payload per request was far slower.
        return frozenset(
            GenreClassificationParent.objects.filter(
                child__genre_graph_id=item_id,
                child__graph_node__is_overview=False,
                parent__graph_node__is_overview=False,
            ).values_list("parent__genre_graph_id", flat=True)
        )

    @staticmethod
    def _place_global_by_id(
        item_id: str, parent_item_id: str | None, actor: Any, *, former: frozenset[str] = frozenset()
    ) -> None:
        roots = CurationEntry.objects.filter(list_name=GLOBAL_ROOTS_LIST, key=item_id)
        asserts = list(classification_asserts().filter(item_id=item_id))
        try:
            if parent_item_id is None:
                kinds = known_kinds(CurationEntry.objects.all(), {rule.target_item_id for rule in asserts})
                # Memberships of overviews stay; a root has no classification under a genre.
                for rule in asserts:
                    if kinds.get(rule.target_item_id) != "overview":
                        GenreEdgeRule.objects.delete_instance(rule, actor=actor)
                upsert_admin_rule(
                    GLOBAL_ROOTS_LIST,
                    {"item_id": item_id, "decision_id": f"grow-admin:root:{item_id}", "decision_source": "grow-admin"},
                    actor,
                )
                return
            for root in roots:
                CurationEntry.objects.delete_instance(root, actor=actor)
            replaced = {global_parent_map(CurationEntry.objects.all(), asserts).get(item_id)} - {parent_item_id, None}
            for rule in asserts:
                if rule.target_item_id in replaced:
                    GenreEdgeRule.objects.delete_instance(rule, actor=actor)
            GenreEdgeRule.objects.upsert(
                GenreEdgeRule.Relation.CLASSIFICATION,
                item_id,
                parent_item_id,
                action=GenreEdgeRule.Action.ASSERT,
                reason=f"grow admin edit by {actor.profile.pseudo}",
                actor=actor,
            )
            for former_item_id in sorted(former - {parent_item_id}):
                GenreEdgeRule.objects.upsert(
                    GenreEdgeRule.Relation.CLASSIFICATION,
                    item_id,
                    former_item_id,
                    action=GenreEdgeRule.Action.PROHIBIT,
                    reason=f"grow-admin: reparented to {parent_item_id}",
                    actor=actor,
                )
        except InvalidRow as e:
            message = next(iter(e.errors.values()))
            raise invalid("parent", f"Can't record this placement of {item_id}: {message}") from e
        except ValidationError as e:
            raise invalid("parent", f"Can't record this placement of {item_id}: {'; '.join(e.messages)}") from e

    def _reparent_target(self, instance: Genre, parent: Genre | None) -> str | None:
        """The parent item id of an admin reparent (None for a root), or a 400 when no edge can express it."""
        parent_excluded = parent is not None and parent.is_excluded
        if instance.is_excluded or parent_excluded:
            message = "An excluded genre can't be reparented or be a new parent; the pipeline prunes it"
        elif parent is None:
            return None
        elif parent.tree_name != CriteriaTreeName.GLOBAL:
            message = "A regional or excluded genre can't become a new parent"
        elif not self._is_pipeline_item(parent):
            message = "A genre unknown to curation can't become a new parent; it has no item id a rule can name"
        else:
            return parent.wikidata_id
        raise self._invalid("parent", message)

    def _requested_parent(self, instance: Genre, parent: Any) -> Genre | None:
        if parent is None:
            return None
        if parent.pk == instance.pk:
            raise AppValidationException(
                field_name="parent",
                message="A criteria cannot be its own parent",
                field_validation_error_code=FieldValidationErrorCode.SELF_REFERENCE,
            )
        genre = self.filter(pk=parent.pk).first()
        if genre is None:
            raise self._invalid("parent", "A parent must have the same type")
        return genre

    def _reparent(self, instance: Genre, parent: Any, *, side: str | None, actor: Any) -> None:
        """Writes the new parent into the curation; the published graph follows at the next import."""
        from grow.curation.placement import Placements

        parent = self._requested_parent(instance, parent)
        if instance.tree_name != CriteriaTreeName.GLOBAL:
            published = self._published_parent_ids(instance)
            if (parent is None and not published) or (parent is not None and parent.pk in published):
                return
            # The new parent may be a regional overview or a regional genre, which grow can't tell apart.
            raise self._invalid(
                "parent", "Regional genres can't be reparented here; edit the regional curation lists instead"
            )
        if actor is None:
            raise ValueError("Reparenting a genre writes curation rules, which need an actor")
        placements = Placements()
        item_id = instance.wikidata_id
        current = placements.get([item_id])[item_id] if item_id else None
        if current is not None:
            if parent is None and current.is_root:
                return
            if parent is not None and parent.wikidata_id and placements.resolve(parent.wikidata_id) in current.parents:
                return
        parent_item_id = self._reparent_target(instance, parent)
        if parent_item_id is not None:
            if item_id and placements.is_placed_under(parent_item_id, item_id):
                raise AppValidationException(
                    field_name="parent",
                    message="Cannot reference a descendant of the object.",
                    field_validation_error_code=FieldValidationErrorCode.ANCESTOR_REFERENCE,
                )
            if self._is_required_root(instance):
                self._raise_required_roots_missing([instance.name])
        if side == CriteriaSide.POP:
            raise self._invalid("parent", "A pop-side genre can't be reparented; set its side to core first")
        if current is None:
            raise self._invalid(
                "parent", "A genre unknown to curation can't be reparented; it has no item id a rule can name"
            )
        old_names = self._item_names(current.parents)
        self._place_global(instance, parent_item_id, actor)
        instance.is_unaccepted_root = False
        instance.save(update_fields=["is_unaccepted_root"])
        self._lock(instance)
        HistoryEntry.objects.record(
            instance,
            action=HistoryAction.PARENT_CHANGED,
            actor=actor,
            old_value=old_names,
            new_value=parent.name if parent else None,
        )

    @staticmethod
    def _published_parent_ids(instance: Genre) -> set[UUID]:
        from grow.genre_graph.models import GenreClassificationParent

        return set(GenreClassificationParent.objects.filter(child_id=instance.pk).values_list("parent_id", flat=True))

    def _item_names(self, item_ids: frozenset[str]) -> str | None:
        """The names of the genres these items stand for; an item no import has created yet keeps its id."""
        names = {}
        rows = self.filter(Q(genre_graph_id__in=item_ids) | Q(wikidata_id__in=item_ids))
        for graph_id, wikidata_id, name in rows.values_list("genre_graph_id", "wikidata_id", Fields.NAME_INTERNAL):
            names[graph_id if graph_id in item_ids else wikidata_id] = name
        return ", ".join(sorted(names.get(item_id, item_id) for item_id in item_ids)) or None

    def _on_created(self, instance: Genre, *, actor: Any = None) -> None:
        super()._on_created(instance, actor=actor)
        if actor is not None:
            self._lock(instance)
        HistoryEntry.objects.record(instance, action=HistoryAction.CREATED, actor=actor)

    def _on_renamed(self, instance: Genre, *, old_name: str, actor: Any = None) -> None:
        if actor is not None:
            instance.has_name_conflict = False
            instance.save(update_fields=["has_name_conflict"])
            self._lock(instance)
            if instance.genre_graph_id and instance.graph_node.is_overview:
                upsert_admin_rule(
                    "label_overrides", {"item_id": instance.genre_graph_id, "display_label": instance.name}, actor
                )
            else:
                self._upsert_rule(instance, "label_overrides", actor, display_label=instance.name)
            if self._is_local_item(instance):
                self._relabel_addition(instance, actor)
        HistoryEntry.objects.record(
            instance, action=HistoryAction.RENAMED, actor=actor, old_value=old_name, new_value=instance.name
        )

    @staticmethod
    def _relabel_addition(instance: Genre, actor: Any) -> None:
        entry = CurationEntry.objects.filter(list_name="genre_additions", key=instance.wikidata_id).first()
        # An overview keeps its "music of ..." label: the Silver step rejects any other.
        if entry is not None and not entry.values.get("is_overview"):
            upsert_admin_rule("genre_additions", {**entry.row, "label": instance.name}, actor)

    def _release_local_items(self, instances: list[Genre], actor: Any) -> None:
        """Deleting a curated `LOCAL:` node splices it out of the edge rules like the kit does for the rows: its
        children's edges move to its parent item (or the accepted root), and its own edges and addition go."""
        if actor is None:
            return
        gone = {i.wikidata_id for i in instances if self._is_local_item(i)}
        # Snapshot before any deletion: a chain of deleted nodes splices to the nearest surviving ancestor.
        parent_of = {item: parent for item, parent in global_parents().items() if item in gone}

        def survivor(item_id: str) -> str | None:
            parent = parent_of.get(item_id)
            while parent in gone:
                parent = parent_of.get(parent)
            return parent

        # A regional child's classification under a deleted node is only dropped: it is not a global placement.
        regional_items = set(self.filter(tree_name=CriteriaTreeName.REGIONAL).values_list("wikidata_id", flat=True))

        def splice(rule: GenreEdgeRule, item_id: str) -> None:
            places_child = (
                rule.target_item_id == item_id
                and rule.relation == GenreEdgeRule.Relation.CLASSIFICATION
                and rule.action == GenreEdgeRule.Action.ASSERT
                and rule.item_id not in gone | regional_items
            )
            if places_child:
                self._place_global_by_id(rule.item_id, survivor(item_id), actor)

        for item_id in sorted(gone):
            self._delete_item_rules(item_id, actor, partial(splice, item_id=item_id))

    def _on_side_changed(self, instance: Genre, *, old_side: str, actor: Any = None) -> None:
        if actor is not None:
            self._lock(instance)
            self._write_pop_side_rule(instance, actor)
        HistoryEntry.objects.record(
            instance,
            action=HistoryAction.SIDE_CHANGED,
            actor=actor,
            old_value=old_side,
            new_value=instance.side or CriteriaSide.CORE,
        )

    def _write_pop_side_rule(self, instance: Genre, actor: Any) -> None:
        """Unlike the wikidata lists, the pop-side list applies to the gold tree, so `LOCAL:` grouping nodes count."""
        from grow.genre_graph.parents import classification_links

        root = classification_links([instance.pk]).roots.get(instance.pk)
        root_item_id = root and self.filter(pk=root["uuid"]).values_list("wikidata_id", flat=True).first()
        if instance.tree_name != CriteriaTreeName.GLOBAL or instance.wikidata_id is None or root_item_id is None:
            return
        if instance.side == CriteriaSide.POP:
            self._refuse_pending_move(instance.wikidata_id, root_item_id)
            row = {"root_item_id": root_item_id, "pop_child_item_id": instance.wikidata_id}
            upsert_admin_rule(POP_SIDE_LIST, row, actor)
            return
        entries = CurationEntry.objects.filter(
            list_name=POP_SIDE_LIST, key=KEY_SEPARATOR.join((root_item_id, instance.wikidata_id))
        )
        for entry in entries:
            CurationEntry.objects.delete_instance(entry, actor=actor)

    def _refuse_pending_move(self, item_id: str, root_item_id: str) -> None:
        """A pop-side rule must match the tree the next import builds, not only the published one."""
        from grow.curation.placement import Placements

        placements = Placements()
        placed = placements.get([item_id, root_item_id])
        if placed[item_id].parents != {placements.resolve(root_item_id)} or placed[root_item_id].parents:
            raise self._invalid(
                "side", 'side="pop" needs the pending reparent of this genre or of its root to be published first'
            )

    def assert_required_roots_present(self) -> None:
        from grow.genre_graph.models import GenreClassificationRoot

        existing_root_names = set(
            self.filter(pk__in=GenreClassificationRoot.objects.values("genre_id"), is_excluded=False).values_list(
                "_name", flat=True
            )
        )
        missing_root_names = sorted(REQUIRED_ROOT_GENRE_NAMES - existing_root_names)
        if missing_root_names:
            self._raise_required_roots_missing(missing_root_names)

    @staticmethod
    def _raise_required_roots_missing(missing_root_names: list[str]) -> None:
        names = ", ".join(f'"{name}"' for name in missing_root_names)
        raise AppValidationException(
            field_name="name",
            message=f"A root genre named {names} is required.",
            field_validation_error_code=FieldValidationErrorCode.DEPENDENCY_MISSING,
        )

    def set_essential_songs(self, genre: Genre, songs: list[Any]) -> None:
        """The one writer of a genre's ordered essential songs: positions are 1..n in `songs` order."""
        through = self.model.essential_songs.through
        with transaction.atomic(using=self.db):
            through.objects.using(self.db).filter(genre=genre).delete()
            through.objects.using(self.db).bulk_create(
                [through(genre=genre, song=song, position=position) for position, song in enumerate(songs, start=1)]
            )

    def _refuse_redirect_targets(self, instances: list[Genre]) -> None:
        # A redirect that resolves to a deleted genre would dangle, and PROTECT would surface as a 500.
        redirected = sorted(
            GenreTmtIdRedirect.objects.using(self.db)
            .filter(genre_id__in=[genre.pk for genre in instances])
            .values_list("tmt_id", flat=True)
        )
        if redirected:
            raise self._invalid(
                "genre", f"Can't delete a genre that absorbed another: {', '.join(redirected)} still redirects to it"
            )

    def _refuse_graph_genres(self, instances: list[Genre]) -> None:
        # Mirrors the 0132 trigger, which would otherwise surface as an unhandled IntegrityError (500) after the splice writes.
        bound = sorted(
            genre.name for genre in self.filter(pk__in=[genre.pk for genre in instances], graph_node__isnull=False)
        )
        if bound:
            raise self._invalid(
                "genre",
                f"Can't delete a genre bound to the reference graph: {', '.join(bound)}. "
                "Exclude it instead, or merge it with a genre_merges curation entry",
            )

    @transaction.atomic
    def delete_instance(self, instance: Genre, actor: Any = None) -> None:
        lock_catalogue_sources(using=self.db)
        instance.refresh_from_db(using=self.db)
        self._refuse_redirect_targets([instance])
        self._refuse_graph_genres([instance])
        self._lock_curation_writes(actor)
        self._release_local_items([instance], actor)
        super().delete_instance(instance, actor=actor)

    @transaction.atomic
    def delete_instances(self, instances: Iterable[Genre], actor: Any = None) -> None:
        instances = list(instances)
        lock_catalogue_sources(using=self.db)
        self._refuse_redirect_targets(instances)
        self._refuse_graph_genres(instances)
        self._lock_curation_writes(actor)
        self._release_local_items(instances, actor)
        content_type = ContentType.objects.get_for_model(self.model)
        root_required = any(self._is_required_root(i) for i in instances)
        HistoryEntry.objects.bulk_create(
            HistoryEntry(
                content_type=content_type,
                content_uuid=instance.pk,
                action=HistoryAction.DELETED,
                actor=actor,
                old_value=instance.name,
            )
            for instance in instances
        )
        super().delete_instances(instances, actor=actor)
        if root_required:
            self.assert_required_roots_present()

    def _repoint_tracks(self, source_pks: set[Any], target_pk: Any | None) -> None:
        # A song is attributed only through `set_song_genre`, which needs an active graph node, and `_refuse_graph_genres`
        # already refused the graph-bound genres being deleted. A song still attributed to one here means the attribution
        # and the graph disagree: fail, so the delete rolls back instead of moving the song.
        attributed = self._songs_of_genres(source_pks).count()
        if attributed:
            raise RuntimeError(f"{attributed} song(s) still attributed to the genres being deleted")

    @transaction.atomic
    def exclude_instance(self, instance: Genre, category: str, actor: Any = None) -> Genre:
        """Soft-remove a wikidata-backed genre: excluded from the visible tree, protected from
        re-creation/deletion by the next pipeline import, unlike a real DELETE (see
        `AbstractGenreCriteria.is_excluded`)."""
        self._lock_curation_writes(actor)
        was_required_root = self._is_required_root(instance)
        instance.is_excluded = True
        instance.save(update_fields=["is_excluded"])
        # Only a Wikidata item gets an exclusion rule, so only its edges can conflict with one.
        if actor is not None and self._is_wikidata_item(instance):
            rule = find_edge_parent_rule(instance.wikidata_id)
            if rule is not None:
                raise self._invalid(
                    "category",
                    f"Remove the {rule.relation} edge {rule.item_id} -> {rule.target_item_id} first; "
                    "it references this genre",
                )
            self._upsert_rule(instance, EXCLUDED_GENRE_LISTS[category], actor)
        if was_required_root:
            self.assert_required_roots_present()
        HistoryEntry.objects.record(instance, action=HistoryAction.EXCLUDED, actor=actor)
        return instance

    def get_name_conflict_groups(self) -> list[dict[str, Any]]:
        """Groups each import-flagged genre (named `"<base> (<wikidata_id>)"`, see the genre kit's
        `_disambiguate_conflicting_names`) with every genre whose name is its base name."""
        flagged = list(self.filter(has_name_conflict=True))
        base_names = {genre.pk: genre.name.removesuffix(f" ({genre.wikidata_id})") for genre in flagged}
        groups: dict[str, dict[str, Any]] = {}
        for genre in flagged:
            base_name = base_names[genre.pk]
            groups.setdefault(base_name.lower(), {"name": base_name, "genres": []})["genres"].append(genre)
        for group in groups.values():
            group["genres"] = [
                *self.filter(_name__iexact=group["name"]).exclude(pk__in=base_names),
                *group["genres"],
            ]
        return sorted(groups.values(), key=lambda group: group["name"].lower())

    @transaction.atomic
    def validate_name_conflict_group(self, names: dict[Any, str], actor: Any = None) -> None:
        """Applies the admin's final `names` (uuid -> name) to a conflict group and marks each of its
        flagged genres as reviewed: renamed ones via `_on_renamed`, unchanged ones here."""
        self._lock_curation_writes(actor)
        genres = {genre.uuid: genre for genre in self.filter(uuid__in=names)}
        missing = [str(uuid) for uuid in names if uuid not in genres]
        if missing:
            raise AppValidationException(
                field_name=missing[0],
                message="Genre not found",
                field_validation_error_code=FieldValidationErrorCode.REFERENCE_INVALID,
            )
        # The unique-name constraint spans the whole criteria table, case-insensitively.
        base_model = (self.model._meta.get_parent_list() or [self.model])[-1]
        taken = {
            name.lower()
            for name in base_model._base_manager.all()
            .exclude(pk__in=[genre.pk for genre in genres.values()])
            .values_list("_name", flat=True)
        }
        for uuid, name in names.items():
            if name.lower() in taken:
                raise AppValidationException(
                    field_name=str(uuid),
                    message=f'The name "{name}" is already used',
                    field_validation_error_code=FieldValidationErrorCode.NAME_DUPLICATE,
                )
            taken.add(name.lower())
        # Park renamed rows on their uuid first, so names can be swapped within the group without
        # tripping the unique-name constraint mid-loop.
        # The labels are judged once the batch is final: a swap passes through intermediate states that clash.
        try:
            with deferred_overview_labels():
                for uuid, name in names.items():
                    if name != genres[uuid].name:
                        self.filter(pk=genres[uuid].pk).update(_name=str(uuid))
                for uuid, name in names.items():
                    genre = genres[uuid]
                    if name != genre.name:
                        self.update_instance(genre, actor=actor, name=name)
                    elif genre.has_name_conflict:
                        genre.has_name_conflict = False
                        genre.save(update_fields=["has_name_conflict"])
                        self._lock(genre)
                        HistoryEntry.objects.record(genre, action=HistoryAction.NAME_CONFLICT_RESOLVED, actor=actor)
        except InvalidRow as e:
            message = f"Can't record this edit in label_overrides: {e.errors['display_label']}"
            if isinstance(e, OverviewLabelClash):
                # The refused entry is a genre of this group: its row is the one the admin must change.
                owner = next((g for g in genres.values() if e.key in (g.genre_graph_id, g.wikidata_id)), None)
                if owner is not None:
                    raise AppValidationException(
                        field_name=str(owner.uuid),
                        message=message,
                        field_validation_error_code=FieldValidationErrorCode.NAME_DUPLICATE,
                    ) from e
            raise invalid("display_label", message) from e

    def get_unaccepted_roots(self) -> list[Genre]:
        return list(self.filter(is_unaccepted_root=True, is_excluded=False).order_by("_name"))

    @transaction.atomic
    def accept_roots(self, uuids: list[Any], actor: Any = None) -> None:
        self._lock_curation_writes(actor)
        genres = {genre.uuid: genre for genre in self.filter(uuid__in=uuids, is_unaccepted_root=True)}
        missing = [str(uuid) for uuid in uuids if uuid not in genres]
        if missing:
            raise AppValidationException(
                field_name=missing[0],
                message="Unaccepted root genre not found",
                field_validation_error_code=FieldValidationErrorCode.REFERENCE_INVALID,
            )
        for genre in genres.values():
            genre.is_unaccepted_root = False
            genre.save(update_fields=["is_unaccepted_root"])
            self._lock(genre)
            if actor is not None:
                self._place_global(genre, None, actor)
            HistoryEntry.objects.record(genre, action=HistoryAction.ROOT_ACCEPTED, actor=actor)

    @transaction.atomic
    def create(self, actor: Any = None, **kwargs) -> Genre:
        if "parent" in kwargs:
            raise TypeError("A genre's parent comes from the reference graph, not from the row")
        return super().create(actor=actor, **kwargs)

    @transaction.atomic
    def update_instance(self, instance: Genre, actor: Any = None, **kwargs) -> Genre:
        lock_catalogue_sources(using=self.db)
        self._lock_curation_writes(actor)
        was_required_root = self._is_required_root(instance)
        old_side = instance.side or CriteriaSide.CORE
        summary_changed = "summary" in kwargs and (kwargs["summary"] or "") != (instance.summary or "")
        essential_songs_changed = "essential_songs" in kwargs and [
            song.pk for song in kwargs["essential_songs"]
        ] != self._essential_track_pks(instance)
        if summary_changed:
            kwargs["summary_source_url"] = None
        if actor is not None and essential_songs_changed:
            self._write_essential_songs_rules(instance, kwargs["essential_songs"], actor)
        essential_songs = kwargs.pop("essential_songs", None)
        # Placed before the rename, so the history lists the parent change first.
        if "parent" in kwargs:
            side = kwargs.get("side", instance.side)
            self._reparent(instance, kwargs.pop("parent"), side=side, actor=actor)
        updated = super().update_instance(instance, actor=actor, **kwargs)
        if essential_songs is not None:
            self.set_essential_songs(updated, essential_songs)
        if (updated.side or CriteriaSide.CORE) != old_side:
            self._on_side_changed(updated, old_side=old_side, actor=actor)
        if actor is not None:
            if summary_changed:
                self._upsert_rule(updated, "summary_overrides", actor, summary=kwargs["summary"] or "")
            if summary_changed or essential_songs_changed:
                self._lock(updated)
        if was_required_root:
            self.assert_required_roots_present()
        return updated

    def _essential_track_pks(self, instance: Genre) -> list[Any]:
        through = self.model.essential_songs.through
        return list(through.objects.filter(genre=instance).order_by("position").values_list("song_id", flat=True))

    def _write_essential_songs_rules(self, instance: Genre, songs: list[Any], actor: Any) -> None:
        """The rows are the genre's whole ordered list: a row per song, and none left for dropped ones."""
        if not self._is_pipeline_item(instance):
            return
        missing = [song for song in songs if song.musicbrainz_recording_id is None]
        if missing:
            raise self._invalid(
                "essential_songs", f"{missing[0].title} has no MusicBrainz id, so no curation rule can name it"
            )
        kept = {str(song.musicbrainz_recording_id) for song in songs}
        stale = CurationEntry.objects.filter(
            list_name="essential_songs", key__startswith=f"{instance.wikidata_id}{KEY_SEPARATOR}"
        )
        for entry in stale:
            if entry.key.split(KEY_SEPARATOR)[1] not in kept:
                CurationEntry.objects.delete_instance(entry, actor=actor)
        for position, song in enumerate(songs, start=1):
            upsert_admin_rule(
                "essential_songs",
                {
                    "item_id": instance.wikidata_id,
                    "musicbrainz_recording_id": str(song.musicbrainz_recording_id),
                    "position": str(position),
                },
                actor,
            )

    @staticmethod
    def _songs_of_genres(genre_pks):
        from grow.model.song.Song import Song

        return Song.objects.filter(membership_genre__in=genre_pks)

    @staticmethod
    def _attributed_songs_count(source: Genre) -> int:
        """The songs a merge moves: the source node's attributions. A genre without a node has no effective song."""
        if source.graph_node_id is None:
            return 0
        return source.graph_node.attributions.count()

    def region_map_genres(self, item_ids: set[str]) -> QuerySet[Genre]:
        """Resolve published graph identities, with a fallback for genres that have never been graph-bound."""
        canonical = self.all()
        graph_match = canonical.filter(genre_graph_id=OuterRef("wikidata_id"))
        active = Q(genre_graph_id__isnull=False, graph_node__is_active=True)
        # A retired or hidden graph identity still owns its key.
        legacy = Q(genre_graph_id__isnull=True, graph_node__isnull=True, has_graph_match=False)
        # item_id is the graph id when set, else the Wikidata id, so one IN list covers both branches: the map sends
        # thousands of ids, and a second list doubled the query's compile and planning time.
        return (
            canonical.annotate(item_id=Coalesce("genre_graph_id", "wikidata_id", output_field=CharField()))
            .alias(has_graph_match=Exists(graph_match))
            .filter(active | legacy, item_id__in=item_ids)
        )

    def _hidden_genre_ids(self) -> QuerySet:
        """The genres reaching no declared root that are, or sit under, an unaccepted root."""
        from grow.genre_graph.parents import root_closures

        unaccepted = self.filter(is_unaccepted_root=True).values("pk")
        under = GenreClosure.objects.filter(scope=CLASSIFICATION_SCOPE, ancestor_id__in=unaccepted)
        return (
            self.filter(Q(pk__in=unaccepted) | Q(pk__in=under.values("descendant_id")))
            .exclude(pk__in=root_closures().values("descendant_id"))
            .values("pk")
        )

    def _exclude_hidden_genres(self, queryset: QuerySet) -> QuerySet:
        """Apply hidden-root checks to search matches instead of scanning the genre table in a nested query."""
        from grow.genre_graph.parents import root_closures

        unaccepted = self.filter(is_unaccepted_root=True).values("pk")
        under = GenreClosure.objects.filter(
            scope=CLASSIFICATION_SCOPE, ancestor_id__in=unaccepted, descendant_id=OuterRef("pk")
        )
        declared_root = root_closures().filter(descendant_id=OuterRef("pk"))
        return queryset.alias(
            _under_unaccepted_root=Exists(under), _reaches_declared_root=Exists(declared_root)
        ).exclude(Q(_reaches_declared_root=False) & (Q(is_unaccepted_root=True) | Q(_under_unaccepted_root=True)))

    @staticmethod
    def _classification_children_count(genre: Genre) -> int:
        from grow.genre_graph.models import GenreClassificationParent

        return GenreClassificationParent.objects.filter(parent_id=genre.pk).count()

    def region_lexicon(self, item_ids: set[str], merged_overviews: dict[str, str]) -> list[dict[str, Any]]:
        """The map's resolved genres for client-side search, excluding genres under an unaccepted root. A generated
        overview merged since the map was published also serves its target under its own id."""
        merged = {source: target for source, target in merged_overviews.items() if source in item_ids}
        rows = list(
            self.region_map_genres(item_ids | set(merged.values()))
            .exclude(pk__in=self._hidden_genre_ids())
            .values(
                "uuid",
                "item_id",
                "tree_name",
                "is_umbrella",
                name=F(Fields.NAME_INTERNAL),
                views_count=bulk_genre_views_count(),
            )
        )
        rows += [
            {**row, "item_id": source} for source, target in merged.items() for row in rows if row["item_id"] == target
        ]
        return sorted(rows, key=lambda row: (row["item_id"], str(row["uuid"])))

    def overview_merge_counts(self, source: Genre, target: Genre) -> dict[str, Any]:
        """What merging the generated overview `source` into `target` moves and what blocks it; a 400 when grow has
        no open proposal for that pair."""
        source_id = source.genre_graph_id
        if (
            source_id is None
            or not source_id.startswith(GENERATED_OVERVIEW_PREFIX)
            or source.graph_node is None
            or not source.graph_node.is_active
        ):
            raise self._invalid("genre", "Only an active generated LOCAL:region-<slug> overview can be merged")
        alert = CurationReviewItem.objects.filter(
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_SUPERSEDED, item_id=source_id
        ).first()
        if alert is None:
            raise self._invalid("genre", f"{source_id} has no open proposal to merge it into a Wikidata overview")
        candidates = alert.evidence.get("candidateItemIds")
        if candidates is None:
            raise self._invalid(
                "genre", f"The alert on {source_id} carries no candidates; run a full pipeline run and try again"
            )
        if target.graph_node is None or not target.graph_node.is_active:
            raise self._invalid("target", "The target must be an active genre of the reference graph")
        if target.genre_graph_id not in candidates:
            raise self._invalid("target", f"The target must be one of {', '.join(candidates)}")
        moved: Counter[str] = Counter()
        blocking = []
        naming = CurationEntry.objects.annotate(values_text=Cast("values", TextField())).filter(
            Q(key__contains=source_id) | Q(values_text__contains=source_id)
        )
        for entry in naming.order_by("list_name", "key"):
            row = entry.row
            columns = {column for column in ITEM_ID_COLUMNS if row.get(column) == source_id}
            if not columns:
                continue
            if entry.list_name in OVERVIEW_MERGE_MOVED_LISTS:
                moved[entry.list_name] += 1
            # A merge into the source is a chain, which both grow and Gold resolve.
            elif entry.list_name != MERGE_LIST or columns != {"target_item_id"}:
                blocking.append({"list_name": entry.list_name, "uuid": entry.uuid})
        edges = edge_rules().filter(Q(item_id=source_id) | Q(target_item_id=source_id)).count()
        if edges:
            moved[EDGES_FILE] = edges
        return {
            "songs": self._attributed_songs_count(source),
            "essential_songs": source.essential_songs.count(),
            "children": self._classification_children_count(source),
            "moved_rows": [{"list_name": name, "count": count} for name, count in sorted(moved.items())],
            "blocking_rows": blocking,
        }

    @transaction.atomic
    def merge_overview_instance(self, source: Genre, target: Genre, actor: Any) -> Genre:
        """Merges a generated `LOCAL:region-*` overview into one of the Wikidata overviews Gold proposed: the curation
        rows naming it, then the graph, move to the target at once, and the merge rule makes the next run keep it."""
        lock_catalogue_sources(using=self.db)
        self._lock_curation_writes(actor)
        # Re-read under the lock: an import may have retired either node while this request waited.
        source = self.select_related("graph_node").get(pk=source.pk)
        target = self.select_related("graph_node").get(pk=target.pk)
        blocking = self.overview_merge_counts(source, target)["blocking_rows"]
        if blocking:
            rows = ", ".join(f"{row['list_name']} {row['uuid']}" for row in blocking)
            raise self._invalid("genre", f"Remove the curation rows naming {source.genre_graph_id} first: {rows}")
        from grow.curation.essential_songs import apply_essential_songs
        from grow.genre_graph.overview_transfers import apply_overview_transfers
        from grow.genre_graph.service import merge_reference_genres, reference_graph_node_name

        source_id, target_id = source.genre_graph_id, target.genre_graph_id
        transferred = apply_overview_transfers(
            {source_id: target_id}, {target_id: reference_graph_node_name(target_id)}, actor=actor
        )
        provenance = admin_provenance(actor, "overview-merge")
        merge_reference_genres(source=source, target=target, provenance=provenance, operation="merge")
        upsert_admin_rule(
            "genre_merges",
            {"source_item_id": source_id, "target_item_id": target_id, "operation": "merge"},
            actor,
            provenance=provenance,
        )
        self.set_essential_songs(source, [])
        apply_essential_songs(sorted(transferred))
        target.refresh_from_db()
        CurationReviewItem.objects.filter(
            reason=CurationReviewItem.Reason.SYNTHETIC_OVERVIEW_SUPERSEDED, item_id=source_id
        ).delete()
        self._lock(target)
        return target

    def search(self, query: str, limit: int, tree_name: str | None = None) -> list[dict[str, Any]]:
        """Canonical genres of both trees (or of `tree_name`) whose folded name trigram-matches `query`, best first:
        exact, then prefix, then fuzzy, ties broken by similarity then genre views. One indexed query, no
        hydration. Genres under an unaccepted root are left out, like they are from the tree page."""
        # The projections import the genre model, which builds on this manager.
        from grow.genre_graph.parents import build_links, root_rows

        with transaction.atomic(savepoint=False), connection.cursor() as cursor:
            folded_query = fold_query(cursor, query)
            queryset = self._exclude_hidden_genres(
                self.filter(folded_name__trigram_word_similar=folded_query).exclude(
                    genre_graph_id__isnull=False, graph_node__is_active=False
                )
            )
            if tree_name is not None:
                queryset = queryset.filter(tree_name=tree_name)
            rows = list(
                queryset.values(
                    "uuid",
                    "wikidata_id",
                    "tmt_id",
                    "tree_name",
                    "is_umbrella",
                    name=F(Fields.NAME_INTERNAL),
                    views_count=genre_views_count(),
                    rank=match_rank("folded_name", folded_query),
                    score=TrigramWordSimilarity(folded_query, "folded_name"),
                    reached_roots=ArraySubquery(
                        root_rows()
                        .filter(descendant_id=OuterRef("uuid"))
                        .values(json=JSONObject(uuid="ancestor_id", name="root_name"))
                    ),
                ).order_by("-rank", "-score", "-views_count", "uuid")[:limit]
            )
        roots = build_links(
            [], [(row["uuid"], root["name"], UUID(root["uuid"])) for row in rows for root in row.pop("reached_roots")]
        ).roots
        return [{**row, "classification_root": roots.get(row["uuid"])} for row in rows]
