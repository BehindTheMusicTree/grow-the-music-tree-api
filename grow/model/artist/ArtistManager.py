import uuid
from typing import TYPE_CHECKING

from django.db import connection, transaction
from django.db.backends.utils import CursorWrapper
from the_music_tree_genre_kit.track_mixin.Fields import Fields as TrackMixinFields
from the_music_tree_genre_kit.track_mixin.TrackMixinWithInternalNameManager import (
    TrackMixinWithInternalNameManager,
)

from grow.genre_music.source_gate import lock_catalogue_sources
from grow.search.budget import STATEMENT_TIMEOUT_MS, SearchBudget
from grow.search.trigram import (
    SEARCH_STRONG_SIMILARITY_THRESHOLD,
    SEARCH_WORD_SIMILARITY_THRESHOLD,
    set_word_similarity_threshold,
)

if TYPE_CHECKING:
    from .Artist import Artist

# Popularity bucket of `grow_artist_search_name_idx` (migration 0250: the expressions must match): the number of digits
# of the song count, capped at 4 (1,000 songs or more).
_BUCKET = "least(length(a.recording_count::text), 4)"
_BUCKETS = (4, 3, 2, 1)
_NAME = 'a.folded_name COLLATE "C"'
_LISTED = "(a.musicbrainz_artist_id IS NULL OR a.musicbrainz_artist_id <> ALL(%(special)s::uuid[]))"
_NOT_HELD = "a.uuid <> ALL(%(held)s::uuid[])"

# Exact names, then whole-word starts: the next character is a space or ASCII punctuation up to "/".
_EXACT = f"{_BUCKET} = ANY(ARRAY[4, 3, 2, 1]) AND {_NAME} = %(folded)s"
_WHOLE_WORD_START = f"{_BUCKET} = %(bucket)s AND {_NAME} >= %(word_from)s AND {_NAME} < %(word_to)s"
_PARTIAL_START = f"{_BUCKET} = %(bucket)s AND {_NAME} LIKE %(prefix)s"

# An artist can match by its name and several aliases: its best row is kept, a name winning a tie with an alias.
_SIMILAR = f"""SELECT artist_uuid, matched_alias FROM (
    SELECT DISTINCT ON (artist_uuid) artist_uuid, score, recording_count, is_alias, matched_alias FROM (
        SELECT a.uuid AS artist_uuid, word_similarity(%(folded)s, a.folded_name) AS score, a.recording_count,
            0 AS is_alias, NULL::text AS matched_alias
        FROM grow_artist a
        WHERE %(folded)s <%% a.folded_name AND {_LISTED} AND {_NOT_HELD}
        UNION ALL
        SELECT a.uuid, word_similarity(%(folded)s, alias.folded_name), a.recording_count, 1, alias.name
        FROM grow_artist_alias alias JOIN grow_artist a ON a.uuid = alias.artist_id
        WHERE %(folded)s <%% alias.folded_name AND {_LISTED} AND {_NOT_HELD}
    ) matches
    ORDER BY artist_uuid, score DESC, is_alias, matched_alias
) best
ORDER BY score DESC, recording_count DESC, is_alias, artist_uuid
LIMIT %(limit)s"""


class ArtistManager(TrackMixinWithInternalNameManager["Artist"]):
    model: type[Artist]

    def get_default_ordering(self) -> list[str]:
        return [TrackMixinFields.NAME_INTERNAL]

    def get_artists_list_from_names_after_potential_creation(self, artists_names: list[str] | None) -> list[Artist]:
        return (
            [self.get_or_create(name=artist_name)[0] for artist_name in artists_names]
            if artists_names and len(artists_names) > 0
            else []
        )

    def search(self, query: str, limit: int) -> list[Artist]:
        """
        Exact names, then names starting with the query as a whole word, then as part of a word, each by song count.
        Only when these are fewer than `limit`, names and aliases by similarity: reading every fuzzy match of a common
        query takes seconds on a cold cache.
        """
        with transaction.atomic(), connection.cursor() as cursor:
            budget = SearchBudget(cursor)
            cursor.execute(
                "SELECT set_config('statement_timeout', %s, true), grow_search_norm(%s)",
                [str(STATEMENT_TIMEOUT_MS), query],
            )
            folded = cursor.fetchone()[1]
            if not folded:
                return []
            found = self._matches(cursor, budget, folded, limit)
            budget.reset()
            artists = self.in_bulk(found)
            result = []
            for artist_uuid, matched_alias in found.items():
                if artist_uuid in artists:  # an import can delete an artist between ranking and loading
                    artist = artists[artist_uuid]
                    artist.matched_alias = matched_alias
                    result.append(artist)
            return result

    def _matches(
        self, cursor: CursorWrapper, budget: SearchBudget, folded: str, limit: int
    ) -> dict[uuid.UUID, str | None]:
        """Up to `limit` artist uuids, best first, each with the alias that matched it, if one did."""
        from grow.model.artist.Artist import SPECIAL_PURPOSE_ARTIST_MBIDS

        escaped = folded.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params: dict[str, object] = {
            "folded": folded,
            "word_from": folded + " ",
            "word_to": folded + "0",
            "prefix": escaped + "%",
            "special": [str(mbid) for mbid in SPECIAL_PURPOSE_ARTIST_MBIDS],
        }
        found: dict[uuid.UUID, str | None] = {}

        def read(sql: str, **extra: object) -> None:
            params.update(extra, held=list(found), limit=limit - len(found))
            found.update(budget.run(sql, params))

        for condition, buckets in ((_EXACT, (None,)), (_WHOLE_WORD_START, _BUCKETS), (_PARTIAL_START, _BUCKETS)):
            sql = (
                f"SELECT a.uuid, NULL::text FROM grow_artist a WHERE {condition} AND {_LISTED} AND {_NOT_HELD}"
                " ORDER BY a.recording_count DESC, a.uuid LIMIT %(limit)s"
            )
            for bucket in buckets:
                read(sql, bucket=bucket)
                if len(found) == limit:
                    return found
        for threshold in (SEARCH_STRONG_SIMILARITY_THRESHOLD, SEARCH_WORD_SIMILARITY_THRESHOLD):
            set_word_similarity_threshold(cursor, threshold)
            read(_SIMILAR)
            if len(found) == limit:
                break
        return found

    def delete_instance(self, instance: Artist):
        with transaction.atomic():
            self.delete_instance_with_albums_and_tracks(instance)

    def delete_instance_with_albums_and_tracks(self, instance: Artist) -> tuple[int, dict[str, int]]:
        from the_music_tree_genre_kit.track.Track import Track

        from grow.model.album.Album import Album

        lock_catalogue_sources(using=self.db)

        # Keep deletion order for rollback tests

        for album in instance.albums.all():
            Album.objects.delete_instance_with_tracks_and_potentially_artists(album)

        for track in instance.tracks.all():
            Track.objects.delete_instance_with_checking_album_and_artists_potential_deletion(track)

        return instance.delete()

    def delete_instance_if_nothing_linked(self, instance: Artist) -> tuple[int, dict[str, int]]:
        if instance.albums.count() == 0:
            if instance.tracks.count() == 0:
                return instance.delete()
        return 0, {}
