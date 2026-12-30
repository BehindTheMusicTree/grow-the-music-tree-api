"""The shape and rules of the `place_reference` document."""

import copy

import pytest
from the_music_tree_grow_contracts import (
    PLACE_REFERENCE_CREDITS,
    first_error,
    place_problems,
    place_reference_errors,
)
from the_music_tree_grow_contracts.vectors import load_place_reference_fixture

FIXTURE = load_place_reference_fixture()


def place(kind="cultural_region", **changes):
    value = copy.deepcopy(FIXTURE["places"]["Q1518229"])
    value.update({"label": "Somewhere", "kind": kind, "labelEligible": True if kind == "city" else None, **changes})
    return value


def part(place_id, start=None, end=None):
    return {"placeId": place_id, "startYear": start, "endYear": end}


def codes(places, retired=()):
    return [(p.code, p.place_id) for p in place_problems(places, retired)]


def test_fixture_is_valid():
    assert place_reference_errors(FIXTURE) == []
    assert first_error("place_reference", FIXTURE) is None
    assert place_problems(FIXTURE["places"]) == []


def test_fixture_covers_every_recipe():
    sources = {p["recipe"]["source"] for p in FIXTURE["places"].values() if p["recipe"]}
    assert sources == {
        "ne_units",
        "osm",
        "ohm",
        "cliopatria",
        "cod_ab",
        "geoboundaries",
        "pipeline_file",
        "same_territory",
        "own_plus_members",
    }


def test_fixture_credits_are_the_published_ones():
    assert FIXTURE["credits"][0] == PLACE_REFERENCE_CREDITS[0]


RECIPE = {"source": "geoboundaries", "usage": "containment", "complete": True, "definition": "", "issue": None}

BAD_SHAPES = {
    "label": {"label": " "},
    "kind": {"kind": "planet"},
    "startYear": {"startYear": 0},
    "endYear": {"endYear": "2000"},
    "coordinates.latitude": {"coordinates": {"latitude": 48.8, "longitude": "2"}},
    "labelEligible": {"labelEligible": "yes"},
    "root": {"root": None},
    "identifiers.iso": {"identifiers": {"naturalEarth": [], "iso": [""], "wikidata": []}},
    "identifiers.wikidata": {"identifiers": {"naturalEarth": [], "iso": [], "wikidata": ["Q1@1900"]}},
    "partOf.placeId": {"partOf": [part("Paris")]},
    "succeededBy": {"succeededBy": ["Q1\n"]},
    "periodOf": {"periodOf": "Q0"},
    "rejectedParents.origin": {"rejectedParents": [{"placeId": "Q1", "origin": "guess", "reason": None}]},
    "partition.proof": {"partition": {"members": [], "proof": "no", "definition": "", "issue": None}},
    "recipe.source": {"recipe": {**RECIPE, "source": "drawn"}},
    "recipe.shapes": {"recipe": {**RECIPE, "shapes": "a"}},
    "ownOutline.reason": {"ownOutline": {"reason": "why", "definition": "", "issue": None}},
    "noGeometry.issue": {"noGeometry": {"reason": "None yet.", "issue": None}},
    "periodOutlines.definition": {
        "periodOutlines": [{"name": "A", "fromYear": 1, "toYear": 2, "definition": " ", "masks": []}]
    },
    "extra": {"extra": 1},
}


# The schema cannot bound a string-encoded decimal, so an out-of-range coordinate
# is refused by the rules only.
def test_rules_refuse_an_out_of_range_longitude():
    [problem] = place_problems({"Q1": place(coordinates={"latitude": "1", "longitude": "181"})})

    assert (problem.code, problem.details) == ("invalid_place", {"field": "coordinates.longitude"})


@pytest.mark.parametrize("field", BAD_SHAPES)
def test_schema_and_rules_refuse_the_same_shape(field):
    value = place(**BAD_SHAPES[field])

    [problem] = place_problems({"Q1": value})

    assert (problem.code, problem.details) == ("invalid_place", {"field": field})
    assert first_error("place_reference", {**FIXTURE, "places": {"Q1": value}}) is not None


@pytest.mark.parametrize(
    ("source", "selection", "field"),
    [
        ("ne_units", {"members": [], "adminUnits": [], "units": []}, "recipe.units"),
        ("osm", {"relations": []}, "recipe.relations"),
        ("cod_ab", {"units": []}, "recipe.units"),
        ("geoboundaries", {"shapes": []}, "recipe.shapes"),
        ("own_plus_members", {"members": []}, "recipe.members"),
    ],
)
def test_a_recipe_that_selects_nothing_is_refused(source, selection, field):
    value = place(recipe={**RECIPE, "source": source, **selection})

    [problem] = place_problems({"Q1": value})

    assert (problem.code, problem.details) == ("invalid_place", {"field": field})
    assert first_error("place_reference", {**FIXTURE, "places": {"Q1": value}}) is not None


