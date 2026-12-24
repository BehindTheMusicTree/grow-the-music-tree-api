from copy import deepcopy
from itertools import permutations

import pytest

from grow.genre_graph.overview_names import NameFinding, label_holder, label_holders, resolve_overview_names


def overview(identity, name="music of Georgia", **place):
    return {"id": identity, "name": name, "isOverview": True, "place": place}


def test_ambiguous_group_and_curated_escape():
    name = "music of Mesopotamia"
    local, other = "LOCAL:region-q11767", "Q6942178"
    nodes = [overview(local, name, kind="cultural_region"), {"id": other, "name": name, "isOverview": True}]
    assert resolve_overview_names(nodes, {}) == (
        {local: name, other: name},
        [NameFinding(name, (local, other), {other: ("nature", "countries", "enclosing", "period")})],
    )
    assert resolve_overview_names(nodes, {other: "Ancient Mesopotamia"}) == (
        {local: name, other: "Ancient Mesopotamia"},
        [],
    )
    nodes[1]["place"] = {"kind": "country"}
    assert resolve_overview_names(nodes, {}) == ({local: f"{name} (cultural region)", other: f"{name} (country)"}, [])


def test_minimal_symmetric_reversible_and_order_independent():
    nodes = [
        overview("a", kind="country", enclosing={"name": "Caucasus"}),
        overview(
            "b", "Music  of \N{FULLWIDTH LATIN CAPITAL LETTER G}eorgia", kind="admin_unit", enclosing={"name": "US"}
        ),
    ]
    original = deepcopy(nodes)
    for order in permutations(nodes):
        assert resolve_overview_names(order, {}) == (
            {
                "a": "music of Georgia (country)",
                "b": "Music  of \N{FULLWIDTH LATIN CAPITAL LETTER G}eorgia (administrative region)",
            },
            [],
        )
    assert nodes == original
    assert resolve_overview_names(nodes[:1], {}) == ({"a": "music of Georgia"}, [])
    nodes.append({"id": "c", "name": "music of Georgia (country)", "isOverview": False})
    assert resolve_overview_names(nodes, {}) == (
        {"a": "music of Georgia (Caucasus)", "b": "Music  of \N{FULLWIDTH LATIN CAPITAL LETTER G}eorgia (US)"},
        [],
    )


BASQUE = "music of Basque Country"
SPAIN = {"id": "Q29", "name": "Spain"}
FRANCE = {"id": "Q142", "name": "France"}


def basque(identity, countries=None, **place):
    if countries is not None:
        place["countries"] = list(countries)
    return overview(identity, BASQUE, kind="cultural_region", **place)


def test_countries_tell_homonyms_apart_whatever_the_order():
    south = {"name": "Southern Basque Country"}
    for countries in permutations([SPAIN, FRANCE]):
        nodes = [basque("Q3995", [SPAIN], enclosing=south), basque("Q47588", countries)]
        for order in permutations(nodes):
            assert resolve_overview_names(order, {}) == (
                {"Q3995": f"{BASQUE} (Spain)", "Q47588": f"{BASQUE} (France, Spain)"},
                [],
            )


@pytest.mark.parametrize(
    "countries",
    [
        [SPAIN],
        None,
        [SPAIN, FRANCE, {"id": "Q228", "name": "Andorra"}, {"id": "Q45", "name": "Portugal"}],
    ],
    ids=["same", "missing", "too_many"],
)
def test_enclosing_place_is_used_when_countries_do_not_distinguish(countries):
    nodes = [
        basque("Q3995", [SPAIN], enclosing={"name": "South"}),
        basque("Q47588", countries, enclosing={"name": "North"}),
    ]
    assert resolve_overview_names(nodes, {}) == (
        {"Q3995": f"{BASQUE} (South)", "Q47588": f"{BASQUE} (North)"},
        [],
    )


def test_fixed_names_and_existing_parentheses():
    name = "music of Congo (Brazzaville)"
    nodes = [overview("a", name, kind="country"), {"id": "b", "name": name, "isOverview": False}]
    assert resolve_overview_names(nodes, {}) == ({"a": name + " (country)"}, [])
    assert resolve_overview_names(nodes, {"a": name}) == ({"a": name}, [])


def test_pair_is_needed():
    nodes = [
        overview("a", kind="city", enclosing={"name": "US"}),
        overview("b", kind="country", enclosing={"name": "US"}),
        overview("c", kind="city", enclosing={"name": "UK"}),
    ]
    names, findings = resolve_overview_names(nodes, {})
    assert not findings
    assert names == {
        "a": "music of Georgia (city, US)",
        "b": "music of Georgia (country, US)",
        "c": "music of Georgia (city, UK)",
    }


@pytest.mark.parametrize("ongoing", [False, True])
def test_no_inferred_end(ongoing):
    nodes = [overview("a", startYear=-3100, endYear=-539), overview("b", startYear=1991, isOngoing=ongoing)]
    names, findings = resolve_overview_names(nodes, {})
    if ongoing:
        assert names == {"a": "music of Georgia (3100 BC\N{EN DASH}539 BC)", "b": "music of Georgia (since 1991)"}
        assert not findings
    else:
        assert len(findings) == 1
        assert set(names.values()) == {"music of Georgia"}


