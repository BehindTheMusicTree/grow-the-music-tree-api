"""CPU cost of rendering the grouped genre counts (#846): the recursive camelCase renderer against the direct one.

Renders the same 6,261-row response data (the staging size) with both renderers, checks the bytes are identical,
and reports the paired median CPU time per render. Local microbenchmark, no database:

    DJANGO_SETTINGS_MODULE=tests.settings PYTHONPATH=. uv run --frozen python -m benchmarks.grouped_rendering
"""

import django

django.setup()

import random
import statistics
import time
import uuid

from djangorestframework_camel_case.render import CamelCaseJSONRenderer
from rest_framework.response import Response

from grow.view.grouped_selection_counts_renderer import GroupedSelectionCountsRenderer

ROWS = 6261
PAIRS = 30
MEDIA_TYPE = "application/json"


def build_rows():
    rng = random.Random(846)
    rows = [
        {
            "genre_id": uuid.UUID(int=rng.getrandbits(128)),
            "catalogue_count": rng.randrange(0, 5000),
            "playable_count": rng.randrange(0, 5000),
        }
        for _ in range(ROWS - 1)
    ]
    rows.append({"genre_id": None, "catalogue_count": 3, "playable_count": 2})
    return {"results": rows}


def render(renderer, response):
    context = {"response": response, "request": None}
    start = time.process_time_ns()
    body = renderer.render(response.data, MEDIA_TYPE, context)
    return body, time.process_time_ns() - start


def main():
    data = build_rows()
    response = Response(data)
    legacy, direct = CamelCaseJSONRenderer(), GroupedSelectionCountsRenderer()
    legacy_body, _ = render(legacy, response)
    direct_body, _ = render(direct, response)
    if legacy_body != direct_body:
        raise SystemExit("rendered bodies differ")
    render(legacy, response)
    render(direct, response)

    legacy_ms, direct_ms = [], []
    for pair in range(PAIRS):
        order = (legacy, direct) if pair % 2 == 0 else (direct, legacy)
        for renderer in order:
            _, elapsed = render(renderer, response)
            (legacy_ms if renderer is legacy else direct_ms).append(elapsed / 1e6)

    legacy_median = statistics.median(legacy_ms)
    direct_median = statistics.median(direct_ms)
    paired = statistics.median(direct / legacy for legacy, direct in zip(legacy_ms, direct_ms, strict=True))
    print(f"rows={ROWS} bytes={len(direct_body)} pairs={PAIRS}")
    print(f"legacy median={legacy_median:.2f} ms direct median={direct_median:.2f} ms")
    print(f"paired median change={100 * (paired - 1):+.1f}%")


if __name__ == "__main__":
    main()
