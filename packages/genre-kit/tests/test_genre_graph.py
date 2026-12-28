"""Versioned graph contract; case IDs refer to the regional multiparent plan."""

import json
from copy import deepcopy
from itertools import permutations
from pathlib import Path

import pytest
from the_music_tree_genre_graph import GenreGraph, GraphValidationError, with_derived_umbrellas


@pytest.fixture
def payload():
    return json.loads((Path(__file__).parent / "fixtures/genre_graph/regional-v2.json").read_text())


def ref(key):
    return f"LOCAL:{key}"


def provenance(key):
    return {"decisionId": key, "source": "fixture", "rationale": "Synthetic test decision"}


def relation(child, parent, kind="classification"):
    return {"childId": ref(child), "parentId": ref(parent), "type": kind, "provenance": provenance(f"{child}-{parent}")}


def node(payload, key):
    return next(item for item in payload["nodes"] if item["id"] == ref(key))


def genre(key):
    return {"id": ref(key), "name": key, "isOverview": False}


def overview(key, umbrella=False):
    return {"id": ref(key), "name": key, "isOverview": True, "isUmbrella": umbrella}


def test_c02_state_and_edge_kinds(payload):
    graph = GenreGraph(payload)
    for key in ["reggae", "roots", "dub", "reggae-fusion", "country", "bluegrass"]:
        assert graph.state(ref(key)) == "global"
    for key in ["breton-rock", "french-reggae", "french-reggae-child", "french-dub", "jamaican-roots"]:
        assert graph.state(ref(key)) == "regional"
    for key in ["jamaica", "france"]:
        assert graph.state(ref(key)) == "regional"
        assert graph.regions(ref(key)) == {ref(key)}
    assert graph.regions(ref("french-reggae-child")) == {ref("france")}
    assert graph.regions(ref("breton-rock")) == {ref("brittany"), ref("france")}
    assert graph.edge_kind(ref("dub"), ref("reggae")) == "restricted"
    assert graph.edge_kind(ref("bluegrass"), ref("country")) == "restricted"
    assert graph.parents(ref("french-country"), "expression") == {ref("country")}
    assert graph.edge_kind(ref("french-reggae-child"), ref("french-reggae")) == "restricted"
    assert graph.expression_parents(ref("jamaican-dub")) == {ref("dub")}
    assert graph.expression_parents(ref("french-reggae-child")) == frozenset()


def test_c01_isolated_genre_is_rejected(payload):
    payload["nodes"].append(genre("orphan"))
    with pytest.raises(GraphValidationError, match="Genre without region or global root"):
        GenreGraph(payload)


def test_c01_listing_the_root_makes_it_global(payload):
    payload["nodes"].append(genre("orphan"))
    payload["globalRoots"].append({"nodeId": ref("orphan"), "provenance": provenance("orphan-root")})
    assert GenreGraph(payload).state(ref("orphan")) == "global"


def test_c03_global_and_regional_classification_parents_are_rejected(payload):
    payload["nodes"].append(genre("hybrid"))
    payload["relations"].extend([relation("hybrid", "reggae"), relation("hybrid", "french-reggae")])
    with pytest.raises(GraphValidationError, match="Invalid classification scope") as caught:
        GenreGraph(payload)
    assert caught.value.paths == ((ref("hybrid"), ref("reggae")),)


def test_c03_regional_classification_parents_in_one_region_stay_regional(payload):
    payload["nodes"].append(genre("hybrid"))
    payload["relations"].extend([relation("hybrid", "french-reggae"), relation("hybrid", "french-dub")])
    graph = GenreGraph(payload)
    assert graph.state(ref("hybrid")) == "regional"
    assert graph.regions(ref("hybrid")) == {ref("france")}
    assert graph.edge_kind(ref("hybrid"), ref("french-reggae")) == "restricted"
    assert graph.edge_kind(ref("hybrid"), ref("french-dub")) == "restricted"


def test_c03_child_broader_than_its_parent_is_rejected(payload):
    payload["nodes"].append(genre("worldwide-reggae"))
    payload["relations"].extend([relation("worldwide-reggae", "french-reggae"), relation("worldwide-reggae", "world")])
    with pytest.raises(GraphValidationError, match="broader than its classification parent") as caught:
        GenreGraph(payload)
    assert caught.value.paths == ((ref("worldwide-reggae"), ref("french-reggae")),)


def test_c03_partial_overlap_or_disjoint_regions_are_expressions(payload):
    payload["nodes"].append(genre("belgian-reggae"))
    payload["nodes"].append(overview("belgium", umbrella=True))
    payload["relations"].extend(
        [
            relation("belgium", "world"),
            relation("belgian-reggae", "french-reggae"),
            relation("belgian-reggae", "belgium"),
        ]
    )
    graph = GenreGraph(payload)
    assert graph.edge_kind(ref("belgian-reggae"), ref("french-reggae")) == "expression"
    assert ref("belgian-reggae") not in graph.selected_nodes(ref("france"))


def test_c03_broader_than_one_parent_but_inside_another_is_accepted(payload):
    payload["nodes"].append(genre("hybrid"))
    payload["relations"].extend([relation("hybrid", "french-reggae"), relation("hybrid", "jamaica")])
    graph = GenreGraph(payload)
    assert graph.edge_kind(ref("hybrid"), ref("french-reggae")) == "expression"


@pytest.mark.parametrize(
    ("key", "message"),
    [
        ("unknown", "Unknown global root"),
        ("reggae", "Duplicate global root"),
        ("france", "Global root is an overview"),
        ("roots", "has a classification parent"),
    ],
)
def test_c04_invalid_global_roots_rejected(payload, key, message):
    payload["globalRoots"].append({"nodeId": ref(key), "provenance": provenance(f"{key}-root")})
    with pytest.raises(GraphValidationError, match=message):
        GenreGraph(payload)


def test_c04_listed_root_cannot_be_a_regional_member(payload):
    payload["nodes"].append(genre("rooted"))
    payload["relations"].append(relation("rooted", "france"))
    payload["globalRoots"].append({"nodeId": ref("rooted"), "provenance": provenance("rooted-root")})
    with pytest.raises(GraphValidationError, match="cannot be a regional member"):
        GenreGraph(payload)


def test_c05_explicit_empty_roots_is_valid():
    graph = GenreGraph(
        {
            "contractVersion": 9,
            "curationExportedOn": "2026-11-14T00:00:00Z",
            "globalRoots": [],
            "relations": [],
            "nodes": [overview("lonely")],
        }
    )
    assert graph.state(ref("lonely")) == "regional"


def test_b09_e05_order_labels_and_display_do_not_choose_state(payload):
    before = GenreGraph(payload)
    payload["nodes"].reverse()
    payload["relations"].reverse()
    node(payload, "dub")["name"] = "Rewritten label"
    node(payload, "dub")["displayParentId"] = ref("reggae")
    after = GenreGraph(payload)
    assert {key: after.state(key) for key in after.node_ids} == {key: before.state(key) for key in before.node_ids}
    assert after.selected_nodes(ref("dub")) == before.selected_nodes(ref("dub"))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.update(contractVersion=3),
        lambda p: p["relations"].append(relation("french-dub", "dub", "expression_style")),
        lambda p: p["relations"].append(relation("dub", "jamaica", "anchoring")),
        lambda p: node(p, "dub").update(kind="expression"),
    ],
)
def test_b10_removed_contract_elements_are_rejected(payload, mutate):
    mutate(payload)
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


