import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory

from the_music_tree_api_kit.view.middleware.CamelToSnakeMiddleware import CamelToSnakeMiddleware


def _run(request):
    seen = {}

    def get_response(req):
        seen["request"] = req
        return "response"

    assert CamelToSnakeMiddleware(get_response)(request) == "response"
    return seen["request"]


def test_json_body_keys_are_converted_recursively():
    payload = {"playCount": 1, "nestedObject": {"innerKey": "v"}, "itemList": [{"subKey": 1}, "plain"]}
    request = RequestFactory().post("/", data=json.dumps(payload), content_type="application/json")

    seen = _run(request)

    assert seen.data == {
        "play_count": 1,
        "nested_object": {"inner_key": "v"},
        "item_list": [{"sub_key": 1}, {}],
    }


def test_json_top_level_list_is_converted_item_by_item():
    request = RequestFactory().post("/", data=json.dumps([{"aKey": 1}]), content_type="application/json")

    assert _run(request).data == [{"a_key": 1}]


def test_empty_json_body_gives_empty_data():
    # RequestFactory drops CONTENT_TYPE for an empty body, so set it explicitly.
    request = RequestFactory().generic("POST", "/", data=b"", CONTENT_TYPE="application/json")

    assert _run(request).data == {}


def test_invalid_json_body_gives_empty_data():
    request = RequestFactory().post("/", data="{not json", content_type="application/json")

    assert _run(request).data == {}


def test_multipart_form_fields_and_files_are_converted():
    upload = SimpleUploadedFile("cover.png", b"img", content_type="image/png")
    request = RequestFactory().post("/", data={"displayName": "x", "tagList": ["a", "b"], "coverImage": upload})

    seen = _run(request)

    assert seen.POST == {"display_name": "x", "tag_list": ["a", "b"]}
    assert list(seen._files) == ["cover_image"]


def test_multipart_without_files_keeps_files_untouched():
    request = RequestFactory().post("/", data={"displayName": "x"})

    seen = _run(request)

    assert seen.POST == {"display_name": "x"}
    assert not seen.FILES


def test_query_parameters_are_converted_and_multi_values_kept():
    request = RequestFactory().get("/", data={"pageSize": "10", "genreName": ["rock", "jazz"]})

    seen = _run(request)

    assert seen.GET.getlist("page_size") == ["10"]
    assert seen.GET.getlist("genre_name") == ["rock", "jazz"]
    assert "pageSize" not in seen.GET


def test_request_without_body_or_query_is_untouched():
    request = RequestFactory().get("/")

    seen = _run(request)

    assert not seen.GET
    assert not hasattr(seen, "data")
