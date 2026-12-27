"""Views of a genre: the direct weights of the genre and of its extended-scope descendants."""

from django.db.models import BigIntegerField, F, Func, OuterRef, Subquery
from django.db.models.functions import Cast, Coalesce

from grow.genre_graph.models import GenreClosure
from grow.model.genre_views.GenreViewWeight import GenreViewWeight


def genre_views_count():
    """Annotation for a `Genre` queryset, correlated so that only the genres read are summed."""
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