def test_b11_compatible_classification_diamond(payload):
    payload["relations"].append(relation("dub", "roots"))
    assert GenreGraph(payload).state(ref("dub")) == "global"


@pytest.mark.parametrize("missing", ["contractVersion", "globalRoots", "relations"])
def test_b13_e02_missing_configuration_is_not_an_empty_graph(payload, missing):
    del payload[missing]
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


@pytest.mark.parametrize("legacy", ["boundaries", "canonicalState", "isUnacceptedRoot"])
def test_removed_boundary_fields_are_rejected(payload, legacy):
    if legacy == "boundaries":
        payload[legacy] = []
    else:
        node(payload, "dub")[legacy] = "canonical" if legacy == "canonicalState" else True
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


def test_b13_classification_cycle(payload):
    payload["relations"].append(relation("reggae", "dub"))
    with pytest.raises(GraphValidationError, match="Cycle in classification") as caught:
        GenreGraph(payload)
    assert caught.value.paths[0][0] == caught.value.paths[0][-1]


def test_x01_country_and_usa_selections(payload):
    graph = GenreGraph(payload)
    assert graph.selected_nodes(ref("country"), scope="restricted") == set(map(ref, ["country", "bluegrass"]))
    assert graph.selected_nodes(ref("country"), scope="expressions") == set(
        map(ref, ["french-country", "french-bluegrass"])
    )
    assert graph.selected_nodes(ref("country")) == set(
        map(ref, ["country", "bluegrass", "french-country", "french-bluegrass"])
    )
    assert graph.selected_nodes(ref("france")) >= set(map(ref, ["french-country", "french-bluegrass"]))
    assert {ref("french-country"), ref("french-bluegrass")}.isdisjoint(graph.selected_nodes(ref("usa")))
    assert graph.selected_nodes(ref("usa")) == {ref("usa")}


def test_x02_normalization_keeps_usa_and_french_country(payload):
    graph = GenreGraph(payload)
    assert graph.normalize_attributions(map(ref, ["usa", "french-country"])) == set(map(ref, ["usa", "french-country"]))
    assert graph.normalize_attributions(map(ref, ["country", "bluegrass"])) == {ref("bluegrass")}
    assert graph.ancestors(ref("french-bluegrass"), "restricted") == set(map(ref, ["france", "world"]))


def test_scopes_split_the_restricted_from_the_expressions(payload):
    graph = GenreGraph(payload)
    restricted = graph.selected_nodes(ref("reggae"), scope="restricted")
    expressions = graph.selected_nodes(ref("reggae"), scope="expressions")
    assert restricted == set(map(ref, ["reggae", "roots", "dub", "reggae-fusion"]))
    assert not restricted & expressions
    assert ref("reggae") not in expressions
    assert graph.selected_nodes(ref("reggae"), scope="extended") == restricted | expressions
    assert ref("french-dub") in expressions and ref("french-reggae-child") in expressions
    assert graph.selected_nodes(ref("france"), scope="expressions") == frozenset()
    with pytest.raises(GraphValidationError, match="Invalid selection scope"):
        graph.selected_nodes(ref("country"), scope="all")


def test_regional_selection_respects_child_localization(payload):
    payload["nodes"].extend([genre("shared-parent"), genre("local-child")])
    payload["relations"].extend(
        [
            relation("shared-parent", "france"),
            relation("shared-parent", "jamaica"),
            relation("local-child", "france"),
            relation("local-child", "shared-parent"),
        ]
    )
    graph = GenreGraph(payload)
    assert graph.edge_kind(ref("local-child"), ref("shared-parent")) == "restricted"
    assert ref("local-child") in graph.selected_nodes(ref("shared-parent"), scope="restricted")
    assert ref("local-child") in graph.selected_nodes(ref("france"), scope="restricted")
    for scope in ("restricted", "extended", "expressions"):
        assert ref("local-child") not in graph.selected_nodes(ref("jamaica"), scope=scope)
    for node_id in graph.node_ids:
        restricted = graph.selected_nodes(node_id, scope="restricted")
        expressions = graph.selected_nodes(node_id, scope="expressions")
        assert graph.selected_nodes(node_id, scope="extended") == restricted | expressions


def access_ancestors(graph, start):
    """Independent walk: lineage and explicit expression ancestors, plus the node's own regions and their ancestors."""
    found, pending = set(), [start]
    while pending:
        current = pending.pop()
        for parent in graph.parents(current, "lineage") | graph.parents(current, "expression"):
            if parent not in found:
                found.add(parent)
                pending.append(parent)
    regions = set(graph.regions(start)) if not graph.node(start)["isOverview"] else {start}
    pending = list(regions)
    while pending:
        current = pending.pop()
        for parent in graph.parents(current, "membership"):
            if parent not in regions:
                regions.add(parent)
                pending.append(parent)
    return found | (regions - {start})


def test_selection_is_the_inverse_of_typed_access(payload):
    graph = GenreGraph(payload)
    for member in graph.node_ids:
        for ancestor in graph.node_ids - {member}:
            assert (ancestor in access_ancestors(graph, member)) == (
                member in graph.selected_nodes(ancestor, scope="extended")
            ), (member, ancestor)


def test_m01_m02_m03_m04_m16_exact_scoped_song_sets(payload):
    graph = GenreGraph(payload)
    assignments = {
        "jamaican-dub-song": {ref("jamaican-dub")},
        "french-dub-song": {ref("french-dub")},
        "british-dub-song": {ref("british-dub")},
        "unlocalized-dub-song": {ref("dub")},
        "jamaican-roots-song": {ref("jamaican-roots")},
        "french-roots-song": {ref("french-roots")},
        "genreless-song": set(),
    }

    def songs(key, scope="extended"):
        selected = graph.selected_nodes(ref(key), scope=scope)
        return {song for song, genres in assignments.items() if genres & selected}

    assert songs("dub", "restricted") == {"unlocalized-dub-song"}
    assert songs("dub", "expressions") == {"jamaican-dub-song", "french-dub-song", "british-dub-song"}
    assert songs("dub") == songs("dub", "restricted") | songs("dub", "expressions")
    assert songs("jamaica") == {"jamaican-dub-song", "jamaican-roots-song"}
    assert songs("france") == {"french-dub-song", "french-roots-song"}
    assert songs("britain") == {"british-dub-song"}
    assert songs("roots", "restricted") == set()
    assert songs("roots") == {"jamaican-roots-song", "french-roots-song"}
    assert ref("dub") not in graph.selected_nodes(ref("jamaica"))


