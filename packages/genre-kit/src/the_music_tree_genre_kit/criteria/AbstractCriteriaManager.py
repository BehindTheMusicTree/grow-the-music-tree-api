from collections import defaultdict
from collections.abc import Iterable
from typing import Any, TypeVar

from django.apps import apps
from django.conf import settings
from django.db import connections, models, transaction
from django.db.models import QuerySet
from django.db.models.expressions import RawSQL
from django.db.models.functions import Now
from django.utils import timezone
from django.utils.translation import gettext as _
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode
from the_music_tree_api_kit.private.get_request_owner import get_request_owner
from the_music_tree_api_kit.public_standard_resource.StandardResourceManager import StandardResourceManager

from .AbstractCriteria import AbstractCriteria
from .Fields import Fields
from .type.CriteriaType import CriteriaType

# Bounds the recursive walk along `parent`, as in grow (a tree deeper than this is a data error).
MAX_TREE_DEPTH = 64


def _subtree_uuids(criteria, *, using: str) -> RawSQL:
    """The criteria and its descendants along `parent`, as a subquery of pks of the base criteria table."""
    criteria_model = apps.get_model(settings.CRITERIA_MODEL)
    connection = connections[using]
    table = connection.ops.quote_name(criteria_model._meta.db_table)
    pk = connection.ops.quote_name(criteria_model._meta.pk.column)
    parent = connection.ops.quote_name(criteria_model._meta.get_field("parent").column)
    sql = f"""
        WITH RECURSIVE down (pk, degree) AS (
            SELECT {pk}, 0 FROM {table} WHERE {pk} = %s
            UNION ALL SELECT c.{pk}, down.degree + 1
            FROM down JOIN {table} c ON c.{parent} = down.pk WHERE down.degree < %s
        )
        SELECT pk FROM down
    """
    return RawSQL(sql, [criteria.pk, MAX_TREE_DEPTH], output_field=criteria_model._meta.pk)


