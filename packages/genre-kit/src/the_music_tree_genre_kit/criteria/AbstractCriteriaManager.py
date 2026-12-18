import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from django.db import IntegrityError, models, transaction
from django.db.models import QuerySet
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.translation import gettext as _
from the_music_tree_api_kit.commons_image.Fields import Fields as ImageFields
from the_music_tree_api_kit.commons_image.helpers import commons_image_kwargs
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_api_kit.public_standard_resource.StandardResourceManager import StandardResourceManager

from the_music_tree_genre_kit.base.bulk_mti import bulk_create_mti
from the_music_tree_genre_kit.base.constraint_violation import constraint_violated
from the_music_tree_genre_kit.serializer.model.criteria.input.Fields import Fields as InputFields
from the_music_tree_genre_kit.serializer.model.criteria.input.tree_import.Fields import Fields as TreeImportFields
from the_music_tree_genre_kit.track.Fields import Fields as TrackFields

from .AbstractCriteria import AbstractCriteria
from .children.genre.CriteriaScene import CriteriaScene
from .CriteriaSide import CriteriaSide
from .Fields import Fields
from .type.CriteriaType import CriteriaType

T = TypeVar("T", bound=AbstractCriteria)


@dataclass
class _TreeImportPlan:
    """What `AbstractCriteriaManager._plan_tree_with_keys` decided for one tree of an import run."""

    tree_name: str
    tree_data: list
    scoped_queryset: QuerySet
    protected_keys: set[str]
    pipeline_count_before: int
    run: Any
    new_instances: list = field(default_factory=list)
    matched_instances: list = field(default_factory=list)
    processed_keys: set[str] = field(default_factory=set)
    locked_umbrella_by_pk: dict = field(default_factory=dict)
    locked_scene_by_pk: dict = field(default_factory=dict)
    locked_image_by_pk: dict = field(default_factory=dict)
    stale_pks: set = field(default_factory=set)


