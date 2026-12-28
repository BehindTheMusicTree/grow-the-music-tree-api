"""The effective placement of global genres: the curation first, then the published graph.

Curation edits reach the graph at the next import only, so what an admin placed is read from the rules.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from grow.curation.edges import Action, Relation, classification_asserts, edge_rules
from grow.curation.rule_set import global_parent_map, global_root_items, resolved_merges
from grow.genre_graph.models import ClassificationEdgeType, GenreClassificationParent, GenreClassificationRoot
from grow.model.curation.CurationEntry import CurationEntry


@dataclass(frozen=True)
class Placement:
    """Neither a root nor parented means unplaced."""

    is_root: bool
    parents: frozenset[str]


class Placements:
    """The curation read once, and the published graph once per `get`."""

    def __init__(self) -> None:
        entries = CurationEntry.objects.all()
        self._targets = resolved_merges(entries).targets
        self._curated = {
            self.resolve(item): self.resolve(parent)
            for item, parent in global_parent_map(entries, classification_asserts()).items()
        }
        self._roots = {self.resolve(item) for item in global_root_items(entries)}
        self._prohibited = {
            (self.resolve(item), self.resolve(parent))
            for item, parent in edge_rules()
            .filter(relation=Relation.CLASSIFICATION, action=Action.PROHIBIT)
            .values_list("item_id", "target_item_id")
        }

    def resolve(self, item_id: str) -> str:
        return self._targets.get(item_id, item_id)

    def get(self, item_ids: Iterable[str]) -> dict[str, Placement]:
        """The placement of each of `item_ids`, keyed as given."""
        resolved = {item_id: self.resolve(item_id) for item_id in item_ids}
        placed: dict[str, Placement] = {}
        for item in set(resolved.values()):
            if item in self._curated:
                placed[item] = Placement(False, frozenset({self._curated[item]}))
            elif item in self._roots:
                placed[item] = Placement(True, frozenset())
        published = self._published_parents(set(resolved.values()) - placed.keys())
        for item, parents in published.items():
            placed[item] = Placement(False, parents)
        unplaced = set(resolved.values()) - placed.keys()
        declared = set(
            GenreClassificationRoot.objects.filter(genre__genre_graph_id__in=unplaced).values_list(
                "genre__genre_graph_id", flat=True
            )
        )
        for item in unplaced:
            placed[item] = Placement(item in declared, frozenset())
        return {item_id: placed[item] for item_id, item in resolved.items()}

    def _published_parents(self, items: set[str]) -> dict[str, frozenset[str]]:
        rows = GenreClassificationParent.objects.filter(
            type=ClassificationEdgeType.CLASSIFICATION,
            child__genre_graph_id__in=items,
            child__graph_node__is_overview=False,
            parent__graph_node__is_overview=False,
        ).values_list("child__genre_graph_id", "parent__genre_graph_id")
        parents: dict[str, set[str]] = {}
        for child, parent in rows:
            parent = self.resolve(parent)
            if (child, parent) not in self._prohibited:
                parents.setdefault(child, set()).add(parent)
        return {child: frozenset(found) for child, found in parents.items()}

    def is_placed_under(self, item_id: str, ancestor_id: str) -> bool:
        ancestor = self.resolve(ancestor_id)
        level = {self.resolve(item_id)}
        visited = set(level)
        while level:
            level = {parent for placement in self.get(level).values() for parent in placement.parents} - visited
            if ancestor in level:
                return True
            visited |= level
        return False
