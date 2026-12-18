import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from django.db import transaction
from the_music_tree_api_kit.public_standard_resource.StandardResourceManager import StandardResourceManager
from the_music_tree_grow_contracts.curation_lists import GENRE_ALIAS_LIST

from grow.curation.rows import InvalidRow, UpsertResult, check_upsert, lock_writes
from grow.model.history.HistoryAction import HistoryAction
from grow.model.history.HistoryEntry import HistoryEntry

if TYPE_CHECKING:
    from .CurationEntry import CurationEntry

# Key -> last label written in the open `deferred_overview_labels` block. A batch passes through states where a name
# is still held by a node about to move, so only the final label of each key is judged.
_DEFERRED_OVERVIEW_LABELS: ContextVar[dict[str, str] | None] = ContextVar("deferred_overview_labels", default=None)


def _refuse_label_clash(key: str, label: str, previous_key: str | None = None) -> None:
    from grow.genre_graph.service import overview_label_conflict

    if holder := overview_label_conflict(key, label, previous_key=previous_key):
        # Refused, not qualified: the curator chose this text, and every write path must keep the same rule.
        raise InvalidRow({"display_label": f'"{label}" is already shown by {holder}'})


@contextmanager
def deferred_overview_labels() -> Iterator[None]:
    """Judges the overview labels written inside the block against its final state, once the block has run.

    Nothing is judged if the block raises. A nested block leaves the check to the outer one.
    """
    if _DEFERRED_OVERVIEW_LABELS.get() is not None:
        yield
        return
    pending: dict[str, str] = {}
    token = _DEFERRED_OVERVIEW_LABELS.set(pending)
    try:
        yield
    finally:
        _DEFERRED_OVERVIEW_LABELS.reset(token)
    for key, label in pending.items():
        _refuse_label_clash(key, label)


class CurationEntryManager(StandardResourceManager):
    model: CurationEntry

    def get_default_ordering(self) -> list[str]:
        return ["key"]

    @staticmethod
    def _snapshot(instance: CurationEntry) -> str:
        return json.dumps({"list_name": instance.list_name, **instance.row})

    @staticmethod
    def snapshot_fragment(column: str, value: str) -> str:
        """Text of a history snapshot holding `column: value`, to filter history without parsing JSON."""
        return json.dumps({column: value})[1:-1]

    def _lock_overview_names(self, list_name: str, user_id: Any) -> bool:
        if list_name != "label_overrides" or user_id is not None:
            return False
        lock_writes(self.filter(user=None), projects_names=True)
        return True

    @staticmethod
    def _refresh_overview_names() -> None:
        from grow.genre_graph.service import refresh_overview_names

        refresh_overview_names()

    @staticmethod
    def _check_overview_label(previous_key: str | None, key: str, values: dict[str, Any]) -> None:
        label = values["display_label"]
        if (pending := _DEFERRED_OVERVIEW_LABELS.get()) is not None:
            pending[key] = label
            return
        _refuse_label_clash(key, label, previous_key=previous_key)

    @transaction.atomic
    def create(self, actor: Any = None, **kwargs) -> CurationEntry:
        refresh = self._lock_overview_names(kwargs["list_name"], kwargs.get("user_id", kwargs.get("user")))
        if refresh:
            self._check_overview_label(None, kwargs["key"], kwargs["values"])
        instance = super().create(**kwargs)
        if refresh:
            self._refresh_overview_names()
        HistoryEntry.objects.record(
            instance, action=HistoryAction.CREATED, actor=actor, new_value=self._snapshot(instance)
        )
        return instance

    def _clear_alias_review(self, instance: CurationEntry) -> None:
        if instance.list_name == GENRE_ALIAS_LIST and instance.user_id is None:
            from grow.model.curation.CurationReviewItem import CurationReviewItem

            lock_writes(self.filter(user=None))
            CurationReviewItem.objects.filter(
                list_name=GENRE_ALIAS_LIST, key=instance.key, reason__in=CurationReviewItem.GENRE_ALIAS_REASONS
            ).delete()

    @transaction.atomic
    def update_instance(self, instance: CurationEntry, actor: Any = None, **kwargs) -> CurationEntry:
        self._clear_alias_review(instance)
        refresh = self._lock_overview_names(instance.list_name, instance.user_id)
        if refresh:
            self._check_overview_label(
                instance.key, kwargs.get("key", instance.key), kwargs.get("values", instance.values)
            )
        old_value = self._snapshot(instance)
        instance = super().update_instance(instance, **kwargs)
        if refresh:
            self._refresh_overview_names()
        HistoryEntry.objects.record(
            instance,
            action=HistoryAction.UPDATED,
            actor=actor,
            old_value=old_value,
            new_value=self._snapshot(instance),
        )
        return instance

    @transaction.atomic
    def delete_instance(self, instance: CurationEntry, actor: Any = None) -> None:
        self._clear_alias_review(instance)
        refresh = self._lock_overview_names(instance.list_name, instance.user_id)
        HistoryEntry.objects.record(
            instance, action=HistoryAction.DELETED, actor=actor, old_value=self._snapshot(instance)
        )
        instance.delete()
        if refresh:
            self._refresh_overview_names()

    @transaction.atomic
    def upsert(
        self, list_name: str, row: dict[str, Any], actor: Any = None, *, defer_location_alias_check: bool = False
    ) -> UpsertResult:
        """Creates or updates the canonical entry with `row`'s key, recording history. Raises `InvalidRow`."""
        parsed, entry = check_upsert(
            self.filter(user=None), list_name, row, defer_location_alias_check=defer_location_alias_check
        )
        fields = {"values": parsed.values, "reason": parsed.reason}
        if entry is None:
            self.create(actor=actor, user=None, list_name=list_name, key=parsed.key, **fields)
            return "created"
        if all(getattr(entry, k) == v for k, v in fields.items()):
            return "unchanged"
        self.update_instance(entry, actor=actor, **fields)
        return "updated"
