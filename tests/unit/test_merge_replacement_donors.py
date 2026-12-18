from grow.curation.rule_set import find_graph_violations


def _merge(source, target, operation):
    return ("genre_merges", f"{source}\t{target}", {"operation": operation})


def test_two_replacement_donors_for_one_target_are_a_violation():
    violations = find_graph_violations([_merge("LOCAL:a", "Q1", "replace"), _merge("LOCAL:b", "Q1", "replace")], set())

    donors = [v for v in violations if v.kind == "merge_replacement_donors"]
    assert [v.items for v in donors] == [frozenset({"Q1", "LOCAL:a", "LOCAL:b"})]


def test_a_replacement_beside_merges_into_the_same_target_is_not_a_violation():
    rows = [_merge("LOCAL:a", "Q1", "replace"), _merge("LOCAL:b", "Q1", "merge"), _merge("LOCAL:c", "Q1", "merge")]

    assert not [v for v in find_graph_violations(rows, set()) if v.kind == "merge_replacement_donors"]


def test_replacements_through_a_merge_chain_into_one_target_are_a_violation():
    violations = find_graph_violations(
        [_merge("LOCAL:a", "LOCAL:b", "replace"), _merge("LOCAL:b", "Q1", "replace")], set()
    )

    donors = [v for v in violations if v.kind == "merge_replacement_donors"]
    assert [v.items for v in donors] == [frozenset({"Q1", "LOCAL:a", "LOCAL:b"})]


def test_a_replacement_followed_by_a_merge_in_its_chain_is_a_violation():
    violations = find_graph_violations(
        [_merge("LOCAL:a", "LOCAL:b", "replace"), _merge("LOCAL:b", "Q1", "merge")], set()
    )

    chain = [v for v in violations if v.kind == "merge_replacement_chain"]
    assert [v.items for v in chain] == [frozenset({"LOCAL:a", "LOCAL:b"})]
    assert not [v for v in violations if v.kind == "merge_replacement_donors"]


def test_a_merge_followed_by_a_replacement_in_its_chain_is_not_a_violation():
    violations = find_graph_violations(
        [_merge("LOCAL:a", "LOCAL:b", "merge"), _merge("LOCAL:b", "Q1", "replace")], set()
    )

    assert not [v for v in violations if v.kind in ("merge_replacement_chain", "merge_replacement_donors")]