def test_r01_r02_r03_r20_umbrella_uses_all_accepted_children(payload):
    graph = GenreGraph(payload)
    assert graph.node(ref("ancient-rome"))["isUmbrella"] is False
    assert graph.node(ref("brittany"))["isUmbrella"] is True
    assert graph.refinement_nodes([ref("ancient-rome")]) == frozenset()
    assert graph.refinement_nodes([ref("brittany")]) == {ref("brittany")}
    payload["relations"].append(relation("breton-rock", "ancient-rome"))
    with pytest.raises(GraphValidationError, match="Contradictory isUmbrella"):
        GenreGraph(payload)
    node(payload, "ancient-rome")["isUmbrella"] = True
    assert GenreGraph(payload).children(ref("ancient-rome"), "membership") == {ref("breton-rock")}


def test_childless_overview_is_not_an_umbrella(payload):
    graph = GenreGraph(payload)
    assert graph.node(ref("usa"))["isUmbrella"] is False
    assert graph.refinement_nodes([ref("usa")]) == frozenset()
    node(payload, "usa")["isUmbrella"] = True
    with pytest.raises(GraphValidationError, match="Contradictory isUmbrella on LOCAL:usa: expected False"):
        GenreGraph(payload)


def test_curated_umbrella_genre_needs_a_classification_child(payload):
    node(payload, "reggae")["isUmbrella"] = True
    node(payload, "dub")["isUmbrella"] = False
    graph = GenreGraph(payload)
    assert graph.node(ref("reggae"))["isUmbrella"] is True
    assert graph.refinement_nodes([ref("reggae")]) == {ref("reggae")}
    assert graph.refinement_nodes([ref("dub")]) == frozenset()
    node(payload, "french-dub")["isUmbrella"] = True
    with pytest.raises(GraphValidationError, match="Umbrella genre without classification child") as caught:
        GenreGraph(payload)
    assert "remove it from the umbrella list or give it a child" in str(caught.value)
    assert caught.value.paths == ((ref("french-dub"),),)


def test_umbrella_flag_on_a_genre_must_be_boolean(payload):
    node(payload, "reggae")["isUmbrella"] = "yes"
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


def test_r06_r07_r15_normalize_before_refinement(payload):
    graph = GenreGraph(payload)
    assignments = list(map(ref, ["breton-rock", "brittany", "france", "jamaica"]))
    assert graph.normalize_attributions(assignments) == {ref("breton-rock"), ref("jamaica")}
    assert graph.refinement_nodes(assignments) == {ref("jamaica")}
    assert graph.normalize_attributions(map(ref, ["dub", "jamaica"])) == {ref("dub"), ref("jamaica")}
    assert graph.normalize_attributions(map(ref, ["dub", "french-dub"])) == {ref("french-dub")}


def test_r08_history_membership_is_directional(payload):
    graph = GenreGraph(payload)
    assert ref("kingdom-france") in graph.selected_nodes(ref("france"))
    assert graph.selected_nodes(ref("kingdom-france")) == {ref("kingdom-france")}


def test_r13_r14_r15_diamond_and_reduction_preserve_exact_reachability(payload):
    payload["relations"].append(relation("breton-rock", "britain"))
    graph = GenreGraph(payload)
    reduced = graph.reduced_regional_relations()
    assert (ref("breton-rock"), ref("france")) not in reduced
    assert (ref("breton-rock"), ref("brittany")) in reduced
    assert (ref("breton-rock"), ref("britain")) in reduced
    membership = {(child, parent) for child in graph.node_ids for parent in graph.parents(child, "membership")}
    payload["relations"] = [
        edge
        for edge in payload["relations"]
        if (edge["childId"], edge["parentId"]) in reduced or (edge["childId"], edge["parentId"]) not in membership
    ]
    after = GenreGraph(payload)
    for key in graph.node_ids:
        assert after.ancestors(key, "membership") == graph.ancestors(key, "membership")
    subgraph = graph.ancestry_subgraph(ref("breton-rock"))
    assert len({item["id"] for item in subgraph["nodes"]}) == len(subgraph["nodes"])
    assert sum(item["id"] == ref("world") for item in subgraph["nodes"]) == 1


def test_r16_cycle_through_additional_parent_is_rejected(payload):
    payload["relations"].append(relation("france", "breton-rock"))
    # Membership parents must be overviews: use a cycle consisting only of valid parent kinds.
    payload["relations"][-1] = relation("france", "brittany")
    with pytest.raises(GraphValidationError, match="Cycle in regional membership") as caught:
        GenreGraph(payload)
    assert caught.value.paths[0][0] == caught.value.paths[0][-1]


@pytest.mark.parametrize(
    ("child", "parent", "kind", "message"),
    [
        ("france", "dub", "classification", "Invalid classification scope"),
        ("dub", "jamaica", "regional_membership", "Invalid graph contract"),
        ("dub", "unknown", "classification", "Missing classification reference"),
        ("french-dub", "french-reggae", "expression_style", "Invalid graph contract"),
        ("reggae", "france", "classification", "Global root cannot be a regional member"),
        ("dub", "reggae", "classification", "Duplicate classification relation"),
        ("dub", "french-reggae", "classification", "Invalid classification scope"),
        ("french-dub", "dub", "classification", "Invalid classification scope"),
        ("jamaican-dub", "unknown", "expression", "Missing expression reference"),
        ("dub", "reggae", "expression", "Invalid expression scope"),
        ("reggae", "dub", "expression", "Invalid expression scope"),
        ("french-reggae-child", "french-reggae", "expression", "Expression duplicates classification"),
        ("dub", "dub", "expression", "Invalid expression scope"),
        ("french-dub", "france", "expression", "Invalid expression scope"),
        ("france", "reggae", "expression", "Invalid expression scope"),
        ("jamaican-dub", "dub", "expression", "Duplicate expression relation"),
    ],
)
def test_e02_invalid_scopes_and_references(payload, child, parent, kind, message):
    payload["relations"].append(relation(child, parent, kind))
    with pytest.raises(GraphValidationError, match=message):
        GenreGraph(payload)


def contract_9_example(payload):
    """Global root G, overview O, copy C of G placed in O, and regional subtype D of C."""
    payload["nodes"].extend([genre("source"), overview("copy-region", umbrella=True), genre("copy"), genre("copy-sub")])
    payload["globalRoots"].append({"nodeId": ref("source"), "provenance": provenance("source-root")})
    payload["relations"].extend(
        [
            relation("copy", "copy-region"),
            relation("copy", "source", "expression"),
            relation("copy-sub", "copy"),
        ]
    )
    return payload


def test_contract_9_example_separates_identity_from_lineage(payload):
    graph = GenreGraph(contract_9_example(payload))

    assert graph.state(ref("source")) == "global"
    assert graph.regions(ref("source")) == frozenset()
    assert graph.regions(ref("copy")) == {ref("copy-region")}
    assert graph.regions(ref("copy-sub")) == {ref("copy-region")}
    assert graph.parents(ref("copy"), "lineage") == frozenset()
    assert graph.expression_parents(ref("copy")) == {ref("source")}
    assert graph.selected_nodes(ref("source"), scope="restricted") == {ref("source")}
    assert graph.selected_nodes(ref("source"), scope="expressions") == {ref("copy"), ref("copy-sub")}
    assert graph.selected_nodes(ref("source"), scope="extended") == {ref("source"), ref("copy"), ref("copy-sub")}
    assert graph.normalize_attributions(map(ref, ["copy", "source"])) == {ref("copy")}


