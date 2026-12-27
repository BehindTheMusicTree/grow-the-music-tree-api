from dataclasses import asdict
from uuid import UUID

from rest_framework.exceptions import NotFound

from grow.genre_graph.closure import genre_selections
from grow.genre_music.artist import artist_exact_counts, artist_nonzero_catalogue_counts
from grow.model.artist.Artist import Artist


def artist_genre_counts(artist_id: str) -> list[dict]:
    """Return the scoped catalogue counts of an artist, `genre` None for genreless songs."""
    try:
        artist_uuid = UUID(artist_id)
    except ValueError:
        raise NotFound from None

    selections = genre_selections()
    exact = artist_exact_counts(artist_uuid)
    if not exact:
        if not Artist.objects.filter(uuid=artist_uuid).exists():
            raise NotFound
        return []
    catalogue = artist_nonzero_catalogue_counts(exact, selections)
    return [
        {"genre": genre, "songs_count": counts.default_count, "catalogue": asdict(counts)}
        for genre, counts in catalogue.items()
        if counts.genre_and_subgenres_tracks_count["all"]
    ]
