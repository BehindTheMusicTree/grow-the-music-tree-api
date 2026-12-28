from collections.abc import Iterable

from django.db.models import Manager, Model


def sync_projection[Row: Model](
    manager: Manager[Row], desired: Iterable[Row], *, key: tuple[str, ...], fields: tuple[str, ...] = ()
) -> None:
    """Apply a complete projection without rewriting rows whose values didn't change."""

    def row_key(row: Row) -> tuple:
        return tuple(getattr(row, field) for field in key)

    existing = {row_key(row): row for row in manager.all()}
    created = []
    updated = []
    for row in desired:
        previous = existing.pop(row_key(row), None)
        if previous is None:
            created.append(row)
        elif any(getattr(previous, field) != getattr(row, field) for field in fields):
            for field in fields:
                setattr(previous, field, getattr(row, field))
            updated.append(previous)
    if existing:
        manager.filter(pk__in=[row.pk for row in existing.values()]).delete()
    manager.bulk_create(created, batch_size=250)
    if updated:
        manager.bulk_update(updated, fields, batch_size=250)