def test_contract_9_example_is_independent_of_relation_order(payload):
    contract_9_example(payload)
    reversed_payload = {**payload, "relations": list(reversed(payload["relations"]))}
    forward, backward = GenreGraph(payload), GenreGraph(reversed_payload)
    for key in forward.node_ids:
        for scope in ("restricted", "extended", "expressions"):
            assert forward.selected_nodes(key, scope=scope) == backward.selected_nodes(key, scope=scope)
        assert forward.expression_parents(key) == backward.expression_parents(key)


def test_contract_9_copy_without_placement_is_rejected(payload):
    contract_9_example(payload)
    payload["relations"] = [
        edge for edge in payload["relations"] if edge["type"] != "classification" or edge["childId"] != ref("copy")
    ]
    with pytest.raises(GraphValidationError, match="Genre without region or global root: LOCAL:copy"):
        GenreGraph(payload)


def test_contract_9_copy_as_classification_is_rejected(payload):
    contract_9_example(payload)
    payload["relations"] = [edge for edge in payload["relations"] if edge["type"] != "expression"]
    payload["relations"].append(relation("copy", "source"))
    with pytest.raises(GraphValidationError, match="Invalid classification scope: LOCAL:copy -> LOCAL:source"):
        GenreGraph(payload)


def test_e03_graph_roundtrip_and_snapshot_isolation(payload):
    graph = GenreGraph(payload)
    assert GenreGraph(graph.to_payload()).to_payload() == payload
    payload["nodes"].clear()
    copy = graph.to_payload()
    copy["relations"].clear()
    returned = graph.node(ref("dub"))
    returned["name"] = "mutated"
    assert graph.node(ref("dub"))["name"] == "Dub"
    children = graph.children(ref("dub"), "expression")
    assert children == set(map(ref, ["jamaican-dub", "french-dub", "british-dub"]))
    assert graph.children(ref("dub"), "lineage") == frozenset()
    assert graph.children(ref("dub"), "expression") == children


def test_e07_direct_coverage_and_scope_rules(payload):
    graph = GenreGraph(payload)
    assert ref("french-reggae-fusion") in graph.selected_nodes(ref("reggae"))
    assert ref("french-reggae-fusion") in graph.selected_nodes(ref("reggae"), scope="expressions")
    assert ref("french-reggae-fusion") not in graph.selected_nodes(ref("reggae"), scope="restricted")
    assert graph.selected_nodes(ref("dub"), include_descendants=False) == {ref("dub")}
    assert graph.selected_nodes(ref("dub"), scope="expressions", include_descendants=False) == frozenset()
    for scope in ("all", "canonical", "regional"):
        with pytest.raises(GraphValidationError, match="Invalid selection scope"):
            graph.selected_nodes(ref("france"), scope=scope)


def test_m01_e07_expression_descendants_share_only_the_scoped_population(payload):
    payload["nodes"].append(genre("local-dub-child"))
    payload["relations"].extend(
        [relation("local-dub-child", "french-dub"), relation("local-dub-child", "dub", "expression")]
    )
    graph = GenreGraph(payload)
    assert graph.state(ref("local-dub-child")) == "regional"
    assert graph.edge_kind(ref("local-dub-child"), ref("french-dub")) == "restricted"
    assert graph.parents(ref("local-dub-child"), "expression") == {ref("dub")}
    for parent in ("french-dub", "france", "world"):
        assert ref("local-dub-child") in graph.selected_nodes(ref(parent), scope="restricted")
    assert ref("local-dub-child") in graph.selected_nodes(ref("dub"))
    assert ref("local-dub-child") not in graph.selected_nodes(ref("dub"), scope="restricted")
    assert ref("local-dub-child") not in graph.selected_nodes(ref("jamaica"))
    assert graph.normalize_attributions(map(ref, ["local-dub-child", "french-dub", "france", "dub"])) == {
        ref("local-dub-child")
    }


def test_r03_r06_global_genre_transmits_its_expressions_to_regional_parents(payload):
    graph = GenreGraph(payload)
    assert graph.selected_nodes(ref("reggae-fusion")) == set(map(ref, ["reggae-fusion", "french-reggae-fusion"]))
    assert graph.selected_nodes(ref("reggae-fusion"), scope="restricted") == {ref("reggae-fusion")}
    assert ref("french-reggae-fusion") in graph.selected_nodes(ref("france"), scope="restricted")
    assert graph.normalize_attributions(map(ref, ["french-reggae-fusion", "france", "reggae-fusion"])) == {
        ref("french-reggae-fusion")
    }


def test_hip_hop_chain_widens_then_narrows_regions(payload):
    payload["nodes"].extend(
        [
            genre("hip-hop"),
            genre("european-hip-hop"),
            genre("french-rap"),
            genre("rap-marseillais"),
            overview("europe", umbrella=True),
            overview("marseille", umbrella=True),
        ]
    )
    payload["globalRoots"].append({"nodeId": ref("hip-hop"), "provenance": provenance("hip-hop-root")})
    payload["relations"].extend(
        [
            relation("europe", "world"),
            relation("france", "europe"),
            relation("marseille", "france"),
            relation("european-hip-hop", "europe"),
            relation("european-hip-hop", "hip-hop", "expression"),
            relation("french-rap", "france"),
            relation("french-rap", "european-hip-hop"),
            relation("rap-marseillais", "marseille"),
            relation("rap-marseillais", "french-rap"),
        ]
    )
    graph = GenreGraph(payload)
    assert graph.parents(ref("european-hip-hop"), "expression") == {ref("hip-hop")}
    assert graph.edge_kind(ref("french-rap"), ref("european-hip-hop")) == "restricted"
    assert graph.edge_kind(ref("rap-marseillais"), ref("french-rap")) == "restricted"
    chain = set(map(ref, ["european-hip-hop", "french-rap", "rap-marseillais"]))
    assert graph.selected_nodes(ref("hip-hop"), scope="restricted") == {ref("hip-hop")}
    assert graph.selected_nodes(ref("hip-hop"), scope="expressions") == chain
    assert graph.selected_nodes(ref("hip-hop")) == chain | {ref("hip-hop")}
    assert graph.selected_nodes(ref("european-hip-hop"), scope="restricted") == chain
    assert graph.selected_nodes(ref("french-rap"), scope="restricted") == set(
        map(ref, ["french-rap", "rap-marseillais"])
    )