def test_label_holder_finds_the_node_a_curated_label_would_clash_with():
    nodes = [
        {"id": "LOCAL:a", "name": "music of X", "isOverview": True, "place": {}},
        {"id": "LOCAL:b", "name": "music of Y", "isOverview": True, "place": {}},
        {"id": "LOCAL:c", "name": "Jazz", "isOverview": False},
    ]
    assert label_holder(nodes, {"LOCAL:b": "Ancient X"}, "LOCAL:a", "Ancient X") == "LOCAL:b"
    assert label_holder(nodes, {}, "LOCAL:a", "Jazz") == "LOCAL:c"
    assert label_holder(nodes, {}, "LOCAL:a", "music of Y") == "LOCAL:b"
    assert label_holder(nodes, {"LOCAL:b": "Ancient X"}, "LOCAL:a", "music of Y") is None
    assert label_holder(nodes, {}, "LOCAL:a", "music of X") is None


def test_label_holder_compares_the_qualified_names_the_tree_shows():
    nodes = [
        {"id": "LOCAL:a", "name": "music of Mesopotamia", "isOverview": True, "place": {"kind": "country"}},
        {"id": "LOCAL:b", "name": "music of Mesopotamia", "isOverview": True, "place": {"kind": "cultural_region"}},
        {"id": "LOCAL:c", "name": "Other", "isOverview": True, "place": {}},
    ]
    assert label_holder(nodes, {}, "LOCAL:c", "music of Mesopotamia (country)") == "LOCAL:a"
    # Uncurated homonyms keep their raw name taken, as the resolver reserves it.
    assert label_holder(nodes, {}, "LOCAL:c", "music of Mesopotamia") == "LOCAL:a"
    assert label_holder(nodes, {"LOCAL:a": "Ancient"}, "LOCAL:c", "music of Mesopotamia") == "LOCAL:b"


def test_label_holder_reads_the_names_shown_before_the_write():
    # A has no place evidence: its override is what keeps B and C qualified, so A's own override must still count.
    nodes = [
        {"id": "LOCAL:a", "name": "X", "isOverview": True, "place": {}},
        {"id": "LOCAL:b", "name": "X", "isOverview": True, "place": {"kind": "country"}},
        {"id": "LOCAL:c", "name": "X", "isOverview": True, "place": {"kind": "city"}},
    ]
    assert label_holder(nodes, {"LOCAL:a": "Z"}, "LOCAL:a", "X (country)") == "LOCAL:b"
    # Moving A's override to C frees its label, and A shows its raw name afterwards.
    assert label_holder(nodes, {"LOCAL:a": "Z"}, "LOCAL:c", "Z") == "LOCAL:a"
    assert label_holder(nodes, {"LOCAL:a": "Z"}, "LOCAL:c", "Z", vacated="LOCAL:a") is None


def test_label_holders_judges_a_batch_on_the_names_shown_before_it():
    nodes = [
        {"id": "LOCAL:a", "name": "music of Mesopotamia", "isOverview": True, "place": {"kind": "country"}},
        {"id": "LOCAL:b", "name": "music of Mesopotamia", "isOverview": True, "place": {"kind": "cultural_region"}},
        {"id": "LOCAL:c", "name": "Other", "isOverview": True, "place": {}},
    ]
    # Full-width parentheses normalize to the qualified name France shows.
    assert label_holders(nodes, {}, {"LOCAL:c": "music of Mesopotamia \uff08country\uff09"}) == {"LOCAL:c": "LOCAL:a"}
    nodes = [
        {"id": "LOCAL:a", "name": "music of X", "isOverview": True, "place": {}},
        {"id": "LOCAL:b", "name": "music of Y", "isOverview": True, "place": {}},
    ]
    curated = {"LOCAL:a": "Ancient A", "LOCAL:b": "Ancient B"}
    assert label_holders(nodes, curated, {"LOCAL:a": "Ancient B", "LOCAL:b": "Ancient A"}) == {}
    assert label_holders(nodes, {}, {"LOCAL:a": "Ancient X", "LOCAL:b": "Ancient \uff38"}) == {
        "LOCAL:a": "LOCAL:b",
        "LOCAL:b": "LOCAL:a",
    }


def test_label_holders_frees_the_labels_a_batch_vacates():
    nodes = [
        {"id": "LOCAL:a", "name": "X", "isOverview": True, "place": {}},
        {"id": "LOCAL:b", "name": "X", "isOverview": True, "place": {"kind": "country"}},
        {"id": "LOCAL:c", "name": "X", "isOverview": True, "place": {"kind": "city"}},
    ]
    assert label_holders(nodes, {"LOCAL:a": "Z"}, {"LOCAL:c": "Z"}) == {"LOCAL:c": "LOCAL:a"}
    assert label_holders(nodes, {"LOCAL:a": "Z"}, {"LOCAL:c": "Z"}, vacated=("LOCAL:a",)) == {}


def test_curated_non_overview_node_frees_its_payload_name():
    nodes = [
        {"id": "Q1", "name": "Y", "isOverview": False},
        {"id": "Q2", "name": "Z", "isOverview": False},
    ]
    # Q1 shows its curated label, so its payload name "Y" is free for Q2.
    assert label_holder(nodes, {"Q1": "W"}, "Q2", "Y") is None
    assert label_holders(nodes, {"Q1": "W"}, {"Q2": "Y"}) == {}


def test_live_local_name_replaces_the_payload_name_of_a_non_overview_node():
    nodes = [
        {"id": "LOCAL:b", "name": "Y", "isOverview": False},
        {"id": "Q2", "name": "Z", "isOverview": False},
    ]
    live = {"LOCAL:b": "W"}
    assert label_holders(nodes, {}, {"Q2": "Y"}, live_names=live) == {}
    assert label_holders(nodes, {}, {"Q2": "W"}, live_names=live) == {"Q2": "LOCAL:b"}
    # Without a live name, the payload name still holds.
    assert label_holders(nodes, {}, {"Q2": "Y"}) == {"Q2": "LOCAL:b"}
