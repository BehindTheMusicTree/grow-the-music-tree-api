"""Prepare and check the benchmark data, in a container of the API image kept outside the measured one.

Usage: python3 helper.py generate <places> <path> | own <owner> | draft <label> <place_id> | state <place_id>...
"""

import copy
import json
import sys
from pathlib import Path

from the_music_tree_grow_contracts import place_reference_errors
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

FIRST_SYNTHETIC_ID = 9_000_000


def generate(total: int, path: str) -> None:
    """The contract's fixture plus leaf copies of its places, up to `total` places."""
    document = load_place_reference_fixture()
    places = document["places"]
    templates = [
        place
        for place in places.values()
        if not (place["root"] or place["partition"] or place["succeededBy"] or place["periodOf"])
    ]
    for index in range(total - len(places)):
        place = copy.deepcopy(templates[index % len(templates)])
        place["label"] = f"{place['label']} {index}"
        # The synthetic places do not refer to external sources.
        place["identifiers"] = {name: [] for name in place["identifiers"]}
        # A district needs a city above it. Europe has no dates, so every other lifetime overlaps it.
        parent = "Q6602" if place["kind"] == "district" else "Q46"
        place["partOf"] = [{"placeId": parent, "startYear": None, "endYear": None}]
        for decision in place["rejectedParents"]:
            if decision["placeId"] == parent:
                decision["placeId"] = "Q211"
        places[f"Q{FIRST_SYNTHETIC_ID + index}"] = place
    if errors := place_reference_errors(document):
        raise SystemExit("\n".join(errors[:20]))
    raw = json.dumps(document)
    Path(path).write_text(raw)
    kinds: dict[str, int] = {}
    for place in places.values():
        key = f"{place['kind']}/{'recipe' if place.get('recipe') else 'no recipe'}"
        kinds[key] = kinds.get(key, 0) + 1
    print(json.dumps({"places": len(places), "document_bytes": len(raw), "distribution": kinds}))


def setup_django() -> None:
    import django  # noqa: PLC0415

    django.setup()


def own(owner: str) -> None:
    from django.db import transaction  # noqa: PLC0415

    from grow.reference.models import ReferenceOwnership, ReferenceState  # noqa: PLC0415

    with transaction.atomic():
        ReferenceState.objects.select_for_update().get_or_create(pk=1)
        ReferenceOwnership.objects.update_or_create(domain="places", defaults={"owner": owner})


def stored_place(place_id: str) -> dict:
    from grow.reference import service  # noqa: PLC0415
    from grow.reference.models import ReferenceState  # noqa: PLC0415

    return service.load_content(ReferenceState.objects.get(pk=1).current_region)["place"][place_id]


def draft(label: str, place_id: str) -> None:
    from django.contrib.auth import get_user_model  # noqa: PLC0415

    from grow.authentication.ApiKeyAuthentication import CURATION_BOT_USERNAME  # noqa: PLC0415
    from grow.reference import service  # noqa: PLC0415

    changeset = service.create_changeset(
        author=get_user_model().objects.get(username=CURATION_BOT_USERNAME),
        reason="prepared",
        changes={("place", place_id): {**stored_place(place_id), "label": label}},
    )
    sha256 = service.revisions_sha256(changeset.revisions.all())
    print(json.dumps({"uuid": str(changeset.uuid), "contentSha256": sha256}))


def state(place_ids: list[str]) -> None:
    from grow.reference import service  # noqa: PLC0415
    from grow.reference.models import ReferenceState, RegionEdition  # noqa: PLC0415

    edition = ReferenceState.objects.get(pk=1).current_region
    places = service.load_content(edition)["place"]
    print(
        json.dumps(
            {
                "edition": edition.number,
                "editions": RegionEdition.objects.count(),
                "places": len(places),
                "raw_bytes": edition.content.size,
                "compressed_bytes": len(edition.content.body),
                "values": {place_id: places[place_id] for place_id in place_ids},
            }
        )
    )


def main() -> None:
    command, *args = sys.argv[1:]
    if command == "generate":
        generate(int(args[0]), args[1])
        return
    setup_django()
    if command == "own":
        own(args[0])
    elif command == "draft":
        draft(*args)
    elif command == "state":
        state(args)
    else:
        raise SystemExit(f"unknown command {command}")


if __name__ == "__main__":
    main()
