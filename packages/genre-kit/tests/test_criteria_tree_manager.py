import pytest
from django.contrib.auth import get_user_model
from the_music_tree_api_kit.exception.validation.app.AppValidationException import AppValidationException
from the_music_tree_api_kit.exception.validation.FieldValidationErrorCode import FieldValidationErrorCode

from tests.fixture_app.models import Criteria, CriteriaPlaylist, Genre, Track, TrackPlaylistRel
from the_music_tree_genre_kit.criteria.playlist.bootstrap_criterialess_playlists_for_user import (
    bootstrap_criterialess_playlists_for_user,
)
from the_music_tree_genre_kit.criteria.type.CriteriaType import CriteriaType
from the_music_tree_genre_kit.criteria.type.CriteriaTypePks import CriteriaTypePks
from the_music_tree_genre_kit.serializer.model.criteria.input.tree_import.serializer import CriteriaTreeImportSerializer
from the_music_tree_genre_kit.serializer.model.criteria.input.tree_node import CriteriaTreeNodeSerializer


@pytest.fixture
def user():
    return get_user_model().objects.create(username="fixture-user")


@pytest.fixture
def genre_type():
    return CriteriaType.objects.create(pk=int(CriteriaTypePks.GENRE), label="genre")


@pytest.fixture
def tag_type():
    return CriteriaType.objects.create(pk=int(CriteriaTypePks.TAG), label="tag")


@pytest.fixture
def make(user, genre_type, tag_type):
    bootstrap_criterialess_playlists_for_user(user=user, criteria_playlist_model=CriteriaPlaylist)

    def make(name, parent=None, criteria_type=genre_type, **kwargs):
        criteria = Criteria.objects.create(user=user, _name=name, parent=parent, **kwargs)
        if criteria.type_id != criteria_type.pk:
            criteria.type = criteria_type
            criteria.save(update_fields=["type"])
        CriteriaPlaylist.objects.create(user=user, type=criteria_type, criteria=criteria)
        return criteria

    return make


def playlist_has(criteria, track):
    return TrackPlaylistRel.objects.filter(playlist=criteria.criteria_playlist, track=track).exists()


def error_code(callable_):
    with pytest.raises(AppValidationException) as exc_info:
        callable_()
    return exc_info.value.field_validation_error_code


@pytest.mark.django_db
def test_track_flows_into_every_ancestor_playlist(user, make):
    rock = make("Rock")
    fusion = make("Fusion", parent=rock)
    nu = make("Nu", parent=fusion)

    track = Track.objects.create(user=user, genre=nu)

    assert set(nu.primary_ascendants()) == {fusion.pk, rock.pk}
    assert [degree for _ascendant, degree in nu.primary_ascendants().values()] == [1, 2]
    assert all(playlist_has(criteria, track) for criteria in (nu, fusion, rock))

    Track.objects.update_instance(track, genre=rock)
    assert playlist_has(rock, track)
    assert not playlist_has(fusion, track) and not playlist_has(nu, track)


@pytest.mark.django_db
def test_reparenting_moves_tracks_between_ancestor_playlists(user, make):
    rock, jazz = make("Rock"), make("Jazz")
    fusion = make("Fusion", parent=rock)
    track = Track.objects.create(user=user, genre=fusion)

    Criteria.objects.update_instance(fusion, parent=jazz)

    assert playlist_has(jazz, track) and playlist_has(fusion, track)
    assert not playlist_has(rock, track)
    fusion.refresh_from_db()
    assert fusion.root_id == jazz.pk


@pytest.mark.django_db
def test_parent_invariants_are_enforced(make, tag_type):
    rock = make("Rock")
    fusion = make("Fusion", parent=rock)
    mood = make("Mood", criteria_type=tag_type)

    assert error_code(lambda: make("Cross", parent=mood)) == FieldValidationErrorCode.REFERENCE_INVALID
    assert (
        error_code(lambda: Criteria.objects.update_instance(rock, parent=rock))
        == FieldValidationErrorCode.SELF_REFERENCE
    )
    rock.refresh_from_db()  # the failed update left its in-memory parent behind
    assert (
        error_code(lambda: Criteria.objects.update_instance(rock, parent=fusion))
        == FieldValidationErrorCode.ANCESTOR_REFERENCE
    )


@pytest.mark.django_db
def test_deleting_a_parent_reparents_its_children_to_the_nearest_survivor(make):
    rock = make("Rock")
    fusion = make("Fusion", parent=rock)
    nu = make("Nu", parent=fusion)

    Criteria.objects.delete_instance(fusion)

    nu.refresh_from_db()
    assert nu.parent == rock and nu.root == rock