@pytest.mark.parametrize(("kind", "eligible"), [("city", None), ("country", True)])
def test_only_a_city_has_a_label_eligibility(kind, eligible):
    value = place(kind, labelEligible=eligible)

    [problem] = place_problems({"Q1": value})

    assert (problem.code, problem.details) == ("invalid_place", {"field": "labelEligible"})
    assert first_error("place_reference", {**FIXTURE, "places": {"Q1": value}}) is not None


def test_schema_and_rules_refuse_a_missing_field_and_a_bad_id():
    missing = place()
    del missing["root"]
    for places in ({"Q1": missing}, {"Paris": place()}):
        assert [p.code for p in place_problems(places)] == ["invalid_place"]
        assert first_error("place_reference", {**FIXTURE, "places": places}) is not None


@pytest.mark.parametrize(
    "changes",
    [{"label": "Q142"}, {"label": " Padded"}, {"startYear": 10, "endYear": 10}, {"partOf": [part("Q2", 5, 4)]}],
)
def test_what_the_schema_cannot_say_is_refused(changes):
    assert [p.code for p in place_problems({"Q1": place(**changes)})] == ["invalid_place"]


@pytest.mark.parametrize("items", [["Q2", "Q1"], ["Q1", "Q1"]])
def test_lists_are_sorted_without_duplicates(items):
    assert codes({"Q3": place(succeededBy=items)}) == [("invalid_place", "Q3")]


def test_shape_problems_hide_the_rules():
    assert codes({"Q1": place(kind="planet"), "Q2": place(noGeometry=None)}) == [("invalid_place", "Q1")]


def partition(*members, proof="definition", definition="Why.", issue=None):
    return {"members": list(members), "proof": proof, "definition": definition, "issue": issue}


def rejected(place_id, origin="p131", reason=None):
    return {"placeId": place_id, "origin": origin, "reason": reason}


@pytest.mark.parametrize(
    ("places", "retired", "expected"),
    [
        ({"Q1@1600": place(startYear=1601)}, (), [("period_start_mismatch", "Q1@1600")]),
        ({"Q1": place(), "Q1@1600": place(startYear=1600)}, (), [("period_beside_item", "Q1")]),
        (
            {"Q1@1600": place(startYear=1600), "Q1@1700": place(startYear=1700)},
            (),
            [("periods_overlap", "Q1@1700")],
        ),
        ({"Q1": place(periodOf="Q2")}, (), [("unknown_place", "Q1")]),
        ({"Q1": place(succeededBy=["Q2"]), "Q2": place()}, ("Q2",), [("retired_place", "Q1")]),
        ({"Q1": place("district")}, (), [("parent_kind", "Q1")]),
        ({"Q1": place(partOf=[part("Q2")]), "Q2": place("city")}, (), [("parent_kind", "Q1")]),
        (
            {"Q1": place(startYear=2000, partOf=[part("Q2")]), "Q2": place(endYear=1900)},
            (),
            [("parent_without_overlap", "Q1")],
        ),
        ({"Q1": place(partOf=[part("Q2")]), "Q2": place(partOf=[part("Q1")])}, (), [("parent_cycle", "Q1")]),
        ({"Q1": place(partOf=[part("Q1")])}, (), [("parent_cycle", "Q1")]),
        ({"Q1": place(root=True, partOf=[part("Q2")]), "Q2": place("country")}, (), [("root_with_parent", "Q1")]),
        (
            {"Q1": place(partOf=[part("Q2")], rejectedParents=[rejected("Q2")]), "Q2": place()},
            (),
            [("rejected_parent", "Q1")],
        ),
        (
            {"Q1": place(noGeometry=None, partition=partition())},
            (),
            [("partition_without_members", "Q1")],
        ),
        (
            {"Q1": place(noGeometry=None, partition=partition("Q2")), "Q2": place()},
            (),
            [("partition_single_member", "Q1")],
        ),
        (
            {
                "Q1": place(noGeometry=None, partition=partition("Q2", "Q3")),
                "Q2": place(noGeometry=None, recipe={**RECIPE, "source": "same_territory", "placeId": "Q1"}),
                "Q3": place(),
            },
            (),
            [("partition_cycle", "Q1")],
        ),
        (
            {
                "Q1": place(
                    noGeometry=None,
                    partition=partition("Q2", "Q3"),
                    ownOutline={"reason": None, "definition": "", "issue": None},
                ),
                "Q2": place(),
                "Q3": place(),
            },
            (),
            [("partition_with_outline", "Q1")],
        ),
        (
            {
                "Q1": place(noGeometry=None, partition=partition("Q2", "Q3", definition=" ")),
                "Q2": place(),
                "Q3": place(),
            },
            (),
            [("definition_missing", "Q1")],
        ),
        (
            {
                "Q1": place(noGeometry=None, partition=partition("Q2", "Q3", proof="pending")),
                "Q2": place(),
                "Q3": place(),
            },
            (),
            [("issue_missing", "Q1")],
        ),
        (
            {"Q1": place(ownOutline={"reason": "children_not_found", "definition": "", "issue": None})},
            (),
            [("issue_missing", "Q1")],
        ),
        ({"Q1": place(noGeometry=None)}, (), [("outline_missing", "Q1")]),
        (
            {
                "Q1": place(
                    noGeometry=None, endYear=1900, identifiers={"naturalEarth": ["AAA"], "iso": [], "wikidata": []}
                )
            },
            (),
            [("outline_missing", "Q1")],
        ),
        ({"Q1": place(recipe={**RECIPE, "shapes": ["s1"]})}, (), [("exempt_with_geometry", "Q1")]),
        ({"Q1": place(rejectedParents=[rejected("Q2", "manual")]), "Q2": place()}, (), [("reason_missing", "Q1")]),
    ],
)
def test_each_rule(places, retired, expected):
    assert codes(places, retired) == expected