def test_drill_expression_reaches_its_parent_but_not_the_parents_region(payload):
    payload["nodes"].extend([genre("drill"), genre("uk-drill"), genre("french-drill")])
    payload["globalRoots"].append({"nodeId": ref("drill"), "provenance": provenance("drill-root")})
    payload["relations"].extend(
        [
            relation("uk-drill", "britain"),
            relation("uk-drill", "drill", "expression"),
            relation("french-drill", "france"),
            relation("french-drill", "uk-drill"),
        ]
    )
    graph = GenreGraph(payload)
    assert graph.edge_kind(ref("french-drill"), ref("uk-drill")) == "expression"
    assert ref("french-drill") in graph.selected_nodes(ref("uk-drill"))
    assert ref("french-drill") not in graph.selected_nodes(ref("uk-drill"), scope="restricted")
    assert ref("french-drill") in graph.selected_nodes(ref("drill"))
    assert ref("french-drill") in graph.selected_nodes(ref("france"), scope="restricted")
    assert ref("french-drill") not in graph.selected_nodes(ref("britain"))


def test_expression_with_regional_population_selected_via_regional_root(payload):
    graph = GenreGraph(payload)
    assert graph.selected_nodes(ref("french-reggae"), scope="restricted") == set(
        map(ref, ["french-reggae", "french-reggae-child"])
    )
    assert ref("french-reggae-child") in graph.selected_nodes(ref("reggae"))
    assert ref("french-reggae-child") not in graph.selected_nodes(ref("reggae"), scope="restricted")
    assert ref("french-reggae-child") in graph.selected_nodes(ref("reggae"), scope="expressions")


def test_classified_regional_genre_is_an_expression_of_a_global_parent(payload):
    payload["relations"].append(relation("breton-rock", "country", "expression"))
    graph = GenreGraph(payload)
    assert graph.parents(ref("breton-rock"), "expression") == {ref("country")}
    assert graph.expression_parents(ref("breton-rock")) == {ref("country")}
    assert ref("breton-rock") in graph.selected_nodes(ref("country"), scope="expressions")


def test_r16_membership_cycle_is_invalid(payload):
    payload["relations"].append(relation("world", "brittany"))
    with pytest.raises(GraphValidationError, match="Cycle in regional membership") as caught:
        GenreGraph(payload)
    assert caught.value.paths[0][0] == caught.value.paths[0][-1]


def test_e07_normalization_preserves_every_inclusive_selection(payload):
    graph = GenreGraph(payload)
    direct = graph.node_ids
    normalized = graph.normalize_attributions(direct)
    for selected in graph.node_ids:
        population = graph.selected_nodes(selected)
        assert bool(direct & population) == bool(normalized & population)


def test_r17_goryeo_child_with_another_display_parent_is_not_a_leaf(payload):
    for key, label, umbrella in (
        ("goryeo", "Goryeo", True),
        ("later-silla", "Later Silla", False),
        ("korea", "Korea", True),
    ):
        payload["nodes"].append(
            {
                "id": ref(key),
                "name": label,
                "isOverview": True,
                "isUmbrella": umbrella,
            }
        )
    node(payload, "later-silla")["displayParentId"] = ref("korea")
    payload["relations"].extend(
        [
            relation("later-silla", "goryeo"),
            relation("later-silla", "korea"),
        ]
    )
    graph = GenreGraph(payload)
    assert graph.children(ref("goryeo"), "membership") == {ref("later-silla")}
    assert graph.selected_nodes(ref("goryeo")) == set(map(ref, ["goryeo", "later-silla"]))
    assert graph.refinement_nodes([ref("goryeo")]) == {ref("goryeo")}
    assert graph.refinement_nodes([ref("later-silla")]) == set()


@pytest.mark.parametrize("key", ["sasanian-empire", "gascony", "bosnia-herzegovina-socialist", "later-silla"])
def test_r18_named_structural_witnesses_reuse_one_identity_with_parallel_parents(payload, key):
    payload["nodes"].append(
        {
            "id": ref(key),
            "name": key,
            "isOverview": True,
            "isUmbrella": False,
            "displayParentId": ref("france"),
        }
    )
    # These deliberately synthetic parents exercise graph shape, not historical geography.
    payload["relations"].extend(
        [
            relation(key, "france"),
            relation(key, "britain"),
        ]
    )
    graph = GenreGraph(payload)
    assert sum(item["id"] == ref(key) for item in graph.to_payload()["nodes"]) == 1
    assert ref(key) in graph.selected_nodes(ref("france")) & graph.selected_nodes(ref("britain"))
    assert graph.parents(ref(key), "membership") == set(map(ref, ["france", "britain"]))


def test_e03_legacy_metadata_survives_semantic_roundtrip(payload):
    metadata = {
        "side": "pop",
        "scene": "commercial",
        "summary": "Summary",
        "description": "Description",
        "summarySourceUrl": "https://example.org/source",
        "image": {
            "url": "https://example.org/image",
            "pageUrl": "https://example.org/page",
            "author": None,
            "license": "CC0",
            "licenseUrl": None,
        },
    }
    node(payload, "bluegrass").update(metadata)
    payload["nodes"].append({**genre("alt-country"), "scene": "underground"})
    payload["relations"].append(relation("alt-country", "country"))
    graph = GenreGraph(payload)
    assert GenreGraph(graph.to_payload()).to_payload() == payload
    assert all(graph.node(ref("bluegrass"))[key] == value for key, value in metadata.items())


@pytest.mark.parametrize(
    ("field", "value"),
    [("side", "core"), ("scene", "unknown"), ("image", {}), ("summary", "")],
)
def test_e02_invalid_legacy_metadata_rejected(payload, field, value):
    node(payload, "dub")[field] = value
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


def test_e02_identity_limit_matches_sql_storage(payload):
    node(payload, "dub")["id"] = "LOCAL:" + "x" * 250
    with pytest.raises(GraphValidationError, match="too long"):
        GenreGraph(payload)


def merge_provenance():
    return provenance("merge")


def test_merged_moves_relations_and_removes_the_source(payload):
    graph = GenreGraph(payload)
    merged = graph.merged(ref("roots"), ref("dub"), merge_provenance())
    assert ref("roots") not in merged.node_ids
    assert merged.parents(ref("jamaican-roots"), "expression") == {ref("dub")}
    assert merged.parents(ref("dub"), "classification") == {ref("reggae")}
    assert merged.state(ref("dub")) == "global"
    assert graph.node_ids >= {ref("roots")}


def test_merged_is_idempotent_and_ignores_a_missing_source(payload):
    merged = GenreGraph(payload).merged(ref("roots"), ref("dub"), merge_provenance())
    assert merged.merged(ref("roots"), ref("dub"), merge_provenance()) is merged


def test_merged_root_into_its_global_descendant_passes_rootship_on(payload):
    merged = GenreGraph(payload).merged(ref("reggae"), ref("dub"), merge_provenance(), operation="replace")
    assert {root["nodeId"] for root in merged.to_payload()["globalRoots"]} == {ref("dub"), ref("country")}
    assert merged.parents(ref("roots"), "classification") == {ref("dub")}
    assert merged.parents(ref("dub"), "classification") == frozenset()
    assert all(merged.state(ref(key)) == "global" for key in ["dub", "roots", "reggae-fusion"])


def test_merged_rejects_a_root_that_would_become_a_regional_member(payload):
    with pytest.raises(GraphValidationError, match="changes the state of"):
        GenreGraph(payload).merged(ref("reggae"), ref("french-reggae"), merge_provenance(), operation="replace")


