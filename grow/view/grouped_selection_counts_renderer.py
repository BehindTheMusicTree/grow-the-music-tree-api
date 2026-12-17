from djangorestframework_camel_case.render import CamelCaseJSONRenderer
from rest_framework.renderers import JSONRenderer


class GroupedSelectionCountsRenderer(CamelCaseJSONRenderer):
    """Renders the grouped counts (#846) without walking their rows through the recursive camelCase conversion.

    Every row has the same three keys, so they are renamed directly. Other payloads, errors included, keep the
    generic CamelCaseJSONRenderer behaviour.
    """

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if _is_grouped_success(data, renderer_context):
            wire = {
                "results": [
                    {
                        "genreId": row["genre_id"],
                        "catalogueCount": row["catalogue_count"],
                        "playableCount": row["playable_count"],
                    }
                    for row in data["results"]
                ]
            }
            return JSONRenderer.render(self, wire, accepted_media_type, renderer_context)
        return super().render(data, accepted_media_type, renderer_context)


def _is_grouped_success(data, renderer_context) -> bool:
    return (
        renderer_context is not None
        and renderer_context["response"].status_code == 200
        and isinstance(data, dict)
        and data.keys() == {"results"}
    )