def test_accepted_edges():
    """A city without outline is a point, parents may form a cycle in different years, successions may loop."""
    places = {
        "Q1": place("city", noGeometry=None, partOf=[part("Q2", 1900, 1950)]),
        "Q2": place("city", noGeometry=None, partOf=[part("Q1", 1950, 2000)]),
        "Q3": place(succeededBy=["Q4"]),
        "Q4": place(succeededBy=["Q3"]),
    }

    assert codes(places) == []


def test_a_root_may_only_sit_in_regions():
    places = {
        "Q1": place("subdivision", root=True, partOf=[part("Q2"), part("Q3")]),
        "Q2": place("cultural_region"),
        "Q3": place("macro_region"),
        "Q4": place("country"),
    }
    assert codes(places) == []

    places["Q1"]["partOf"].append(part("Q4"))
    assert [(p.code, p.details) for p in place_problems(places)] == [("root_with_parent", {"parents": ["Q4"]})]


def test_a_retired_place_only_has_its_shape_checked():
    assert codes({"Q1": place(noGeometry=None, periodOf="Q9")}, retired={"Q1"}) == []
    assert codes({"Q1": place(kind="planet")}, retired={"Q1"}) == [("invalid_place", "Q1")]


def test_every_problem_is_returned_in_order():
    value = place(
        "country",
        root=True,
        partOf=[part("Q9")],
        identifiers={"naturalEarth": ["AAA"], "iso": [], "wikidata": []},
    )

    assert [(p.code, p.place_id, p.details) for p in place_problems({"Q1": value})] == [
        ("exempt_with_geometry", "Q1", {"sources": ["natural_earth"]}),
        ("root_with_parent", "Q1", {"parents": ["Q9"]}),
        ("unknown_place", "Q1", {"field": "partOf", "placeId": "Q9"}),
    ]


def test_document_errors():
    assert place_reference_errors({**FIXTURE, "places": {}}) == ["places must not be empty"]
    assert place_reference_errors([]) == ["places must be an object keyed by place ID"]
    [error] = place_reference_errors({**FIXTURE, "schemaVersion": 2})
    assert error.startswith("schemaVersion: ")
    [error] = place_reference_errors({**FIXTURE, "places": {"Q1": place(noGeometry=None)}})
    assert error == "Q1: outline_missing {}"


def test_a_shape_checked_place_keeps_its_links_checked():
    places = {"Q1": place(kind="planet", partOf=[part("Q9")])}

    assert codes(places) == [("invalid_place", "Q1")]
    assert [p.code for p in place_problems(places, shape_checked={"Q1"})] == ["unknown_place"]


def period(start, end, *masks):
    return {"name": "Frankish Realm", "fromYear": start, "toYear": end, "definition": "Why.", "masks": list(masks)}


def mask(operation="subtract", start=1, end=9):
    return {"operation": operation, "name": "Brittany", "fromYear": start, "toYear": end}


def test_periods_that_share_a_year_are_refused():
    assert codes({"Q1": place(periodOutlines=[period(1, 5), period(5, 9)])}) == [("period_outlines_overlap", "Q1")]
    assert codes({"Q1": place(periodOutlines=[period(1, 5), period(6, 6)])}) == []


@pytest.mark.parametrize(
    ("periods", "field"),
    [
        ([period(5, 1)], "periodOutlines.toYear"),
        ([period(1, 5, mask(start=9, end=1))], "periodOutlines.masks.toYear"),
        ([period(6, 9), period(1, 5)], "periodOutlines"),
        ([period(1, 5, mask(), mask())], "periodOutlines.masks"),
    ],
)
def test_malformed_period_outlines_are_refused(periods, field):
    [problem] = place_problems({"Q1": place(periodOutlines=periods)})

    assert (problem.code, problem.details) == ("invalid_place", {"field": field})
