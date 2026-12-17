from grow.curation.identity import resolve_merges


def test_chain_resolves_to_its_end():
    assert resolve_merges({"A": "B", "B": "C"}) == ({"A": "C", "B": "C"}, set())


def test_cycle_maps_to_itself_and_is_reported():
    assert resolve_merges({"A": "B", "B": "A"}) == ({"A": "A", "B": "B"}, {"A", "B"})


def test_self_merge_is_a_loop():
    assert resolve_merges({"A": "A"}) == ({"A": "A"}, {"A"})


def test_source_leading_into_a_cycle_is_reported_too():
    resolved, looping = resolve_merges({"T": "A", "A": "B", "B": "A"})

    assert looping == {"T", "A", "B"}
    assert resolved["T"] == "T"