T = TypeVar("T", bound=AbstractCriteria)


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

    def _scope_key(self, instance: T) -> Any:
        """Hook: the scope whose parent graph one criteria belongs to. Its graph is loaded and rewritten per scope."""
        return instance.user_id

    def _scope_queryset(self, scope_key: Any) -> QuerySet[T]:
        """Hook: the criteria of one scope. Overridden where the model has no owner column."""
        return self.filter(user_id=scope_key)

    def _playlist_owner(self, instance: T) -> Any:
        """Hook: the owner of the playlists this criteria writes to."""
        return instance.user

    def get_or_create_named(self, name: str, request: Any) -> T:
        """Hook: the criteria a name-based input resolves to, created in the request's owner scope when missing."""
        return self.get_or_create(user=get_request_owner(request), name=name)[0]

    def _primary_children(self, instance: T) -> QuerySet[T]:
        return self.filter(parent=instance)

    def _load_primary_graph(self, scope_key: Any) -> tuple[dict[Any, Any], dict[Any, Any], dict[Any, list[Any]]]:
        """One load of the scope's parent graph: `(parent_by_pk, root_by_pk, parents_by_pk)`, where
        `parents_by_pk` lists each row's parent (zero or one)."""
        parent_by_pk: dict[Any, Any] = {}
        root_by_pk: dict[Any, Any] = {}
        for pk, parent_id, root_id in self._scope_queryset(scope_key).values_list("pk", Fields.PARENT, Fields.ROOT):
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
        track_model = playlist_manager.track_model
        tracks = list(playlist_manager.get_direct_tracks(instance.criteria_playlist))
        track_pks = [track.pk for track in tracks]

        for ascendant_id in gained_ids:
            playlist_manager._bulk_prepend_track_rels(
                user=self._playlist_owner(instance),
                playlist=new_ascendants[ascendant_id].criteria_playlist,
                tracks=tracks,
            )

        # After the parent is written, a genre track is still reached by a lost ascendant when its genre lies in that
        # ascendant's `parent` subtree. Non-genre criteria have no track link, so they always drop.
        is_genre = instance.type_id == int(CriteriaTypePks.GENRE)
        genre_field = self._track_genre_field(track_model)
        for lost in (old_ascendants[pk] for pk in lost_ids):
            dropped = track_model.objects.filter(pk__in=track_pks)
            if is_genre:
                dropped = dropped.exclude(**{f"{genre_field}__in": _subtree_uuids(lost, using=self.db)})
            playlist_manager._delete_track_rels_and_fill_positions(instance=lost.criteria_playlist, tracks=dropped)

    def get_default_ordering(self) -> list[str]:
        return [Fields.NAME_INTERNAL]

    def _on_created(self, instance: T, *, actor: Any = None) -> None:
        """Hook: react to a newly created criteria. No-op by default."""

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

    @staticmethod
    def _track_genre_field(track_model: type[models.Model]) -> str:
        return track_model.objects.genre_field  # type: ignore[attr-defined]

    def _repoint_tracks(self, source_pks: set[Any], target_pk: Any | None) -> None:
        """
        Hook: point the tracks whose genre is one of `source_pks` (deleted criteria) at `target_pk`, their nearest
        surviving ancestor, or `None` (genreless). Called once per target by `delete_instances`. Default: a
        set-based update of the genre foreign key, which bypasses `save()`.
        """
        track_model = self.model._meta.get_field("criteria_playlist").related_model.objects.track_model
        genre_field = self._track_genre_field(track_model)
        field = track_model._meta.get_field(genre_field)
        field.model._base_manager.filter(**{f"{genre_field}__in": source_pks}).update(
            **{field.attname: target_pk, "updated_on": Now()}
        )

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
        Delete criteria and handle tree relationships, as one set-based operation per scope.

        Each deleted criteria is spliced out of the tree: every surviving child gets the nearest surviving
        ancestor as its parent, across chains of deleted criteria, or becomes a root criteria when none
        survives. A deleted criteria's tracks move to its nearest surviving ancestor along
        `parent` (or become genreless), and leave the playlists of the ancestors they no longer reach. The
        number of queries depends on the number of criteria, never on the number of tracks.

        Non-tree side effects are left to `_on_tracks_genre_moved`, `_repoint_tracks` and `_on_before_delete_many`.
        """
        by_scope: dict[Any, dict[Any, T]] = defaultdict(dict)
        for instance in instances:
            by_scope[self._scope_key(instance)][instance.pk] = instance
        with transaction.atomic():
            for scope_key, stale_by_pk in by_scope.items():
                self._delete_scope_instances(scope_key, stale_by_pk, actor=actor)

    def _delete_scope_instances(self, scope_key: Any, stale_by_pk: dict[Any, T], actor: Any = None) -> None:
        parent_by_pk, root_by_pk, parents_by_pk = self._load_primary_graph(scope_key)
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
        genre_field = self._track_genre_field(track_model)
        # The field may live on a parent table (MTI): filter and update the model that declares it, since updating
        # through a concrete child would first select every id.
        genre_model = track_model._meta.get_field(genre_field).model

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
            genre_model._base_manager.filter(**{f"{genre_field}__in": stale})
            .order_by()
            .values_list(genre_field, flat=True)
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
                    playlist=playlist, **{f"track__{genre_field}__in": stales_by_lost[playlist.criteria_id]}
                ).delete()[0]
                if removed and playlist.criteria_id not in stale:
                    rel_model.objects.update_positions_to_fill_deleted_ones(playlist)

        for root_pk in {pk for pk in stale_root_by_stale.values() if pk is not None}:
            root = stale_by_pk[root_pk]
            moved_pks = [pk for pk, stale_root in stale_root_by_stale.items() if stale_root == root_pk]
            playlist_manager.transfer_direct_tracks_to_criterialess_playlist(
                direct_tracks=track_model.objects.filter(
                    models.Q(**{f"{genre_field}__in": moved_pks}) | models.Q(pk__in=self._get_direct_tracks(root))
                ),
                criteria_playlist=root.criteria_playlist,
            )

        self._on_tracks_genre_moved(target_by_stale, actor=actor)
        pks_by_target: dict[Any, list[Any]] = defaultdict(list)
        for pk in tagged:
            pks_by_target[target_by_stale[pk]].append(pk)
        for target, pks in pks_by_target.items():
            self._repoint_tracks(set(pks), target)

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

    def get_roots(self, scope_key: Any) -> QuerySet[T]:
        return self._scope_queryset(scope_key).filter(parent__isnull=True)

    def update_children_root(self, criteria: T, new_root: T):
        children = criteria.children.all()
        if children.exists():
            children.update(root=new_root)
            for child in children:
                self.update_children_root(child, new_root)