def test_merge_into_a_regional_target_moves_expressions_to_it(payload):
    merged = GenreGraph(payload).merged(ref("reggae-fusion"), ref("french-reggae"), merge_provenance())
    assert merged.state(ref("french-reggae")) == "regional"
    assert merged.parents(ref("french-reggae-fusion"), "expression") == {ref("french-reggae")}


def test_replace_hands_a_global_original_to_a_regional_target_and_is_refused(payload):
    with pytest.raises(GraphValidationError, match="Invalid expression scope"):
        GenreGraph(payload).merged(ref("reggae-fusion"), ref("french-reggae"), merge_provenance(), operation="replace")


def test_merged_overview_recomputes_umbrella(payload):
    merged = GenreGraph(payload).merged(ref("brittany"), ref("ancient-rome"), merge_provenance())
    assert merged.node(ref("ancient-rome"))["isUmbrella"] is True
    assert merged.children(ref("ancient-rome"), "membership") == {ref("breton-rock")}


def test_merged_overview_without_remaining_members_is_not_an_umbrella(payload):
    payload["nodes"].extend([overview("c"), overview("p", umbrella=True)])
    payload["relations"].append(relation("c", "p"))
    merged = GenreGraph(payload).merged(ref("c"), ref("p"), merge_provenance())
    assert merged.node(ref("p"))["isUmbrella"] is False


def test_overview_with_only_overview_members_is_an_umbrella(payload):
    graph = GenreGraph(payload)
    assert graph.node(ref("world"))["isUmbrella"] is True
    node(payload, "world")["isUmbrella"] = False
    with pytest.raises(GraphValidationError, match="Contradictory isUmbrella on LOCAL:world: expected True"):
        GenreGraph(payload)


def test_with_derived_umbrellas_derives_overviews_and_keeps_genres(payload):
    node(payload, "usa")["isUmbrella"] = True
    node(payload, "world")["isUmbrella"] = False
    node(payload, "reggae")["isUmbrella"] = True
    before = deepcopy(payload)
    derived = with_derived_umbrellas(payload)
    assert payload == before
    flags = {item["id"]: item.get("isUmbrella") for item in derived["nodes"]}
    assert flags[ref("usa")] is False
    assert flags[ref("world")] is True
    assert flags[ref("reggae")] is True
    GenreGraph(derived)


def test_merged_keeps_the_target_genre_umbrella_flag(payload):
    # Regional children of dub are expressions, not subtypes: a same-scope child keeps it an umbrella.
    payload["nodes"].extend([genre("dub-sub"), genre("roots-sub")])
    payload["relations"].extend([relation("dub-sub", "dub"), relation("roots-sub", "roots")])
    node(payload, "dub")["isUmbrella"] = True
    merged = GenreGraph(payload).merged(ref("roots"), ref("dub"), merge_provenance())
    assert merged.node(ref("dub"))["isUmbrella"] is True
    node(payload, "dub")["isUmbrella"] = False
    node(payload, "roots")["isUmbrella"] = True
    merged = GenreGraph(payload).merged(ref("roots"), ref("dub"), merge_provenance())
    assert merged.node(ref("dub"))["isUmbrella"] is False


def test_merged_rejects_an_umbrella_genre_losing_its_last_child(payload):
    node(payload, "french-reggae")["isUmbrella"] = True
    with pytest.raises(GraphValidationError, match="Umbrella genre without classification child"):
        GenreGraph(payload).merged(ref("french-reggae-child"), ref("french-reggae"), merge_provenance())


def test_merged_rejects_cycles_kinds_and_unknown_target(payload):
    graph = GenreGraph(payload)
    with pytest.raises(GraphValidationError, match="Cycle in regional membership"):
        graph.merged(ref("world"), ref("brittany"), merge_provenance())
    with pytest.raises(GraphValidationError, match="an overview and a non-overview"):
        graph.merged(ref("dub"), ref("jamaica"), merge_provenance())
    with pytest.raises(GraphValidationError, match="Unknown merge target"):
        graph.merged(ref("dub"), ref("nowhere"), merge_provenance())
    with pytest.raises(GraphValidationError, match="into itself"):
        graph.merged(ref("dub"), ref("dub"), merge_provenance())


def test_d01_derivation_and_influence_are_inert(payload):
    before = GenreGraph(payload)
    payload["relations"].extend(
        [
            relation("jamaican-dub", "french-reggae", "derivation"),
            relation("french-dub", "jamaican-dub", "influence"),
        ]
    )
    graph = GenreGraph(payload)
    assert graph.parents(ref("jamaican-dub"), "derivation") == {ref("french-reggae")}
    assert graph.children(ref("french-reggae"), "derivation") == {ref("jamaican-dub")}
    assert graph.parents(ref("french-dub"), "influence") == {ref("jamaican-dub")}
    for key in graph.node_ids:
        assert graph.state(key) == before.state(key)
        for scope in ("restricted", "extended", "expressions"):
            assert graph.selected_nodes(key, scope=scope) == before.selected_nodes(key, scope=scope)
    for child, parent in [("jamaican-dub", "french-reggae"), ("french-dub", "jamaican-dub")]:
        attributions = {ref(child), ref(parent)}
        assert graph.normalize_attributions(attributions) == attributions
    assert GenreGraph(graph.to_payload()).to_payload() == payload


def test_d01_contract_4_is_rejected(payload):
    payload["contractVersion"] = 4
    payload["canonicalRoots"] = payload.pop("globalRoots")
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


@pytest.mark.parametrize("kind", ["derivation", "influence"])
@pytest.mark.parametrize(("child", "parent"), [("france", "dub"), ("dub", "france"), ("dub", "dub")])
def test_d02_invalid_descriptive_scope(payload, kind, child, parent):
    payload["relations"].append(relation(child, parent, kind))
    with pytest.raises(GraphValidationError, match=f"Invalid {kind} scope"):
        GenreGraph(payload)


@pytest.mark.parametrize(
    ("child", "parent", "kind", "message"),
    [
        ("french-reggae", "reggae", "influence", "Expression duplicates influence"),
        ("french-reggae", "roots", "expression", "Expression has several originals"),
    ],
)
def test_d02_derivation_and_expression_rejections(payload, child, parent, kind, message):
    payload["relations"].append(relation(child, parent, kind))
    with pytest.raises(GraphValidationError, match=message):
        GenreGraph(payload)