def import_tree(user, tree_name, tree):
    Genre.objects.import_criteria_tree(user, {"tree_name": tree_name, "tree": tree})


@pytest.mark.django_db
def test_import_scopes_by_tree_name_and_round_trips_the_tree(user, genre_type):
    global_tree = [{"name": "Rock", "id": "Q11399", "children": []}]
    regional_tree = [
        {
            "name": "Fusion",
            "id": "Q1",
            "children": [{"name": "Nu Fusion", "id": "Q2", "children": []}],
        }
    ]
    import_tree(user, "global", global_tree)
    import_tree(user, "regional", regional_tree)
    import_tree(user, "global", global_tree)

    fusion = Genre.objects.get(user=user, wikidata_id="Q1")
    nu_fusion = Genre.objects.get(user=user, wikidata_id="Q2")
    assert fusion.parent is None and nu_fusion.root_id == fusion.pk
    assert {degree for _ascendant, degree in nu_fusion.primary_ascendants().values()} == {1}

    exported_regional = Genre.objects.build_criteria_tree(user, tree_name="regional")
    assert [node["name"] for node in exported_regional] == ["Fusion"]
    assert [child["name"] for child in exported_regional[0]["children"]] == ["Nu Fusion"]


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["primary_parents", "secondary_parents"])
def test_import_rejects_the_removed_parent_refs(user, genre_type, field):
    tree = [{"name": "Fusion", "id": "Q3", "children": [], field: ["Q404"]}]
    serializer = CriteriaTreeImportSerializer(data={"tree_name": "regional", "tree": tree})
    assert not serializer.is_valid()
    assert serializer.errors[field]["code"] == "unknown"


@pytest.mark.django_db
def test_import_flags_name_conflict_instead_of_failing(user, make, tag_type):
    make("Arabesque", criteria_type=tag_type)
    import_tree(user, "global", [{"name": "Pub rock", "id": "Q1431327", "children": []}])
    regional = [
        {"name": "pub rock", "id": "Q16250593", "children": []},
        {"name": "arabesque", "id": "Q623824", "children": []},
    ]
    import_tree(user, "regional", regional)
    import_tree(user, "regional", regional)

    global_row = Genre.objects.get(user=user, wikidata_id="Q1431327")
    assert (global_row.name, global_row.has_name_conflict) == ("Pub rock", False)
    flagged = Genre.objects.filter(user=user, has_name_conflict=True).order_by("wikidata_id")
    assert [g.name for g in flagged] == ["pub rock (Q16250593)", "arabesque (Q623824)"]

    Genre.objects.filter(pk=flagged[0].pk).update(
        _name="pub rock (Australia)", is_manually_edited=True, has_name_conflict=False
    )
    import_tree(user, "regional", regional)
    assert Genre.objects.get(user=user, wikidata_id="Q16250593").name == "pub rock (Australia)"


@pytest.mark.django_db
def test_import_flags_umbrella_and_rewrites_it_even_on_locked_rows(user, genre_type):
    tree = [{"name": "Techno", "id": "Q170611", "is_umbrella": True, "children": [{"name": "Acid techno", "id": "Q1"}]}]
    import_tree(user, "global", tree)
    assert Genre.objects.get(user=user, wikidata_id="Q170611").is_umbrella
    assert not Genre.objects.get(user=user, wikidata_id="Q1").is_umbrella

    Genre.objects.filter(user=user, wikidata_id="Q170611").update(is_manually_edited=True)
    tree[0]["is_umbrella"] = False
    import_tree(user, "global", tree)
    assert not Genre.objects.get(user=user, wikidata_id="Q170611").is_umbrella


@pytest.mark.django_db
def test_import_sets_scene_and_rewrites_it_even_on_locked_rows(user, genre_type):
    tree = [
        {
            "name": "Core electronic",
            "id": "LOCAL:core-electronic",
            "children": [
                {"name": "Electronic dance music", "id": "Q851213", "scene": "commercial"},
                {"name": "Underground electronic", "id": "LOCAL:underground", "scene": "underground"},
            ],
        }
    ]
    import_tree(user, "global", tree)
    assert Genre.objects.get(user=user, wikidata_id="Q851213").scene == "commercial"
    assert Genre.objects.get(user=user, wikidata_id="LOCAL:core-electronic").scene is None

    Genre.objects.filter(user=user, wikidata_id="Q851213").update(is_manually_edited=True)
    tree[0]["children"][0]["scene"] = "underground"
    tree[0]["children"][1]["scene"] = "commercial"
    import_tree(user, "global", tree)
    assert Genre.objects.get(user=user, wikidata_id="Q851213").scene == "underground"

    del tree[0]["children"][0]["scene"]
    del tree[0]["children"][1]["scene"]
    import_tree(user, "global", tree)
    assert Genre.objects.get(user=user, wikidata_id="Q851213").scene is None


