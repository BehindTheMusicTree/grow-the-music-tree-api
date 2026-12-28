"""Direct locations and regions of canonical genres, projected from the graph when it is published."""

from the_music_tree_genre_graph import GenreGraph

from grow.genre_graph.models import GenreLocation, GenreRegion
from grow.genre_graph.projection_rows import sync_projection
from grow.model.criteria.Criteria import Criteria


def project_genre_locations(graph: GenreGraph) -> None:
    """Replace both tables by the facts of the graph's non-overview genres.

    A region is inherited when the genre has no membership edge of its own to it.

    Runs in the publication transaction, once the genres carry their `genre_graph_id`.
    """
    identities = dict(Criteria.objects.filter(genre_graph_id__isnull=False).values_list("genre_graph_id", "pk"))
    locations: list[GenreLocation] = []
    regions: list[GenreRegion] = []
    for identity in sorted(identities.keys() & graph.node_ids):
        node = graph.node(identity)
        if node["isOverview"]:
            continue
        genre_id = identities[identity]
        locations.extend(
            GenreLocation(genre_id=genre_id, kind=row["kind"], place_id=row["placeId"], sources=row["sources"])
            for row in node.get("locations", [])
        )
        own = graph.parents(identity, "membership")
        regions.extend(
            GenreRegion(genre_id=genre_id, region_id=identities[region], is_inherited=region not in own)
            for region in sorted(graph.regions(identity))
        )
    sync_projection(GenreLocation.objects, locations, key=("genre_id", "kind", "place_id"), fields=("sources",))
    sync_projection(GenreRegion.objects, regions, key=("genre_id", "region_id"), fields=("is_inherited",))