@pytest.mark.parametrize(
    ("child", "parent", "style"),
    [
        ("french-reggae-child", "french-reggae", "classification"),
        ("french-reggae", "reggae", "expression"),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_d03_historical_derivation_coexists_with_style_on_the_same_pair(payload, child, parent, style, reverse):
    before = GenreGraph(payload)
    origin, developed = (parent, child) if reverse else (child, parent)
    payload["relations"].append(relation(origin, developed, "derivation"))
    graph = GenreGraph(payload)

    assert graph.parents(ref(origin), "derivation") == {ref(developed)}
    assert graph.children(ref(developed), "derivation") == {ref(origin)}
    assert graph.parents(ref(child), style) == before.parents(ref(child), style) == {ref(parent)}
    assert graph.parents(ref(child), "influence") == before.parents(ref(child), "influence")
    for node in (ref(child), ref(parent)):
        for scope in ("restricted", "extended", "expressions"):
            assert graph.selected_nodes(node, scope=scope) == before.selected_nodes(node, scope=scope)


@pytest.mark.parametrize("kind", ["derivation", "influence"])
@pytest.mark.parametrize(
    ("child", "parent"),
    [("roots", "dub"), ("dub", "french-reggae"), ("french-reggae", "dub"), ("french-dub", "french-reggae")],
    ids=["global-global", "global-regional", "regional-global", "regional-regional"],
)
def test_d02_history_and_influence_are_accepted_in_every_scope(payload, kind, child, parent):
    before = GenreGraph(payload)
    payload["relations"].append(relation(child, parent, kind))
    graph = GenreGraph(payload)
    assert graph.parents(ref(child), kind) == {ref(parent)}
    for key in graph.node_ids:
        assert graph.state(key) == before.state(key)
        for scope in ("restricted", "extended", "expressions"):
            assert graph.selected_nodes(key, scope=scope) == before.selected_nodes(key, scope=scope)


@pytest.mark.parametrize("original", ["reggae", "french-reggae"])
def test_d02_expression_of_a_regional_genre_accepts_a_global_or_regional_original(payload, original):
    payload["relations"].append(relation("breton-rock", original, "expression"))
    graph = GenreGraph(payload)
    assert graph.state(ref("breton-rock")) == "regional"
    assert graph.expression_parents(ref("breton-rock")) == {ref(original)}
    assert ref(original) in graph.ancestors(ref("breton-rock"), "expression")


def test_d02_derivation_and_classification_on_different_parents_coexist(payload):
    child, parent = "jamaican-dub", "reggae"
    before = GenreGraph(payload)
    payload["relations"].append(relation(child, parent, "derivation"))
    graph = GenreGraph(payload)

    assert graph.parents(ref(child), "membership") == {ref("jamaica")}
    assert graph.parents(ref(child), "derivation") == {ref(parent)}
    assert graph.parents(ref(child), "influence") == frozenset()
    assert graph.children(ref(parent), "derivation") == {ref(child)}
    for scope in ("restricted", "extended", "expressions"):
        assert graph.selected_nodes(ref(parent), scope=scope) == before.selected_nodes(ref(parent), scope=scope)
    assert graph.to_payload() == payload


@pytest.mark.parametrize("child", ["jamaican-dub"])
@pytest.mark.parametrize("parent", ["reggae", "french-reggae"])
@pytest.mark.parametrize("kinds", list(permutations(("derivation", "influence"))))
def test_d02_influence_doubling_a_derivation_is_rejected_in_any_edge_order(payload, child, parent, kinds):
    payload["relations"].extend(relation(child, parent, kind) for kind in kinds)

    with pytest.raises(GraphValidationError, match="Influence is already implied by derivation") as caught:
        GenreGraph(payload)
    assert caught.value.paths == ((ref(child), ref(parent)),)


@pytest.mark.parametrize(("child", "parent"), [("dub", "reggae"), ("french-reggae-child", "french-reggae")])
def test_d02_influence_can_double_a_classification(payload, child, parent):
    payload["relations"].append(relation(child, parent, "influence"))
    graph = GenreGraph(payload)

    assert graph.parents(ref(child), "influence") == {ref(parent)}
    assert ref(parent) in graph.parents(ref(child), "lineage")


def test_roots_reggae_classification_with_reverse_influence(payload):
    payload["relations"].append(relation("reggae", "roots", "influence"))
    graph = GenreGraph(payload)

    assert graph.parents(ref("roots"), "lineage") == {ref("reggae")}
    assert graph.parents(ref("reggae"), "influence") == {ref("roots")}
    assert graph.parents(ref("roots"), "influence") == frozenset()


def test_classification_splits_into_lineage_and_membership_views(payload):
    graph = GenreGraph(payload)

    assert graph.parents(ref("french-dub"), "lineage") == frozenset()
    assert graph.parents(ref("french-dub"), "expression") == {ref("dub")}
    assert graph.parents(ref("french-dub"), "membership") == {ref("france")}
    assert graph.parents(ref("french-dub"), "classification") == {ref("france")}
    assert ref("french-dub") in graph.children(ref("france"), "classification")
    assert ref("brittany") in graph.children(ref("france"), "membership")
    assert graph.children(ref("france"), "lineage") == frozenset()
    with pytest.raises(KeyError):
        graph.parents(ref("french-dub"), "regional_membership")


def test_overview_cannot_be_classified_under_a_genre(payload):
    payload["relations"].append(relation("jamaica", "reggae"))
    with pytest.raises(GraphValidationError, match="Invalid classification scope"):
        GenreGraph(payload)


def test_ancestry_subgraph_keeps_classification_edges_to_overviews(payload):
    subgraph = GenreGraph(payload).ancestry_subgraph(ref("breton-rock"))

    assert {edge["type"] for edge in subgraph["relations"]} == {"classification"}
    assert (ref("breton-rock"), ref("brittany")) in {
        (edge["childId"], edge["parentId"]) for edge in subgraph["relations"]
    }


@pytest.mark.parametrize(
    ("child", "kind", "message"),
    [
        ("dub", "classification", None),
        ("jamaican-dub", "derivation", "Influence is already implied by derivation"),
    ],
)
def test_merged_collision_with_an_influence(payload, child, kind, message):
    payload["nodes"].extend([genre("old"), genre("new")])
    payload["globalRoots"].extend(
        {"nodeId": ref(key), "provenance": provenance(f"{key}-root")} for key in ("old", "new")
    )
    payload["relations"].extend([relation(child, "old", "influence"), relation(child, "new", kind)])
    graph = GenreGraph(payload)
    if message:
        with pytest.raises(GraphValidationError, match=message):
            graph.merged(ref("old"), ref("new"), merge_provenance())
        return
    merged = graph.merged(ref("old"), ref("new"), merge_provenance())
    assert merged.parents(ref(child), "influence") == {ref("new")}
    assert ref("new") in merged.parents(ref(child), "lineage")


def test_d02_reverse_influence_is_valid_on_a_derived_pair(payload):
    payload["relations"].extend(
        [relation("jamaican-dub", "reggae", "derivation"), relation("reggae", "jamaican-dub", "influence")]
    )
    graph = GenreGraph(payload)

    assert graph.parents(ref("reggae"), "influence") == {ref("jamaican-dub")}
    assert ref("reggae") not in graph.selected_nodes(ref("jamaican-dub"))


@pytest.mark.parametrize("kind", ["derivation", "influence"])
def test_d03_descriptive_cycle_is_rejected(payload, kind):
    payload["relations"] += [relation("dub", "french-dub", kind), relation("french-dub", "dub", kind)]
    with pytest.raises(GraphValidationError, match=f"Cycle in {kind}"):
        GenreGraph(payload)


def test_mutual_regional_expressions_are_a_cycle(payload):
    payload["relations"] += [
        relation("breton-rock", "french-reggae-child", "expression"),
        relation("french-reggae-child", "breton-rock", "expression"),
    ]
    with pytest.raises(GraphValidationError, match="Cycle in access"):
        GenreGraph(payload)


def test_contract_6_requires_is_overview_on_every_node(payload):
    del node(payload, "dub")["isOverview"]
    with pytest.raises(GraphValidationError, match=r"Invalid graph contract at nodes\.\d+"):
        GenreGraph(payload)


@pytest.mark.parametrize("version", [5, 7])
def test_older_contracts_are_rejected(payload, version):
    payload["contractVersion"] = version
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


@pytest.mark.parametrize("key", ["dub", "usa"])
@pytest.mark.parametrize(("field", "value"), [("overviewType", "current"), ("overviewProvenance", provenance("x"))])
def test_overview_fields_are_rejected_in_contract_8(payload, key, field, value):
    node(payload, key)[field] = value
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)


def test_overview_cannot_be_classified_under_a_genre(payload):
    payload["relations"].append(relation("france", "dub"))
    with pytest.raises(GraphValidationError, match="cannot be classified under a non-overview genre"):
        GenreGraph(payload)


def test_state_rejects_an_unknown_identity(payload):
    with pytest.raises(KeyError):
        GenreGraph(payload).state(ref("nowhere"))


# Contract 7: ``succession`` links a predecessor overview to its successor and is never containment.


def succession_payload(extra_nodes=(), extra_relations=(), succession_kind="succession"):
    """R (Russia, current), U (USSR, historical), E under U, RE a Russian expression of E."""
    return {
        "contractVersion": 9,
        "curationExportedOn": "2026-11-14T00:00:00Z",
        "nodes": [
            overview("r", umbrella=True),
            overview("u", umbrella=True),
            genre("e"),
            genre("re"),
            *extra_nodes,
        ],
        "relations": [
            relation("u", "r", succession_kind),
            relation("e", "u"),
            relation("re", "e"),
            relation("re", "r"),
            *extra_relations,
        ],
        "globalRoots": [],
    }


def test_succession_case_validates_where_a_classification_was_broader():
    with pytest.raises(
        GraphValidationError, match=r"Genre is broader than its classification parent: LOCAL:re -> LOCAL:e"
    ):
        GenreGraph(succession_payload(succession_kind="classification"))
    graph = GenreGraph(succession_payload())
    assert graph.regions(ref("re")) == {ref("r")}
    assert graph.regions(ref("e")) == {ref("u")}
    assert graph.edge_kind(ref("re"), ref("e")) == "expression"
    assert graph.parents(ref("u"), "succession") == {ref("r")}
    assert graph.children(ref("r"), "succession") == {ref("u")}
    assert graph.ancestors(ref("u"), "succession") == {ref("r")}
    assert graph.descendants(ref("r"), "succession") == {ref("u")}
    assert graph.parents(ref("u"), "membership") == set()
    assert graph.parents(ref("u"), "classification") == set()
    assert graph.selected_nodes(ref("r"), scope="restricted") == {ref(k) for k in ("r", "u", "e", "re")}
    assert graph.normalize_attributions(map(ref, ["r", "e"])) == {ref("e")}


def test_overview_with_only_succession_children_is_not_an_umbrella():
    extra = [overview("u2", umbrella=False)]
    GenreGraph(succession_payload(extra, [relation("u2", "r", "succession")]))
    extra = [overview("u2", umbrella=True)]
    with pytest.raises(GraphValidationError, match="Contradictory isUmbrella"):
        GenreGraph(succession_payload(extra, [relation("u2", "r", "succession")]))


def test_succession_between_overviews_only():
    with pytest.raises(GraphValidationError, match="Invalid succession scope"):
        GenreGraph(succession_payload(extra_relations=[relation("e", "r", "succession")]))
    with pytest.raises(GraphValidationError, match="Invalid succession scope"):
        GenreGraph(succession_payload(extra_relations=[relation("r", "r", "succession")]))


def test_succession_duplicates_are_rejected():
    with pytest.raises(GraphValidationError, match="Duplicate succession relation"):
        GenreGraph(succession_payload(extra_relations=[relation("u", "r", "succession")]))
    with pytest.raises(GraphValidationError, match="Succession duplicates a classification"):
        GenreGraph(succession_payload(extra_relations=[relation("u", "r")]))


def test_succession_and_membership_cycle_is_rejected():
    with pytest.raises(GraphValidationError, match="Cycle in regional ancestry"):
        GenreGraph(succession_payload(extra_relations=[relation("r", "u")]))


def test_succession_display_parent():
    payload = succession_payload()
    node(payload, "u")["displayParentId"] = ref("r")
    node(payload, "re")["displayParentId"] = ref("e")
    GenreGraph(payload)
    node(payload, "re")["displayParentId"] = ref("u")
    with pytest.raises(GraphValidationError, match="Display parent is not an accepted parent"):
        GenreGraph(payload)


def test_succession_reduces_genre_memberships_but_not_overview_ones():
    extra = [genre("g"), genre("c"), overview("x")]
    relations = [
        relation("g", "u"),
        relation("g", "r"),
        relation("c", "g"),
        relation("x", "u"),
        relation("x", "r"),
    ]
    graph = GenreGraph(succession_payload(extra, relations))
    assert graph.regions(ref("g")) == {ref("u"), ref("r")}
    assert graph.regions(ref("c")) == {ref("u")}
    reduced = graph.reduced_regional_relations()
    assert (ref("g"), ref("u")) in reduced
    assert (ref("g"), ref("r")) not in reduced
    assert {(ref("x"), ref("u")), (ref("x"), ref("r"))} <= reduced


def test_succession_ancestry_subgraph_keeps_the_succession_edge():
    graph = GenreGraph(succession_payload())
    subgraph = graph.ancestry_subgraph(ref("u"))
    assert [(r["childId"], r["parentId"], r["type"]) for r in subgraph["relations"]] == [
        (ref("u"), ref("r"), "succession")
    ]
    assert {n["id"] for n in subgraph["nodes"]} == {ref("u"), ref("r")}


def test_merging_a_predecessor_into_its_successor_drops_the_succession():
    merged = GenreGraph(succession_payload()).merged(ref("u"), ref("r"), provenance("merge"))
    assert ref("u") not in merged.node_ids
    assert merged.parents(ref("e"), "membership") == {ref("r")}
    assert merged.children(ref("r"), "succession") == set()


def test_merge_that_turns_a_succession_into_a_classification_keeps_the_classification():
    extra = [overview("u3")]
    relations = [relation("u3", "r"), relation("u3", "u", "succession")]
    graph = GenreGraph(succession_payload(extra, relations))
    merged = graph.merged(ref("u"), ref("r"), provenance("merge"))
    assert merged.parents(ref("u3"), "classification") == {ref("r")}
    assert merged.parents(ref("u3"), "succession") == set()


def test_contract_6_is_rejected(payload):
    payload["contractVersion"] = 6
    with pytest.raises(GraphValidationError, match="Invalid graph contract"):
        GenreGraph(payload)
