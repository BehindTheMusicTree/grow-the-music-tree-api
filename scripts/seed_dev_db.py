"""Seeds an empty dev DB with the perf/fixtures Gold snapshot, through the same endpoints and order as the nightly sync."""

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "grow.settings")

import django

django.setup()

from grow.model.criteria.children.genre.Genre import Genre
from perf.curation_export import record_graph_export
from perf.gold_graph import (
    GRAPH,
    SONGS,
    assignments_part,
    import_body,
    load_graph,
    load_songs,
    resolve_songs,
    run_body,
    songs_part,
)

BASE_URL = f"http://127.0.0.1:{os.environ['APP_PORT']}"
API_KEY = os.environ["PIPELINE_API_KEY"]
HEALTH_TIMEOUT_S = 120


def log(message: str) -> None:
    print(f"[seed-dev-db] {message}", flush=True)


def call(method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None) -> dict:
    request = urllib.request.Request(
        f"{BASE_URL}/v1/{path}", data=body, method=method, headers={"X-API-Key": API_KEY, **(headers or {})}
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)


def wait_for_server() -> None:
    deadline = time.monotonic() + HEALTH_TIMEOUT_S
    while True:
        try:
            urllib.request.urlopen(f"{BASE_URL}/health/", timeout=5).close()
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(2)
        else:
            return


def _json_headers() -> dict[str, str]:
    return {"Content-Type": "application/json"}


def _wait_for_task(path: str, label: str) -> dict:
    while (polled := call("GET", path))["status"] not in ("success", "failure"):
        time.sleep(2)
    if polled["status"] != "success":
        raise SystemExit(f"{label} failed: {polled}")
    return polled


def seed() -> None:
    graph = load_graph()
    record_graph_export(graph)
    log(f"importing {GRAPH}")
    task_id = call("POST", "genres/graph/import-runs/", json.dumps(import_body(graph)).encode(), _json_headers())[
        "taskId"
    ]
    # Songs bind to the imported genres, so wait for the graph merge.
    revisions = _wait_for_task(f"genres/graph/import/{task_id}/status/", "genre graph import")["result"]
    log(f"importing {SONGS}")
    songs = load_songs()
    resolved = resolve_songs(graph, songs)
    runs = "library/songs/songs/import-runs/"
    run_id = call("POST", runs, json.dumps(run_body(revisions)).encode(), _json_headers())["runId"]
    headers = {"Content-Type": "application/x-ndjson", "Content-Encoding": "gzip"}
    call("PUT", f"{runs}{run_id}/parts/0/", songs_part(songs), headers)
    call("PUT", f"{runs}{run_id}/assignments/parts/0/", assignments_part(resolved), headers)
    call("POST", f"{runs}{run_id}/commit/")
    log("graph imported; songs are merging in the worker")


if __name__ == "__main__":
    if Genre.objects.exists():
        log("DB already has genres, skipping")
    else:
        wait_for_server()
        seed()