IMAGE = {
    "url": "https://upload.wikimedia.org/a.jpg",
    "page_url": "https://commons.wikimedia.org/wiki/File:A.jpg",
    "author": "Jane Doe",
    "license": "CC BY-SA 4.0",
    "license_url": "https://creativecommons.org/licenses/by-sa/4.0/",
}


def _genre_image(user, key):
    genre = Genre.objects.get(user=user, wikidata_id=key)
    return genre.image_url, genre.image_author, genre.image_license


@pytest.mark.django_db
def test_import_sets_replaces_and_removes_the_image(user, genre_type):
    tree = [{"name": "Techno", "id": "Q170611", "image": IMAGE, "children": [{"name": "Acid", "id": "Q1"}]}]
    import_tree(user, "global", tree)
    assert _genre_image(user, "Q170611") == (IMAGE["url"], "Jane Doe", "CC BY-SA 4.0")
    assert _genre_image(user, "Q1") == (None, None, None)

    tree[0]["image"] = {**IMAGE, "url": "https://upload.wikimedia.org/b.jpg", "author": None}
    import_tree(user, "global", tree)
    assert _genre_image(user, "Q170611") == ("https://upload.wikimedia.org/b.jpg", None, "CC BY-SA 4.0")

    del tree[0]["image"]
    import_tree(user, "global", tree)
    assert _genre_image(user, "Q170611") == (None, None, None)


@pytest.mark.django_db
def test_import_rewrites_the_image_even_on_locked_rows(user, genre_type):
    tree = [
        {"name": "Techno", "id": "Q170611", "image": IMAGE, "children": [{"name": "Acid", "id": "Q1"}]},
    ]
    import_tree(user, "global", tree)
    Genre.objects.filter(user=user, wikidata_id__in=["Q170611", "Q1"]).update(is_manually_edited=True)

    tree[0]["image"] = {**IMAGE, "url": "https://upload.wikimedia.org/b.jpg"}
    tree[0]["children"][0]["image"] = IMAGE
    import_tree(user, "global", tree)
    assert _genre_image(user, "Q170611")[0] == "https://upload.wikimedia.org/b.jpg"
    assert _genre_image(user, "Q1")[0] == IMAGE["url"]

    del tree[0]["image"]
    import_tree(user, "global", tree)
    assert _genre_image(user, "Q170611") == (None, None, None)


@pytest.mark.parametrize(
    "image",
    [
        {**IMAGE, "url": "http://upload.wikimedia.org/a.jpg"},
        {**IMAGE, "license": ""},
        {**IMAGE, "extra": 1},
        "not-an-object",
    ],
)
def test_tree_node_serializer_rejects_an_invalid_image(image):
    serializer = CriteriaTreeNodeSerializer("tree", data={"name": "Techno", "id": "Q170611", "image": image})
    with pytest.raises(Exception, match=r"(?i)image"):
        serializer.is_valid(raise_exception=True)


def test_tree_node_serializer_accepts_a_valid_or_null_image():
    for image in (IMAGE, None):
        serializer = CriteriaTreeNodeSerializer("tree", data={"name": "Techno", "id": "Q170611", "image": image})
        assert serializer.is_valid(raise_exception=True)


@pytest.mark.django_db
def test_incomplete_image_hits_the_db_backstop_as_a_validation_error(user, genre_type):
    with pytest.raises(AppValidationException, match="image needs a url"):
        import_tree(user, "global", [{"name": "Techno", "id": "Q170611", "image": {"url": IMAGE["url"]}}])


def _split_tree(*children):
    return [{"name": "Core electronic", "id": "LOCAL:core-electronic", "children": list(children)}]


