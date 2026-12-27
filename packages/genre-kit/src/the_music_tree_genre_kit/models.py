"""Register package-owned semantic graph tables with Django."""

from .criteria.type.CriteriaType import CriteriaType
from .genre_graph.models import (
    GenreGraphAccess,
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphDataset,
    GenreGraphEvidence,
    GenreGraphNode,
    GenreGraphRevision,
)
from .track.Track import Track
