from uuid import UUID

from django.db.models import Count

from grow.genre_graph.closure import GenreSelections
from grow.genre_music.catalogue import catalogue_counts
from grow.model.song.Song import Song


def artist_exact_counts(artist_id: UUID) -> dict:
    """The artist's canonical songs per assigned genre, None for genreless songs."""
    return dict(
        Song.objects.filter(artists=artist_id)
        .order_by()
        .values_list("membership_genre_id")
        .annotate(count=Count("pk", distinct=True))
    )


def artist_nonzero_catalogue_counts(exact: dict, selections: GenreSelections) -> dict:
    """Scoped counts for the only genres that can be nonzero: assigned genres and their ancestors."""
    affected = {ancestor for genre in exact if genre is not None for ancestor in selections.ancestors[genre]}
    return catalogue_counts(exact, selections.selections, genres=affected)
