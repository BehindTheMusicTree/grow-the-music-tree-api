"""Stable genre identifiers (`tmtId`), which outlive the graph's item ids.

A genre is minted an id from its graph identity, then keeps it when the identity changes (a Wikidata redirect, a
`LOCAL:` id replaced by its QID). An id released by an absorbed genre resolves through `GenreTmtIdRedirect`. Two
environments agree on an id only when they bind the genre under the same history, since curation is not shared.
"""

import hashlib
import re
from collections import defaultdict
from uuid import UUID

from grow.model.criteria.children.genre.Genre import Genre
from grow.model.criteria.Criteria import Criteria
from grow.model.criteria.GenreTmtIdRedirect import GenreTmtIdRedirect

TMT_ID_PREFIX = "tmtg_"
TMT_ID_PATTERN = re.compile(r"tmtg_[0-9a-hjkmnp-tv-z]{10}")
# Crockford base32, lowercased: 50 bits in 10 characters.
_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
_BITS = 50
_NAMESPACE = "the-music-tree/genre/"
LOCAL_PREFIX = "LOCAL:"
WIKIDATA_PREFIX = "Q"


def mint_tmt_id(identity: str, attempt: int = 0) -> str:
    seed = f"{_NAMESPACE}{identity}" if attempt == 0 else f"{_NAMESPACE}{identity}#{attempt}"
    value = int.from_bytes(hashlib.sha256(seed.encode()).digest(), "big") >> (256 - _BITS)
    return TMT_ID_PREFIX + "".join(_ALPHABET[(value >> shift) & 31] for shift in range(_BITS - 5, -1, -5))


def _fresh_tmt_id(identity: str, taken: set[str]) -> str:
    attempt = 0
    while (candidate := mint_tmt_id(identity, attempt)) in taken:
        attempt += 1
    taken.add(candidate)
    return candidate


def _carries_id(source_identity: str, target_identity: str, target_unbound: bool, sources_to_target: list[str]) -> bool:
    """Whether the absorbed genre hands its id to the target instead of leaving a redirect behind.

    A target bound for the first time here that replaces exactly one identity is a rename; a `LOCAL:` identity replaced by a Wikidata item that
    already existed is the curator's concept under its final id. Any other shared target gets a redirect."""
    if target_unbound:
        return len(sources_to_target) == 1
    local_sources = [identity for identity in sources_to_target if identity.startswith(LOCAL_PREFIX)]
    return (
        source_identity.startswith(LOCAL_PREFIX)
        and target_identity.startswith(WIKIDATA_PREFIX)
        and local_sources == [source_identity]
    )


def assign_tmt_ids(
    *, bindings: dict[str, UUID], unbound: set[UUID], genres: dict[UUID, Genre], retirements: dict
) -> None:
    """Release, hand over and mint the ids of one published revision, inside its transaction.

    `bindings` maps every retained or new identity to its genre, `unbound` holds the genres this revision binds for the first time
    and `retirements` maps each removed identity to its absorbing target (or None). Retirement sources and targets
    are disjoint, so a redirect never points at a genre absorbed in the same revision. Releases run before handovers
    and mints, so no row takes an id another row still holds."""
    absorbed_by: dict[str, list[str]] = defaultdict(list)
    for source_identity, decision in retirements.items():
        if decision["target"] is not None:
            absorbed_by[decision["target"]].append(source_identity)
    by_identity = {genre.genre_graph_id: genre for genre in genres.values() if genre.genre_graph_id is not None}

    released: list[Genre] = []
    handed_over: list[Genre] = []
    redirects: list[GenreTmtIdRedirect] = []
    absorptions: dict[UUID, UUID] = {}
    for source_identity, decision in retirements.items():
        source = by_identity.get(source_identity)
        if source is None or decision["target"] is None:
            continue
        target_identity = decision["target"]
        target = genres[bindings[target_identity]]
        absorptions[source.pk] = target.pk
        if source.tmt_id is None:
            continue
        if "operation" in decision:
            carried = decision["operation"] == "replace"
        else:
            carried = _carries_id(source_identity, target_identity, target.pk in unbound, absorbed_by[target_identity])
        released.append(source)
        if carried:
            if target.tmt_id is not None:
                redirects.append(GenreTmtIdRedirect(tmt_id=target.tmt_id, genre_id=target.pk))
            target.tmt_id = source.tmt_id
            handed_over.append(target)
        else:
            redirects.append(GenreTmtIdRedirect(tmt_id=source.tmt_id, genre_id=target.pk))
        source.tmt_id = None

    if released:
        Genre.objects.bulk_update(released, ["tmt_id"])
    if handed_over:
        Genre.objects.bulk_update(handed_over, ["tmt_id"])
    if redirects:
        GenreTmtIdRedirect.objects.bulk_create(redirects)
    for source_pk, target_pk in absorptions.items():
        # Redirects written by earlier revisions to the absorbed genre now resolve to its absorber directly.
        GenreTmtIdRedirect.objects.filter(genre_id=source_pk).update(genre_id=target_pk)

    unminted = [(identity, genres[pk]) for identity, pk in sorted(bindings.items()) if genres[pk].tmt_id is None]
    if unminted:
        taken = set(Criteria.objects.filter(tmt_id__isnull=False).values_list("tmt_id", flat=True))
        taken.update(GenreTmtIdRedirect.objects.values_list("tmt_id", flat=True))
        for identity, genre in unminted:
            genre.tmt_id = _fresh_tmt_id(identity, taken)
        Genre.objects.bulk_update([genre for _, genre in unminted], ["tmt_id"], batch_size=250)
