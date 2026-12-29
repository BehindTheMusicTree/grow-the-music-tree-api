from collections.abc import Iterable
from uuid import UUID

from django.db import connections, transaction

from . import projection


def refresh(song_ids: Iterable[UUID], *, using: str) -> None:
    ids = list(song_ids)
    if ids:
        _refresh("SELECT unnest(%s::uuid[])", [ids], using=using)


def refresh_album(album_id: UUID, *, using: str) -> None:
    _refresh(projection.songs_of_albums("SELECT %s::uuid"), [album_id], using=using)


def _refresh(song_ids_sql: str, params: list, *, using: str) -> None:
    with transaction.atomic(using=using), connections[using].cursor() as cursor:
        if projection.lock_if_live(cursor):
            cursor.execute(projection.upsert(song_ids_sql), params)