COMMERCIAL_NODE = {"name": "Electronic dance music", "id": "Q851213", "scene": "commercial"}
UNDERGROUND_NODE = {"name": "Underground electronic", "id": "LOCAL:underground", "scene": "underground"}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "children",
    [
        [COMMERCIAL_NODE, UNDERGROUND_NODE, {"name": "Techno", "id": "Q170611"}],
        [COMMERCIAL_NODE, {"name": "Techno", "id": "Q170611"}],
        [COMMERCIAL_NODE, {**UNDERGROUND_NODE, "scene": "commercial"}],
    ],
    ids=["stray-third-child", "missing-underground", "two-commercial"],
)
def test_import_rejects_scene_split_that_is_not_one_of_each(user, genre_type, children):
    with pytest.raises(AppValidationException) as raised:
        import_tree(user, "global", _split_tree(*children))

    assert "Core electronic" in str(raised.value.message)
    assert not Genre.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_import_accepts_scene_split_with_descendants_under_each_scene(user, genre_type):
    tree = _split_tree(
        {**COMMERCIAL_NODE, "children": [{"name": "House", "id": "Q20502"}, {"name": "Trance", "id": "Q170435"}]},
        {**UNDERGROUND_NODE, "children": [{"name": "Techno", "id": "Q170611"}]},
    )

    import_tree(user, "global", tree)

    assert Genre.objects.filter(user=user).count() == 6


@pytest.mark.django_db
def test_import_flags_unaccepted_root_until_parented_or_locked(user, genre_type):
    tree = [
        {"name": "Rock", "id": "Q11399", "children": []},
        {"name": "Pala", "id": "Q15724583", "children": [], "is_unaccepted_root": True},
    ]
    import_tree(user, "global", tree)
    flagged = Genre.objects.filter(user=user, is_unaccepted_root=True)
    assert [g.wikidata_id for g in flagged] == ["Q15724583"]

    parented = [{"name": "Rock", "id": "Q11399", "children": [{"name": "Pala", "id": "Q15724583", "children": []}]}]
    import_tree(user, "global", parented)
    assert not Genre.objects.filter(user=user, is_unaccepted_root=True).exists()

    import_tree(user, "global", tree)
    Genre.objects.filter(user=user, wikidata_id="Q15724583").update(is_unaccepted_root=False, is_manually_edited=True)
    import_tree(user, "global", tree)
    assert not Genre.objects.get(user=user, wikidata_id="Q15724583").is_unaccepted_root


@pytest.mark.django_db
def test_import_post_apply_check_ignores_same_qid_in_other_tree(user, genre_type):
    import_tree(user, "regional", [{"name": "Fusion", "id": "Q1", "children": []}])
    # Locked, so the global import can't adopt it and the QID ends up in both trees.
    Genre.objects.filter(user=user, wikidata_id="Q1").update(is_manually_edited=True)
    import_tree(
        user,
        "global",
        [{"name": "Rock", "id": "Q11399", "children": [{"name": "Fusion", "id": "Q1", "children": []}]}],
    )
    assert Genre.objects.filter(user=user, wikidata_id="Q1").count() == 2


@pytest.mark.django_db
def test_import_adopts_genre_moved_from_the_other_tree(user, genre_type):
    import_tree(user, "global", [{"name": "Metal", "id": "Q1", "children": []}])
    regional = [
        {
            "name": "Heavy metal",
            "id": "Q38848",
            "children": [{"name": "Regional metal", "id": "Q2", "children": []}],
        },
        {"name": "Folk", "id": "Q3", "children": []},
    ]
    import_tree(user, "regional", regional)
    moved = Genre.objects.get(user=user, wikidata_id="Q38848")
    locked = Genre.objects.get(user=user, wikidata_id="Q3")
    Genre.objects.filter(pk=locked.pk).update(is_manually_edited=True)

    global_tree = [
        {
            "name": "Metal",
            "id": "Q1",
            "children": [
                {"name": "Heavy metal", "id": "Q38848", "children": []},
                {"name": "Folk", "id": "Q3", "children": []},
            ],
        }
    ]
    import_tree(user, "global", global_tree)
    adopted = Genre.objects.get(user=user, wikidata_id="Q38848")
    assert (adopted.pk, adopted.tree_name, adopted.name, adopted.has_name_conflict) == (
        moved.pk,
        "global",
        "Heavy metal",
        False,
    )
    assert adopted.parent_id == Genre.objects.get(user=user, wikidata_id="Q1").pk
    assert set(Genre.objects.filter(user=user, wikidata_id="Q3").values_list("tree_name", "_name")) == {
        ("regional", "Folk"),
        ("global", "Folk (Q3)"),
    }

    import_tree(user, "regional", [{"name": "Regional metal", "id": "Q2", "children": []}])
    assert Genre.objects.get(user=user, wikidata_id="Q38848").pk == moved.pk
    regional_metal = Genre.objects.get(user=user, wikidata_id="Q2")
    assert (regional_metal.tree_name, regional_metal.parent) == ("regional", None)
