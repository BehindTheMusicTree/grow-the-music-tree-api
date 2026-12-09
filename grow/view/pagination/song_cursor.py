"""The single opaque cursor of `library/songs/`: the last row of a page, in one ordering."""

import base64
import binascii
import json
from dataclasses import dataclass
from uuid import UUID

from rest_framework.exceptions import ParseError

CURSOR_VERSION = 1
PK_ORDERING = ""  # no `ordering` param: pk order
ARTIST_DEFAULT_ORDERING = "title"


def cursor_ordering(params) -> str:
    """A cursor page's ordering. An artist list has one default, whichever path reads it."""
    return params.get("ordering") or (ARTIST_DEFAULT_ORDERING if "artist" in params else PK_ORDERING)


@dataclass(frozen=True)
class SongCursor:
    ordering: str
    key: str | int | None  # the last row's sort key; None for PK_ORDERING or a year-less song
    song_id: UUID
    # `playable_first` lists only: whether the last row is in the playable part, which the list walks first.
    playable: bool | None = None

    def encode(self) -> str:
        payload = [CURSOR_VERSION, self.ordering, self.key, str(self.song_id)]
        if self.playable is not None:
            payload.append(self.playable)
        return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()

    @classmethod
    def decode(cls, raw: str, ordering: str, *, playable_first: bool = False) -> SongCursor:
        try:
            text = base64.urlsafe_b64decode(raw.encode()).decode()
            cursor = cls._parse(text, ordering)
        except (ValueError, TypeError, AttributeError, binascii.Error, UnicodeDecodeError) as error:
            raise ParseError("Invalid cursor.") from error
        if cursor.ordering != ordering:
            raise ParseError("Cursor does not match `ordering`.")
        if (cursor.playable is not None) != playable_first:
            raise ParseError("Cursor does not match `playable_first`.")
        if not _valid_key(cursor.key, ordering):
            raise ParseError("Invalid cursor.")
        return cursor

    @classmethod
    def _parse(cls, text: str, ordering: str) -> SongCursor:
        # Legacy cursors (bare uuid for genre panels, [key, id] for artists), so a scroll in progress survives the
        # deploy: drop once released clients have re-fetched.
        if not text.startswith("["):
            return cls(PK_ORDERING, None, UUID(text))
        payload = json.loads(text)
        if len(payload) == 2 and ordering != PK_ORDERING:
            key, song_id = payload
            return cls(ordering, key, UUID(song_id))
        version, cursor_ordering, key, song_id, *rest = payload
        if version != CURSOR_VERSION or len(rest) > 1:
            raise ValueError(f"Unknown cursor version {version!r}.")
        playable = rest[0] if rest else None
        if playable is not None and type(playable) is not bool:
            raise ValueError("Invalid playable part.")
        return cls(cursor_ordering, key, UUID(song_id), playable)


def _valid_key(key: object, ordering: str) -> bool:
    if ordering == PK_ORDERING:
        return key is None
    if ordering.lstrip("-") == "title":
        return isinstance(key, str) and "\x00" not in key and _encodes(key)
    return key is None or type(key) is int


def _encodes(key: str) -> bool:
    """False for a lone surrogate, which JSON accepts and the database cannot encode."""
    try:
        key.encode()
    except UnicodeEncodeError:
        return False
    return True