class AbstractCriteriaManager(StandardResourceManager[T]):
    """
    Owns the pure tree-structure logic for criteria (root
    propagation, primary-parent track moves), plus the criteria-playlist
    orchestration around deletion (direct-track transfer to the criteria-less
    playlist) built on the sibling
    AbstractCriteriaPlaylistManager reached via `instance.criteria_playlist`.
    Side effects outside that (playlists, file metadata, etc.) are left to
    subclasses via the `_on_created`/`_on_parent_changed`/`_on_renamed`/
    `_on_tracks_genre_moved`/`_on_before_delete_many` hooks.

    Concrete subclasses must override `_get_criteria_type` to return the CriteriaType their model represents. A criteria type whose
    "direct tracks" aren't simply the ones in `TrackPlaylistRel` (e.g. Genre,
    where a track's leaf FK also propagates `TrackPlaylistRel` rows to
    ancestor playlists) must override `_get_direct_tracks`.
    """

    model: type[T]

    def _get_criteria_type(self) -> CriteriaType:
        """Hook: return the CriteriaType this manager's model represents. Must be overridden."""
        raise NotImplementedError

    def _primary_children(self, instance: T) -> QuerySet[T]:
        return self.filter(parent=instance)

    def _load_primary_graph(self, user_id: Any) -> tuple[dict[Any, Any], dict[Any, Any], dict[Any, list[Any]]]:
        """One load of the owner's parent graph: `(parent_by_pk, root_by_pk, parents_by_pk)`, where
        `parents_by_pk` lists each row's parent (zero or one)."""
        parent_by_pk: dict[Any, Any] = {}
        root_by_pk: dict[Any, Any] = {}
        for pk, parent_id, root_id in self.filter(user_id=user_id).values_list("pk", Fields.PARENT, Fields.ROOT):
            parent_by_pk[pk] = parent_id
            root_by_pk[pk] = root_id
        parents_by_pk: dict[Any, list[Any]] = {
            pk: [parent_id] if parent_id else [] for pk, parent_id in parent_by_pk.items()
        }
        return parent_by_pk, root_by_pk, parents_by_pk

    def _validate_parents(self, instance: T) -> None:
        """Fail fast on any broken parent invariant (see `AbstractCriteria`)."""
        parent = instance.parent
        if not parent:
            return

        def fail(message: str, code: FieldValidationErrorCode):
            raise AppValidationException(field_name=Fields.PARENT, message=message, field_validation_error_code=code)

        if instance.pk == parent.pk:
            fail(_("A criteria cannot be its own parent"), FieldValidationErrorCode.SELF_REFERENCE)
        if parent.type_id != instance.type_id:
            fail(_("A parent must have the same type"), FieldValidationErrorCode.REFERENCE_INVALID)
        if parent.is_descendant_of(instance):
            fail(_("A parent cannot be a descendant"), FieldValidationErrorCode.ANCESTOR_REFERENCE)

    def _primary_ascendants_by_pk(self, instance: T) -> dict[Any, T]:
        return {pk: ascendant for pk, (ascendant, _degree) in instance.primary_ascendants().items()}

    def _move_tracks_after_primary_parents_changed(self, instance: T, old_ascendants: dict[Any, T]) -> None:
        """
        Re-propagates the tracks in `instance`'s playlist after its primary parents changed:
        added to every gained ascendant's playlist, removed from every lost one unless the
        track still reaches it through another primary path (its genre's current lineage).
        Non-genre criteria have no track-to-criteria link, so lost ascendants always drop them.
        """
        from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks

        new_ascendants = self._primary_ascendants_by_pk(instance)
        gained_ids = new_ascendants.keys() - old_ascendants.keys()
        lost_ids = old_ascendants.keys() - new_ascendants.keys()
        if not gained_ids and not lost_ids:
            return

        playlist_manager = type(instance.criteria_playlist).objects
        tracks = list(playlist_manager.get_direct_tracks(instance.criteria_playlist).select_related("genre"))

        for ascendant_id in gained_ids:
            playlist_manager._bulk_prepend_track_rels(
                user=instance.user, playlist=new_ascendants[ascendant_id].criteria_playlist, tracks=tracks
            )

        if not lost_ids:
            return
        reached_ids_by_genre_id: dict[Any, set[Any]] = {}
        if instance.type_id == int(CriteriaTypePks.GENRE):
            for genre in {track.genre for track in tracks if track.genre_id}:
                reached_ids_by_genre_id[genre.pk] = {genre.pk, *genre.primary_ascendants()}
        for lost in (old_ascendants[pk] for pk in lost_ids):
            dropped_ids = [
                track.pk for track in tracks if lost.pk not in reached_ids_by_genre_id.get(track.genre_id, set())
            ]
            playlist_manager._delete_track_rels_and_fill_positions(
                instance=lost.criteria_playlist, tracks=playlist_manager.track_model.objects.filter(pk__in=dropped_ids)
            )

    def get_default_ordering(self) -> list[str]:
        return [Fields.NAME_INTERNAL]

    def _model_has_side_field(self) -> bool:
        """
        Whether this manager's model declares a `side` column. Only a concrete `Genre`
        subtype (via the `AbstractGenreCriteria` mixin) does -- `side` is no longer on
        the shared `AbstractCriteria` table, so this can't be assumed generically.
        """
        return any(field.name == Fields.SIDE for field in self.model._meta.get_fields())

    def _model_has_wikidata_id_field(self) -> bool:
        """
        Whether this manager's model declares a `wikidata_id` column. Only a concrete
        `Genre` subtype (via the `AbstractGenreCriteria` mixin) does -- tag-type criteria
        have no such notion of identity, so `import_criteria_tree`/`build_criteria_tree`
        fall back to the plain delete-and-recreate behavior for them.
        """
        return any(field.name == Fields.WIKIDATA_ID for field in self.model._meta.get_fields())

    def _model_has_manual_edit_fields(self) -> bool:
        """
        Whether this manager's model declares the `is_manually_edited`/`is_excluded`
        columns. Only a concrete `Genre` subtype (via `AbstractGenreCriteria`) does --
        without these, `import_criteria_tree` has no override state to respect.
        """
        return any(field.name == "is_manually_edited" for field in self.model._meta.get_fields())

    def _model_has_field(self, name: str) -> bool:
        return any(field.name == name for field in self.model._meta.get_fields())

    def _disambiguate_conflicting_names(self, user: Any, instances: list[T], excluded_pks: set[Any]) -> None:
        """
        Renames each of `instances` whose name (case-insensitively) is already taken by another
        of the user's criteria -- or by an earlier one of `instances` -- to `"<name> (<wikidata_id>)"`,
        flagging it `has_name_conflict` for admin review instead of failing the whole import on the
        unique-name constraint. `excluded_pks` are rows about to be deleted, whose names are free.
        """
        has_flag = self._model_has_field("has_name_conflict")
        # The unique-name constraint spans the shared base criteria table (tags too), not just this subtype.
        base_model = (self.model._meta.get_parent_list() or [self.model])[-1]
        taken = {
            name.lower()
            for name in base_model._base_manager.filter(user=user)
            .exclude(pk__in={c.pk for c in instances} | excluded_pks)
            .values_list(Fields.NAME_INTERNAL, flat=True)
        }
        for criteria in instances:
            conflict = criteria._name.lower() in taken
            if conflict:
                criteria._name = f"{criteria._name} ({criteria.wikidata_id})"
            if has_flag:
                criteria.has_name_conflict = conflict
            taken.add(criteria._name.lower())

    def _require_node_keys(self, nodes: list[dict]) -> None:
        """
        Every node in a wikidata_id-bearing model's import must carry a non-empty
        `id` (a real wikidata QID or a synthetic key) -- matching happens by key only,
        so a key-less node can never be found again on the next import, which is how
        NULL-id duplicates were created historically. Reject the whole payload rather
        than silently dropping or duplicating such a node.
        """
        for node in nodes:
            if not node.get(InputFields.ID):
                raise AppValidationException(
                    field_name=InputFields.ID,
                    message=_("Each node requires a wikidata_id or synthetic key"),
                    field_validation_error_code=FieldValidationErrorCode.REQUIRED,
                )
            self._require_node_keys(node.get(InputFields.CHILDREN) or [])

    def _node_keys(self, nodes: list[dict]) -> set[str]:
        keys: set[str] = set()
        for node in nodes:
            keys.add(node[InputFields.ID])
            keys |= self._node_keys(node.get(InputFields.CHILDREN) or [])
        return keys

    def _on_created(self, instance: T, *, actor: Any = None) -> None:
        """Hook: react to a newly created criteria. No-op by default."""

    def _on_bulk_created(self, instances: list[T], *, actor: Any = None) -> None:
        """Hook: react to a batch of criteria created by `import_criteria_tree`. No-op by default."""

    def _on_parent_changed(
        self, instance: T, *, old_parent: T | None, old_root: T, root_changed: bool, actor: Any = None
    ) -> None:
        """Hook: react to a criteria being reparented (and possibly re-rooted). No-op by default."""

    def _on_renamed(self, instance: T, *, old_name: str, actor: Any = None) -> None:
        """Hook: react to a criteria being renamed. No-op by default."""

    def _on_tracks_genre_moved(self, moves: dict[Any, Any], *, actor: Any = None) -> None:
        """
        Hook: react to the tracks of deleted criteria being re-pointed, by `delete_instances`. `moves` maps every
        deleted criteria's pk to the pk of its nearest surviving ancestor along `parent`, or `None` when none
        survives (the tracks become genreless). Runs before the tracks are updated, so they still point at the
        deleted rows and can be counted or listed. No-op by default.
        """

    def _get_direct_tracks(self, instance: T) -> QuerySet:
        """
        Tracks directly attached to `instance`'s own playlist (not via a
        descendant's ascendant-propagated `TrackPlaylistRel` row). Default is
        generic (TrackPlaylistRel-based); override for criteria types whose
        leaf FK propagates rows to ancestor playlists (e.g. Genre).
        """
        playlist_manager = type(instance.criteria_playlist).objects
        return playlist_manager.get_direct_tracks(instance.criteria_playlist)

    def _on_before_delete_many(self, instances: list[T], *, actor: Any = None) -> None:
        """
        Hook: react to `instances` about to be deleted by `delete_instances`. The surviving tree and the tracks and
        playlist rels are already reassigned, the rows themselves are still present. No-op by default.
        """

    @transaction.atomic
    def create(self, actor: Any = None, **kwargs) -> T:
        criteria_type = self._get_criteria_type()
        instance: T = super().create(type=criteria_type, **kwargs)
        self._validate_parents(instance)
        self._on_created(instance, actor=actor)
        return instance

    @transaction.atomic
    def update_instance(self, instance: T, actor: Any = None, **kwargs) -> T:
        old_root = instance.root
        old_parent = instance.parent
        old_name = instance.name
        old_ascendants = self._primary_ascendants_by_pk(instance)

        updated_instance: T = super().update_instance(instance, **kwargs)
        self._validate_parents(updated_instance)

        if old_parent != updated_instance.parent:
            self._move_tracks_after_primary_parents_changed(updated_instance, old_ascendants)
            root_changed = old_root != updated_instance.root
            if root_changed:
                self.update_children_root(criteria=updated_instance, new_root=updated_instance.root)

            self._on_parent_changed(
                updated_instance, old_parent=old_parent, old_root=old_root, root_changed=root_changed, actor=actor
            )

        if old_name != updated_instance.name:
            self._on_renamed(updated_instance, old_name=old_name, actor=actor)

        return updated_instance

    def delete_instance(self, instance: T, actor: Any = None) -> None:
        """Delete one criteria; see `delete_instances`."""
        self.delete_instances([instance], actor=actor)

    def delete_instances(self, instances: Iterable[T], actor: Any = None) -> None:
        """
        Delete criteria and handle tree relationships, as one set-based operation per owner.

        Each deleted criteria is spliced out of the tree: every surviving child gets the nearest surviving
        ancestor as its parent, across chains of deleted criteria, or becomes a root criteria when none
        survives. A deleted criteria's tracks move to its nearest surviving ancestor along
        `parent` (or become genreless), and leave the playlists of the ancestors they no longer reach. The
        number of queries depends on the number of criteria, never on the number of tracks.

        Non-tree side effects are left to `_on_tracks_genre_moved` and `_on_before_delete_many`.
        """
        by_user: dict[Any, dict[Any, T]] = defaultdict(dict)
        for instance in instances:
            by_user[instance.user_id][instance.pk] = instance
        with transaction.atomic():
            for user_id, stale_by_pk in by_user.items():
                self._delete_user_instances(user_id, stale_by_pk, actor=actor)

    def _delete_user_instances(self, user_id: Any, stale_by_pk: dict[Any, T], actor: Any = None) -> None:
        parent_by_pk, root_by_pk, parents_by_pk = self._load_primary_graph(user_id)
        # A row already gone from the database is a no-op, like `instance.delete()` on a deleted row.
        stale_by_pk = {pk: instance for pk, instance in stale_by_pk.items() if pk in parent_by_pk}
        if not stale_by_pk:
            return
        stale = set(stale_by_pk)

        new_parents = self._splice_stale_out(stale, parent_by_pk)
        self._write_spliced_tree(stale, parent_by_pk, root_by_pk, new_parents)

        playlist_model = self.model._meta.get_field("criteria_playlist").related_model
        playlist_manager = playlist_model.objects
        track_model = playlist_manager.track_model
        # `genre` lives on the shared base table: updating through a concrete child would first select every id.
        base_track_model = track_model._meta.get_field(TrackFields.GENRE).model

        target_by_stale: dict[Any, Any] = {}
        stale_root_by_stale: dict[Any, Any] = {}
        for pk in stale:
            current = pk
            while True:
                parent_pk = parent_by_pk[current]
                if parent_pk is None:
                    target_by_stale[pk], stale_root_by_stale[pk] = None, current
                    break
                if parent_pk not in stale:
                    target_by_stale[pk], stale_root_by_stale[pk] = parent_pk, None
                    break
                current = parent_pk

        tagged = set(
            base_track_model._base_manager.filter(genre__in=stale)
            .order_by()
            .values_list(TrackFields.GENRE, flat=True)
            .distinct()
        )

        ascendants_cache: dict[Any, set[Any]] = {}

        def ascendants_of(pk: Any) -> set[Any]:
            if pk not in ascendants_cache:
                found: set[Any] = set()
                frontier = [pk]
                while frontier:
                    frontier = [p for node in frontier for p in parents_by_pk[node] if p not in found]
                    found.update(frontier)
                ascendants_cache[pk] = found
            return ascendants_cache[pk]

        # Tracks moved to the target keep only the playlists of the target and its ascendants. Stale playlists
        # go with their criteria, except a stale root's: the transfer below reads it, and a track that keeps a
        # genre must already be out of it. A track's own stale group root keeps its rel, which the transfer moves.
        stale_roots = {pk for pk in stale_root_by_stale.values() if pk is not None}
        stales_by_lost: dict[Any, list[Any]] = defaultdict(list)
        for pk in tagged:
            target = target_by_stale[pk]
            kept = {target, *ascendants_of(target)} if target else set()
            lost = ascendants_of(pk) - kept - (stale - stale_roots) - {stale_root_by_stale[pk]}
            for lost_pk in lost:
                stales_by_lost[lost_pk].append(pk)
        if stales_by_lost:
            rel_model = playlist_manager.track_playlist_rel_model
            for playlist in playlist_model.objects.filter(criteria_id__in=list(stales_by_lost)).select_related("user"):
                removed = rel_model.objects.filter(
                    playlist=playlist, track__genre__in=stales_by_lost[playlist.criteria_id]
                ).delete()[0]
                if removed and playlist.criteria_id not in stale:
                    rel_model.objects.update_positions_to_fill_deleted_ones(playlist)

        for root_pk in {pk for pk in stale_root_by_stale.values() if pk is not None}:
            root = stale_by_pk[root_pk]
            moved_pks = [pk for pk, stale_root in stale_root_by_stale.items() if stale_root == root_pk]
            playlist_manager.transfer_direct_tracks_to_criterialess_playlist(
                direct_tracks=track_model.objects.filter(
                    models.Q(genre__in=moved_pks) | models.Q(pk__in=self._get_direct_tracks(root))
                ),
                criteria_playlist=root.criteria_playlist,
            )

        self._on_tracks_genre_moved(target_by_stale, actor=actor)
        pks_by_target: dict[Any, list[Any]] = defaultdict(list)
        for pk in tagged:
            pks_by_target[target_by_stale[pk]].append(pk)
        for target, pks in pks_by_target.items():
            base_track_model._base_manager.filter(genre__in=pks).update(genre_id=target, updated_on=Now())

        # Model-level tree state is updated before this hook runs: subclass hooks (e.g. playlist maintenance)
        # may re-derive fields from the criteria's current parent/root, so they need the post-reassignment state.
        self._on_before_delete_many(list(stale_by_pk.values()), actor=actor)

        self.filter(pk__in=stale).delete()

    @staticmethod
    def _splice_stale_out(stale: set[Any], parent_by_pk: dict[Any, Any]) -> dict[Any, Any]:
        """New parent (nearest surviving ancestor, `None` when none) of every surviving row whose parent is deleted."""

        def surviving_ancestor(pk: Any) -> Any:
            while pk in stale:
                pk = parent_by_pk[pk]
            return pk

        return {
            pk: surviving_ancestor(parent_pk)
            for pk, parent_pk in parent_by_pk.items()
            if pk not in stale and parent_pk in stale
        }

    def _write_spliced_tree(
        self,
        stale: set[Any],
        parent_by_pk: dict[Any, Any],
        root_by_pk: dict[Any, Any],
        new_parents: dict[Any, Any],
    ) -> None:
        """Persist `new_parents`: the parent and root columns."""
        if not new_parents:
            return
        new_parent_by_pk = {pk: new_parents.get(pk, parent) for pk, parent in parent_by_pk.items() if pk not in stale}
        new_root_by_pk: dict[Any, Any] = {}
        for start in new_parent_by_pk:
            path, current = [], start
            while current not in new_root_by_pk:
                parent_pk = new_parent_by_pk[current]
                if parent_pk is None:
                    new_root_by_pk[current] = current
                    break
                path.append(current)
                current = parent_pk
            for node in path:
                new_root_by_pk[node] = new_root_by_pk[current]

        changed = {
            pk
            for pk in new_parent_by_pk
            if new_parent_by_pk[pk] != parent_by_pk[pk] or new_root_by_pk[pk] != root_by_pk[pk]
        }
        rows = list(self.filter(pk__in=changed))
        now = timezone.now()
        for row in rows:
            row.parent_id, row.root_id, row.updated_on = new_parent_by_pk[row.pk], new_root_by_pk[row.pk], now
        self.bulk_update(rows, [Fields.PARENT, Fields.ROOT, Fields.UPDATED_ON], batch_size=500)

    def _delete_stale_instances(self, queryset: QuerySet[T], actor: Any = None) -> None:
        """
        Delete instances dropped from an imported tree through `delete_instances`, not a raw bulk `.delete()`:
        `Track.genre` is `on_delete=DO_NOTHING`, so a track still pointing at a deleted row would raise an
        unhandled `IntegrityError`. The tracks end up on the nearest surviving ancestor, or on the criteria-less
        playlist once a stale root is reached, exactly as repeated one-off deletes would leave them.
        """
        self.delete_instances(list(queryset), actor=actor)

    def get_roots(self, user: Any) -> QuerySet[T]:
        return self.filter(user=user, parent__isnull=True)

    def update_children_root(self, criteria: T, new_root: T):
        children = criteria.children.all()
        if children.exists():
            children.update(root=new_root)
            for child in children:
                self.update_children_root(child, new_root)

    def build_criteria_tree(self, user: Any, *, tree_name: str) -> list[dict]:
        """
        Builds a tree structure of the user's criteria in the given `tree_name`. Nesting follows `parent`; a node whose
        parent is outside this set is top-level.
        The structure follows the format:
        {
          "name": "Criteria name",
          "children": [
            {
              "name": "Child criteria name",
              "children": []
            }
          ]
        }
        """
        model_has_side_field = self._model_has_side_field()
        model_has_wikidata_id_field = self._model_has_wikidata_id_field()
        queryset = list(self.filter(user=user, tree_name=tree_name))
        queryset_pks = {criteria.pk for criteria in queryset}

        criteria_by_parent = {}
        for criteria in queryset:
            parent_id = criteria.parent_id if criteria.parent_id in queryset_pks else None
            if parent_id not in criteria_by_parent:
                criteria_by_parent[parent_id] = []
            criteria_by_parent[parent_id].append(criteria)

        def build_tree(parent_id):
            if parent_id not in criteria_by_parent:
                return []

            result = []
            for criteria in criteria_by_parent[parent_id]:
                node = {
                    InputFields.NAME_PUBLIC: criteria.name,
                    InputFields.CHILDREN: build_tree(criteria.pk),
                    InputFields.SIDE: criteria.side if model_has_side_field else None,
                }
                if model_has_wikidata_id_field:
                    node[InputFields.ID] = criteria.wikidata_id
                result.append(node)

            return result

        return build_tree(None)

    def import_criteria_tree(
        self, user: Any, data: dict, actor: Any = None, dry_run: bool = False, force: bool = False
    ) -> dict[str, Any]:
        """
        Imports one tree structure of criteria, replacing the rows of its tree; see `import_criteria_trees`.
        The input follows the format:
        {
          "tree_name": "global",
          "tree": [{"id": "Q1", "name": "Criteria name", "children": [{"id": "Q2", "name": "Child", "children": []}]}]
        }

        Returns `{"created_count", "updated_count", "deleted_count", "dry_run"}`.
        """
        if not data:
            return {"created_count": 0, "updated_count": 0, "deleted_count": 0, "dry_run": dry_run}
        results = self.import_criteria_trees(user, [data], actor=actor, dry_run=dry_run, force=force)
        return results[data[TreeImportFields.TREE_NAME]]

    @transaction.atomic
    def import_criteria_trees(
        self, user: Any, trees: list[dict], actor: Any = None, dry_run: bool = False, force: bool = False
    ) -> dict[str, dict[str, Any]]:
        """
        Imports the given trees of criteria as one run, each a payload as described in `import_criteria_tree`.

        Rows with `is_manually_edited=True` (Genre-only, see `AbstractGenreCriteria`) are
        still matched by key so their children keep importing normally, but their own
        `parent`/`_name`/`side`/`root` are left untouched -- an admin edit always wins over
        the next sync. Rows with `is_excluded=True` are skipped entirely (not updated, not
        recursed into) and are protected from the stale-deletion pass below, regardless of
        whether this import's tree still contains their key.

        On a wikidata_id-bearing model (Genre), every node must carry a non-empty `id` (a
        wikidata QID or a synthetic key) -- see `_require_node_keys` -- matching is by that
        key only, no name fallback. Each applied run records one `ImportRun` per tree; every
        row this run creates or updates gets `last_seen_run` set to its tree's, and the stale pass
        deletes only `source=pipeline` rows of the tree (not locked) that no tree of this run matched. A
        stale-deletion pass that would remove more than
        `settings.CRITERIA_TREE_IMPORT_STALE_DELETE_MAX_FRACTION` of a tree's existing pipeline rows
        is refused unless `force=True`. `dry_run=True` runs the whole plan-and-apply inside
        this transaction and then rolls it back, so the returned counts reflect what would
        happen without persisting anything.

        Each payload's `tree_name` is required: its import only matches and stamps rows of that tree and
        stale-deletes the ones missing from it. Node
        Node nesting alone defines `parent`; a node carrying parent refs is rejected as an unknown field.

        A node whose name is already taken (case-insensitively) by another of the user's
        criteria is imported as `"<name> (<id>)"` with `has_name_conflict=True` instead of
        failing the run -- see `_disambiguate_conflicting_names`.

        A node whose key is held only by an unlocked pipeline row of another tree, and is in no payload of that
        tree, moved between the trees: that row is moved into this tree rather than duplicated, so it keeps its pk,
        name and tracks. Importing both trees in one run is what makes a move in either direction safe: the
        trees' stale passes run once, after every move is known.

        The tracks of a matched row whose parent changed follow it: they join the playlists of the
        ascendants it gained and leave those it lost.

        Returns the counts of each tree by `tree_name`, as `{"created_count", "updated_count", "deleted_count", "dry_run"}`.
        """
        trees = [data for data in trees if data]
        tree_names = [data[TreeImportFields.TREE_NAME] for data in trees]
        if len(set(tree_names)) != len(tree_names):
            raise AppValidationException(
                field_name=TreeImportFields.TREE_NAME,
                message=_("A tree can only be imported once per run"),
                field_validation_error_code=FieldValidationErrorCode.DUPLICATE,
            )

        if not self._model_has_wikidata_id_field():
            results: dict[str, dict[str, Any]] = {}
            for data in trees:
                tree_name = data[TreeImportFields.TREE_NAME]
                self._delete_stale_instances(self.filter(user=user, tree_name=tree_name), actor=actor)
                results[tree_name] = self._import_tree_without_keys(
                    user=user, tree_data=data[TreeImportFields.TREE], actor=actor, tree_name=tree_name
                )
        else:
            results = self._import_trees_with_keys(
                user=user,
                trees=trees,
                actor=actor,
                force=force,
                model_has_manual_edit_fields=self._model_has_manual_edit_fields(),
            )

        for result in results.values():
            result["dry_run"] = dry_run
        if dry_run:
            transaction.set_rollback(True)
        return results

    def _import_tree_without_keys(self, user: Any, tree_data: list, actor: Any, tree_name: str) -> dict[str, Any]:
        """Tag-type criteria (no wikidata_id notion of identity): delete-and-recreate."""
        if not tree_data:
            return {"created_count": 0, "updated_count": 0, "deleted_count": 0}

        criteria_type = self._get_criteria_type()
        model_has_side_field = self._model_has_side_field()
        new_instances: list[T] = []

        def build(nodes, parent: T | None, root: T | None):
            for node in nodes:
                extra_kwargs = {Fields.SIDE: node.get(InputFields.SIDE)} if model_has_side_field else {}
                criteria = self.model(
                    user=user,
                    type=criteria_type,
                    parent=parent,
                    tree_name=tree_name,
                    **extra_kwargs,
                )
                pk = uuid.uuid4()
                criteria.uuid = pk
                criteria.pk = pk
                criteria._name = node.get(InputFields.NAME_PUBLIC)
                criteria.root = root if root is not None else criteria
                new_instances.append(criteria)
                if hasattr(criteria, "_validate_side_placement"):
                    criteria._validate_side_placement()
                build(node.get(InputFields.CHILDREN) or [], criteria, root if root is not None else criteria)

        build(tree_data, None, None)
        self._validate_scene_split(tree_data)
        self._validate_single_pop_child_per_root(new_instances)
        try:
            bulk_create_mti(new_instances, using=self.db)
        except IntegrityError as e:
            self._raise_for_known_constraint(e)
        self._finish_import(new_instances, actor=actor)
        return {"created_count": len(new_instances), "updated_count": 0, "deleted_count": 0}

    def _validate_scene_split(self, tree_data: list[dict]) -> None:
        """A node with a scene child holds exactly two children: one commercial and one underground.

        Walks the imported tree itself rather than the planned instances: parents are only resolved
        afterwards, and a locked row keeps its stored parent whatever the tree says.
        """
        if not self._model_has_field(Fields.SCENE):
            return

        def check(nodes: list[dict], parent_name: str) -> None:
            scenes = [node.get(InputFields.SCENE) for node in nodes]
            if any(scenes) and sorted(scene or "" for scene in scenes) != [
                CriteriaScene.COMMERCIAL,
                CriteriaScene.UNDERGROUND,
            ]:
                names = ", ".join(str(node.get(InputFields.NAME_PUBLIC)) for node in nodes)
                raise self.model.scene_split_exception(parent_name, names)  # type: ignore[attr-defined]
            for node in nodes:
                check(node.get(InputFields.CHILDREN) or [], str(node.get(InputFields.NAME_PUBLIC)))

        check(tree_data, "the tree root")

    def _validate_single_pop_child_per_root(self, planned_instances: list[T]) -> None:
        if not self._model_has_side_field():
            return
        roots_with_pop_child: set[Any] = set()
        for criteria in planned_instances:
            if getattr(criteria, Fields.SIDE) != CriteriaSide.POP:
                continue
            if criteria.root_id in roots_with_pop_child:
                raise self.model.second_pop_child_exception()  # type: ignore[attr-defined]
            roots_with_pop_child.add(criteria.root_id)

    def _raise_for_known_constraint(self, error: IntegrityError) -> None:
        if constraint_violated(error, "non_empty_name"):
            raise AppValidationException(
                field_name=Fields.NAME_PUBLIC,
                message=_("Name cannot be empty"),
                field_validation_error_code=FieldValidationErrorCode.NAME_EMPTY,
            )
        if constraint_violated(error, "unique_name_per_user"):
            raise AppValidationException(
                field_name=Fields.NAME_PUBLIC,
                message=_("A criteria name is already used"),
                field_validation_error_code=FieldValidationErrorCode.NAME_DUPLICATE,
            )
        image_constraint = f"{self.model._meta.app_label}_genre_image_complete"
        if constraint_violated(error, image_constraint):
            raise AppValidationException(
                field_name=InputFields.IMAGE,
                message=_("An image needs a url, a page url and a license, or none of them"),
                field_validation_error_code=FieldValidationErrorCode.REFERENCE_INVALID,
            )
        # Let other database integrity errors propagate to be handled as system errors
        raise error

    def _plan_tree_with_keys(
        self,
        user: Any,
        tree_name: str,
        tree_data: list,
        foreign_keys: set[str],
        model_has_manual_edit_fields: bool,
    ) -> _TreeImportPlan:
        """Matches the nodes of one tree to existing rows and builds the rows to create, without writing anything
        but the tree's `ImportRun`. `foreign_keys` are the keys of the other trees imported in the same run: a row
        holding one stays in its tree, as that tree's payload matches it."""
        from .children.genre.CriteriaSource import CriteriaSource
        from .import_run.ImportRun import ImportRun

        scoped_queryset = self.filter(user=user, tree_name=tree_name)
        existing_by_key: dict[str, T] = {
            criteria.wikidata_id: criteria for criteria in scoped_queryset if criteria.wikidata_id
        }
        # Rows imported before nodes carried a key: adopted by name, then keyed.
        legacy_by_name: dict[str, T] = {
            criteria.name.lower(): criteria
            for criteria in scoped_queryset.filter(
                wikidata_id__isnull=True, source=CriteriaSource.PIPELINE, is_manually_edited=False
            )
        }
        # A key held by an unlocked pipeline row of another tree moved between trees: that row is adopted, keeping
        # its pk (and what references it) and freeing its name, which a namesake created here would otherwise have
        # to suffix until the other tree's next import deletes the old row.
        movable_candidates = list(
            self.filter(
                user=user,
                wikidata_id__in=self._node_keys(tree_data) - existing_by_key.keys() - foreign_keys,
                source=CriteriaSource.PIPELINE,
                is_manually_edited=False,
                is_excluded=False,
            ).exclude(tree_name=tree_name)
        )
        # Locked descendants are skipped by their tree's imports, so only the old row's delete (which splices them
        # onto its parent and re-roots them) can repair their parent/root: such a row is left to that path.
        candidate_pks = {criteria.pk for criteria in movable_candidates}
        parent_by_pk, _root_by_pk, _parents_by_pk = self._load_primary_graph(getattr(user, "pk", None))
        ancestors_of_locked: set[Any] = set()
        for locked_pk in self.filter(user=user, is_manually_edited=True).values_list("pk", flat=True):
            node = parent_by_pk[locked_pk]
            while node is not None:
                if node in candidate_pks:
                    ancestors_of_locked.add(node)
                node = parent_by_pk[node]
        movable_by_key: dict[str, T] = {
            criteria.wikidata_id: criteria for criteria in movable_candidates if criteria.pk not in ancestors_of_locked
        }

        plan = _TreeImportPlan(
            tree_name=tree_name,
            tree_data=tree_data,
            scoped_queryset=scoped_queryset,
            protected_keys=(
                {key for key, criteria in existing_by_key.items() if criteria.is_excluded}
                if model_has_manual_edit_fields
                else set()
            ),
            pipeline_count_before=scoped_queryset.filter(source=CriteriaSource.PIPELINE).count(),
            run=ImportRun.objects.create(user=user),
        )

        criteria_type = self._get_criteria_type()
        model_has_side_field = self._model_has_side_field()
        model_has_unaccepted_root_field = self._model_has_field(Fields.IS_UNACCEPTED_ROOT)
        model_has_umbrella_field = self._model_has_field(Fields.IS_UMBRELLA)
        model_has_scene_field = self._model_has_field(Fields.SCENE)
        model_has_description_fields = self._model_has_field(Fields.DESCRIPTION)
        model_has_image_fields = self._model_has_field(ImageFields.IMAGE_URL)
        run = plan.run

        def build(nodes, parent: T | None, root: T | None):
            for node in nodes:
                extra_kwargs = {Fields.SIDE: node.get(InputFields.SIDE)} if model_has_side_field else {}
                if model_has_unaccepted_root_field:
                    extra_kwargs[Fields.IS_UNACCEPTED_ROOT] = bool(node.get(InputFields.IS_UNACCEPTED_ROOT))
                if model_has_umbrella_field:
                    extra_kwargs[Fields.IS_UMBRELLA] = bool(node.get(InputFields.IS_UMBRELLA))
                if model_has_scene_field:
                    extra_kwargs[Fields.SCENE] = node.get(InputFields.SCENE)
                if model_has_description_fields:
                    for field_name in (Fields.SUMMARY, Fields.DESCRIPTION, Fields.SUMMARY_SOURCE_URL):
                        extra_kwargs[field_name] = node.get(field_name) or None
                if model_has_image_fields:
                    extra_kwargs.update(commons_image_kwargs(node.get(InputFields.IMAGE)))
                node_name = node.get(InputFields.NAME_PUBLIC)
                key = node[InputFields.ID]
                matched_criteria = existing_by_key.get(key)
                if matched_criteria is None:
                    matched_criteria = legacy_by_name.pop(node_name.lower(), None)
                    if matched_criteria is not None:
                        matched_criteria.wikidata_id = key
                if matched_criteria is None:
                    matched_criteria = movable_by_key.pop(key, None)
                    if matched_criteria is not None:
                        matched_criteria.tree_name = tree_name

                if matched_criteria is not None and model_has_manual_edit_fields and matched_criteria.is_excluded:
                    # Admin-excluded: keep it (and its subtree) out of this import entirely.
                    continue

                plan.processed_keys.add(key)
                is_locked = False
                if matched_criteria is not None:
                    criteria: T = matched_criteria
                    is_locked = model_has_manual_edit_fields and criteria.is_manually_edited
                    if is_locked and model_has_umbrella_field:
                        plan.locked_umbrella_by_pk[criteria.pk] = extra_kwargs[Fields.IS_UMBRELLA]
                    if is_locked and model_has_scene_field:
                        plan.locked_scene_by_pk[criteria.pk] = extra_kwargs[Fields.SCENE]
                    if is_locked and model_has_image_fields:
                        plan.locked_image_by_pk[criteria.pk] = {name: extra_kwargs[name] for name in ImageFields.ALL}
                    if not is_locked:
                        criteria.parent = parent
                        for field_name, value in extra_kwargs.items():
                            setattr(criteria, field_name, value)
                        criteria._name = node_name
                        criteria.root = root if root is not None else criteria
                        criteria.last_seen_run = run
                    plan.matched_instances.append(criteria)
                else:
                    criteria = self.model(
                        user=user,
                        type=criteria_type,
                        parent=parent,
                        wikidata_id=key,
                        tree_name=tree_name,
                        **extra_kwargs,
                    )
                    # Pre-generate the PK ourselves (rather than relying on the field's
                    # `default=uuid.uuid4`): for an MTI model the PK and the inherited
                    # base-table `uuid` are two distinct Python attributes and must be
                    # forced to the same value, since plain construction defaults each
                    # independently.
                    pk = uuid.uuid4()
                    criteria.uuid = pk
                    criteria.pk = pk
                    criteria._name = node_name
                    criteria.root = root if root is not None else criteria
                    criteria.source = CriteriaSource.PIPELINE
                    criteria.last_seen_run = run
                    plan.new_instances.append(criteria)

                if hasattr(criteria, "_validate_side_placement"):
                    criteria._validate_side_placement()

                children = node.get(InputFields.CHILDREN) or []
                if children:
                    # A locked row's own root wasn't touched above (it may not even match
                    # this branch's tree-walk root, if an admin moved it elsewhere) -- recurse
                    # using its real current root so descendants land under the right tree.
                    child_root = criteria.root if is_locked else (root if root is not None else criteria)
                    build(children, criteria, child_root)

        build(tree_data, None, None)
        self._validate_scene_split(tree_data)
        self._validate_single_pop_child_per_root(plan.matched_instances + plan.new_instances)
        return plan

    def _import_trees_with_keys(
        self,
        user: Any,
        trees: list[dict],
        actor: Any,
        force: bool,
        model_has_manual_edit_fields: bool,
    ) -> dict[str, dict[str, Any]]:
        from django.conf import settings

        from .children.genre.CriteriaSource import CriteriaSource
        from .import_run.ImportRun import ImportRun

        payload_keys: dict[str, set[str]] = {}
        for data in trees:
            self._require_node_keys(data[TreeImportFields.TREE])
            payload_keys[data[TreeImportFields.TREE_NAME]] = self._node_keys(data[TreeImportFields.TREE])

        plans = [
            self._plan_tree_with_keys(
                user,
                data[TreeImportFields.TREE_NAME],
                data[TreeImportFields.TREE],
                foreign_keys=set().union(
                    *(keys for name, keys in payload_keys.items() if name != data[TreeImportFields.TREE_NAME])
                ),
                model_has_manual_edit_fields=model_has_manual_edit_fields,
            )
            for data in trees
        ]
        matched_instances = [criteria for plan in plans for criteria in plan.matched_instances]
        new_instances = [criteria for plan in plans for criteria in plan.new_instances]

        # A row any tree of this run matched is never stale, whichever tree it was in: it may have just moved.
        seen_pks = {
            criteria.pk
            for plan in plans
            for criteria in plan.matched_instances
            if criteria.last_seen_run_id == plan.run.pk
        }
        for plan in plans:
            stale_queryset = (
                plan.scoped_queryset.filter(source=CriteriaSource.PIPELINE, is_manually_edited=False)
                .exclude(pk__in=seen_pks)
                .exclude(wikidata_id__in=plan.protected_keys)
            )
            plan.stale_pks = set(stale_queryset.values_list("pk", flat=True))
            if plan.pipeline_count_before > 0 and not force:
                fraction = len(plan.stale_pks) / plan.pipeline_count_before
                if fraction > settings.CRITERIA_TREE_IMPORT_STALE_DELETE_MAX_FRACTION:
                    raise AppValidationException(
                        field_name=TreeImportFields.TREE,
                        message=_(
                            "This import would delete %(fraction)d%% of existing pipeline genres; pass force=true "
                            "to proceed"
                        )
                        % {"fraction": round(fraction * 100)},
                        field_validation_error_code=FieldValidationErrorCode.DEFAULT,
                    )
        stale_pks = set().union(*(plan.stale_pks for plan in plans))

        # Matched rows first, so an existing row keeps its name over a newly imported namesake.
        unlocked_matched = [c for c in matched_instances if not (model_has_manual_edit_fields and c.is_manually_edited)]
        renamed_instances = unlocked_matched + new_instances
        self._disambiguate_conflicting_names(user, renamed_instances, excluded_pks=stale_pks)

        if stale_pks:
            self._delete_stale_instances(self.filter(pk__in=stale_pks), actor=actor)

        # The primary parents the matched rows have once the stale rows are spliced out, to tell which ones this
        # import moves.
        _parent_by_pk, _root_by_pk, old_parents_by_pk = self._load_primary_graph(getattr(user, "pk", None))

        matched_update_fields = self._matched_update_fields()
        # A renamed matched row frees its old name for a new namesake, and the create below runs before the saves.
        stored_names = dict(
            self.filter(pk__in=[c.pk for c in unlocked_matched]).values_list("pk", Fields.NAME_INTERNAL)
        )
        try:
            for criteria in unlocked_matched:
                if stored_names.get(criteria.pk) != criteria._name:
                    self.filter(pk=criteria.pk).update(**{Fields.NAME_INTERNAL: criteria._name})
            bulk_create_mti(new_instances, using=self.db)
            # Pop rows last: a pop child moving to core must be saved before its successor's
            # save-time uniqueness check sees the DB.
            for criteria in sorted(matched_instances, key=lambda c: getattr(c, Fields.SIDE, None) == CriteriaSide.POP):
                if model_has_manual_edit_fields and criteria.is_manually_edited:
                    continue  # locked: nothing was mutated above, nothing to persist
                criteria.save(update_fields=matched_update_fields)
            # is_umbrella mirrors the curation list, not an admin edit, so a locked row still follows it.
            locked_umbrella_by_pk = {pk: v for plan in plans for pk, v in plan.locked_umbrella_by_pk.items()}
            for is_umbrella in (True, False):
                locked_pks = [pk for pk, value in locked_umbrella_by_pk.items() if value is is_umbrella]
                if locked_pks:
                    self.filter(pk__in=locked_pks).update(is_umbrella=is_umbrella)
            # Same for scene: it mirrors the curation list, so a locked row follows it too.
            locked_scene_by_pk = {pk: v for plan in plans for pk, v in plan.locked_scene_by_pk.items()}
            for scene in set(locked_scene_by_pk.values()):
                locked_pks = [pk for pk, value in locked_scene_by_pk.items() if value == scene]
                self.filter(pk__in=locked_pks).update(scene=scene)
            # Same for the image: it mirrors the pipeline's Commons data, so a locked row follows it too.
            locked_image_by_pk = {pk: v for plan in plans for pk, v in plan.locked_image_by_pk.items()}
            if locked_image_by_pk:
                locked_rows = list(self.filter(pk__in=locked_image_by_pk))
                for row in locked_rows:
                    for name, value in locked_image_by_pk[row.pk].items():
                        setattr(row, name, value)
                self.bulk_update(locked_rows, list(ImageFields.ALL))
        except IntegrityError as e:
            self._raise_for_known_constraint(e)

        self._finish_import(new_instances, actor=actor)
        self._sync_track_rels_after_import(
            user,
            old_parents_by_pk,
            [c.pk for c in matched_instances if not (model_has_manual_edit_fields and c.is_manually_edited)],
        )

        results: dict[str, dict[str, Any]] = {}
        for plan in plans:
            actual_seen_count = plan.scoped_queryset.filter(wikidata_id__in=plan.processed_keys).count()
            if actual_seen_count != len(plan.processed_keys):
                raise AppValidationException(
                    field_name=TreeImportFields.TREE,
                    message=_("Post-apply state does not match the imported payload"),
                    field_validation_error_code=FieldValidationErrorCode.DEFAULT,
                )

            run = plan.run
            run.finished_at = timezone.now()
            run.status = ImportRun.Status.SUCCEEDED
            run.created_count = len(plan.new_instances)
            run.updated_count = len(
                [c for c in plan.matched_instances if not (model_has_manual_edit_fields and c.is_manually_edited)]
            )
            run.deleted_count = len(plan.stale_pks)
            run.save(update_fields=["finished_at", "status", "created_count", "updated_count", "deleted_count"])
            results[plan.tree_name] = {
                "created_count": run.created_count,
                "updated_count": run.updated_count,
                "deleted_count": run.deleted_count,
            }
        return results

    def _matched_update_fields(self) -> list[str]:
        fields = [
            Fields.NAME_INTERNAL,
            Fields.PARENT,
            Fields.ROOT,
            Fields.TREE_NAME,
            "last_seen_run",
            "wikidata_id",
        ]
        if self._model_has_side_field():
            fields.append(Fields.SIDE)
        if self._model_has_field("has_name_conflict"):
            fields.append("has_name_conflict")
        if self._model_has_field(Fields.IS_UNACCEPTED_ROOT):
            fields.append(Fields.IS_UNACCEPTED_ROOT)
        if self._model_has_field(Fields.IS_UMBRELLA):
            fields.append(Fields.IS_UMBRELLA)
        if self._model_has_field(Fields.SCENE):
            fields.append(Fields.SCENE)
        if self._model_has_field(Fields.DESCRIPTION):
            fields.extend([Fields.SUMMARY, Fields.DESCRIPTION, Fields.SUMMARY_SOURCE_URL])
        if self._model_has_field(ImageFields.IMAGE_URL):
            fields.extend(ImageFields.ALL)
        return fields

    def _sync_track_rels_after_import(
        self, user: Any, old_parents_by_pk: dict[Any, list[Any]], matched_pks: list[Any]
    ) -> None:
        """Re-propagates the tracks of the imported rows whose primary parents the import changed, exactly as
        `update_instance` does for a one-off reparent: `old_parents_by_pk` is the primary-parent graph before the
        import wrote the rows."""
        _parent_by_pk, _root_by_pk, new_parents_by_pk = self._load_primary_graph(getattr(user, "pk", None))
        changed = [pk for pk in matched_pks if set(old_parents_by_pk[pk]) != set(new_parents_by_pk[pk])]
        if not changed:
            return

        def ascendant_pks(parents_by_pk: dict[Any, list[Any]], pk: Any) -> set[Any]:
            found: set[Any] = set()
            stack = list(parents_by_pk[pk])
            while stack:
                parent_pk = stack.pop()
                if parent_pk not in found:
                    found.add(parent_pk)
                    stack.extend(parents_by_pk[parent_pk])
            return found

        old_ascendant_pks = {pk: ascendant_pks(old_parents_by_pk, pk) for pk in changed}
        rows = self.in_bulk(set(changed).union(*old_ascendant_pks.values()))
        for pk in changed:
            old_ascendants = {ascendant_pk: rows[ascendant_pk] for ascendant_pk in old_ascendant_pks[pk]}
            self._move_tracks_after_primary_parents_changed(rows[pk], old_ascendants)

    def _finish_import(self, new_instances: list[T], actor: Any) -> None:
        # Re-sync the in-memory roots and put parents first, as `_on_bulk_created` expects.
        root_id_by_pk = dict(self.filter(pk__in=[c.pk for c in new_instances]).values_list("pk", "root_id"))
        new_by_pk = {criteria.pk: criteria for criteria in new_instances}
        for criteria in new_instances:
            criteria.root_id = root_id_by_pk[criteria.pk]

        def depth(criteria: T) -> int:
            count = 0
            while criteria.parent_id in new_by_pk:
                criteria = new_by_pk[criteria.parent_id]
                count += 1
            return count

        new_instances.sort(key=depth)
        self._on_bulk_created(new_instances, actor=actor)
