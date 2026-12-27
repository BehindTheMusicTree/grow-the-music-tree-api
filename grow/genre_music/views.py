"""Views of a genre: the direct weights of the genre and of its extended-scope descendants."""

from django.db.models import BigIntegerField, F, Func, JSONField, OuterRef, Subquery, TextField
from django.db.models.expressions import RawSQL
from django.db.models.functions import Cast, Coalesce

from grow.genre_graph.models import GenreClosure
from grow.model.genre_views.GenreViewWeight import GenreViewWeight

# The views of every genre that has some, keyed by genre id.
_ALL_GENRE_VIEWS = """SELECT jsonb_object_agg(genre_id, views) FROM (
    SELECT genre_id, sum(views_count) AS views FROM (
        SELECT genre_id, views_count FROM grow_genre_view_weight
        UNION ALL
        SELECT c.ancestor_id, w.views_count
        FROM grow_genre_view_weight w JOIN grow_genre_closure c ON c.descendant_id = w.genre_id
        WHERE c.scope = 'extended' AND c.ancestor_id <> c.descendant_id
    ) part GROUP BY genre_id
) total"""


def genre_views_count():
    """Annotation for a `Genre` queryset, correlated so that only the genres read are summed: for a few genres. A
    queryset that reads most of them uses `bulk_genre_views_count`."""
    own = GenreViewWeight.objects.filter(genre_id=OuterRef("pk")).values("views_count")
    descendant_ids = (
        GenreClosure.objects.filter(ancestor_id=OuterRef(OuterRef("pk")), scope="extended")
        .exclude(descendant_id=OuterRef(OuterRef("pk")))
        .values("descendant_id")
    )
    descendants = GenreViewWeight.objects.filter(genre_id__in=descendant_ids).values(
        total=Func(F("views_count"), function="SUM")
    )
    return Cast(Coalesce(Subquery(own), 0) + Coalesce(Subquery(descendants), 0), BigIntegerField())


def bulk_genre_views_count():
    """Same value as `genre_views_count`, for a queryset that reads most genres: Postgres evaluates the uncorrelated
    subquery once, then each row looks its total up."""
    views = Func(
        RawSQL(_ALL_GENRE_VIEWS, [], output_field=JSONField()),
        Cast(F("pk"), TextField()),
        template="(%(expressions)s)",
        arg_joiner=" ->> ",
        output_field=TextField(),
    )
    return Coalesce(Cast(views, BigIntegerField()), 0)
