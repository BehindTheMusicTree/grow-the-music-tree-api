import pytest

from grow.genre_graph.tmt_ids import TMT_ID_PATTERN, _carries_id, _fresh_tmt_id, mint_tmt_id


def test_mint_is_stable_and_well_formed():
    # Pinned: the value is the contract between environments that bind the same identity.
    assert mint_tmt_id("Q11399") == "tmtg_zs7ty43dt0"
    assert mint_tmt_id("Q11366") == "tmtg_r84akh4q8k"
    assert TMT_ID_PATTERN.fullmatch(mint_tmt_id("Q11399"))
    assert TMT_ID_PATTERN.fullmatch(mint_tmt_id("LOCAL:pop-reggae"))


def test_retry_attempt_gives_another_id():
    assert mint_tmt_id("Q11399", 0) == mint_tmt_id("Q11399")
    assert mint_tmt_id("Q11399", 1) == "tmtg_q90c2pvda0"


def test_fresh_id_skips_candidates_already_held():
    taken = {mint_tmt_id("Q11399")}

    assert _fresh_tmt_id("Q11399", taken) == mint_tmt_id("Q11399", 1)
    assert taken == {mint_tmt_id("Q11399"), mint_tmt_id("Q11399", 1)}


@pytest.mark.parametrize(
    ("source", "target", "target_unbound", "sources_to_target", "carried"),
    [
        # R2: a new target that replaces exactly one identity takes the id, whatever the source kind.
        ("LOCAL:pop-reggae", "Q98528253", True, ["LOCAL:pop-reggae"], True),
        ("Q111", "Q222", True, ["Q111"], True),
        # R2 refused when several identities point to the new target.
        ("LOCAL:a", "Q98528253", True, ["LOCAL:a", "LOCAL:b"], False),
        # R3: a LOCAL identity replaced by an existing Wikidata item, as the only LOCAL source.
        ("LOCAL:x", "Q11366", False, ["LOCAL:x"], True),
        ("LOCAL:x", "Q11366", False, ["LOCAL:x", "LOCAL:y"], False),
        # R4: any other shared target leaves a redirect behind.
        ("Q111", "Q222", False, ["Q111"], False),
        ("LOCAL:x", "LOCAL:dub", False, ["LOCAL:x"], False),
        # Characterization before #861: the same shape carries the id whether the curator meant a replacement or a merge.
        # The explicit `operation` replaces this inference, so this case is expected to change then.
        ("LOCAL:underground-electronic", "Q7883674", False, ["LOCAL:underground-electronic"], True),
    ],
)
def test_handover_only_for_a_rename_or_a_local_replacement(source, target, target_unbound, sources_to_target, carried):
    assert _carries_id(source, target, target_unbound, sources_to_target) is carried
