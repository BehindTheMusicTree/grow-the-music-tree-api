from grow.curation.identity import resolve_pairs


def test_chain_resolves_to_its_end():
    resolution = resolve_pairs([("A", "B"), ("B", "C")])

    assert resolution.targets == {"A": "C", "B": "C"}
    assert resolution.looping == set()
    assert resolution.unresolved == set()


def test_cycle_maps_to_itself_and_is_reported():
    resolution = resolve_pairs([("A", "B"), ("B", "A")])

    assert resolution.targets == {"A": "A", "B": "B"}
    assert resolution.looping == {"A", "B"}


def test_self_merge_is_a_loop():
    resolution = resolve_pairs([("A", "A")])

    assert resolution.targets == {"A": "A"}
    assert resolution.looping == {"A"}


def test_source_leading_into_a_cycle_is_reported_too():
    resolution = resolve_pairs([("T", "A"), ("A", "B"), ("B", "A")])

    assert resolution.looping == {"T", "A", "B"}
    assert resolution.targets["T"] == "T"


def test_two_targets_then_conflict_without_a_chosen_target():
    resolution = resolve_pairs([("S", "B"), ("S", "A")])

    assert resolution.conflicts == {"S": ("A", "B")}
    assert resolution.unresolved == {"S"}
    assert "S" not in resolution.targets


def test_chain_reaching_a_conflicting_source_is_unresolved_too():
    resolution = resolve_pairs([("X", "S"), ("S", "A"), ("S", "B"), ("Y", "A")])

    assert resolution.unresolved == {"S", "X"}
    assert resolution.targets == {"Y": "A"}


def test_duplicate_identical_pair_is_not_a_conflict():
    resolution = resolve_pairs([("S", "A"), ("S", "A")])

    assert resolution.conflicts == {}
    assert resolution.targets == {"S": "A"}
