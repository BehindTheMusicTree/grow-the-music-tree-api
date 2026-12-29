"""`GET genres/tree/`, served from a cache: the response depends only on the database, and `GenreTreeVersion.token`
moves in the transaction of every write to a table the tree reads."""

import hashlib
from typing import Any

from django.core.cache import cache
from django.http import HttpResponse
from django.utils.cache import get_conditional_response
from rest_framework.request import Request

from grow.genre_graph.selection import require_reference_graph
from grow.genre_graph.snapshot import graph_snapshot
from grow.genre_graph.song_selection import genre_tree
from grow.model.genre_tree_version.GenreTreeVersion import GenreTreeVersion

# Bump when the payload's keys, order or the way a value is computed change: the token only moves on database writes,
# so clients would otherwise keep getting 304 for the old representation.
GENRE_TREE_PAYLOAD_VERSION = 2
# One entry, replaced in place: the stored ETag tells which tree it holds, so memory does not grow with the write rate.
_CACHE_KEY = f"genre-tree:v{GENRE_TREE_PAYLOAD_VERSION}"
_TTL_SECONDS = 24 * 3600


def genre_tree_response(request: Request, renderer_context: dict[str, Any]) -> HttpResponse:
    renderer, media_type = request.accepted_renderer, request.accepted_media_type
    indent = renderer.get_indent(media_type, renderer_context)
    etag, response, payload = _read(request, indent)
    if response is None:
        # Rendered outside the read snapshot, which only has to cover the queries.
        body = renderer.render(payload, media_type, renderer_context)
        # An indented body is never stored: any caller could otherwise keep replacing the compact one.
        if indent is None:
            cache.set(_CACHE_KEY, (etag, body), _TTL_SECONDS)
        response = HttpResponse(body, content_type=renderer.media_type)
    response["ETag"] = etag
    response["Cache-Control"] = "no-cache"
    return response


@graph_snapshot
def _read(request: Request, indent: int | None) -> tuple[str, HttpResponse | None, dict | None]:
    """The ETag, and either a finished response (304 or stored body) or the payload to render."""
    dataset = require_reference_graph()
    key = f"{_CACHE_KEY}:{GenreTreeVersion.current_token()}:{indent}"
    etag = f'"{hashlib.sha256(key.encode()).hexdigest()}"'
    not_modified = get_conditional_response(request, etag=etag)
    if not_modified is not None:
        return etag, not_modified, None
    if indent is None:
        stored = cache.get(_CACHE_KEY)
        if stored is not None and stored[0] == etag:
            return etag, HttpResponse(stored[1], content_type=request.accepted_renderer.media_type), None
    return etag, None, genre_tree(dataset.revision)
