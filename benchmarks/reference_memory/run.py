"""Measure the memory of place changesets through the HTTP API, in capped containers of the production image."""

import argparse
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from verdict import failures

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CURATION_KEY = "benchmark-curation-key"
CHANGESETS = "/v1/reference/changesets/"
MB = 1024 * 1024

# Place IDs of the contract's fixture and of the synthetic leaves, so concurrent sequences never share one.
PLACE = "Q142"
OTHER_PLACE = "Q9000001"
THIRD_PLACE = "Q9000002"

SAMPLER = """while true; do
  echo "$(cat /sys/fs/cgroup/memory.current) $(grep '^anon ' /sys/fs/cgroup/memory.stat | cut -d' ' -f2)"
  sleep 0.02
done"""

PROCESSES = """for d in /proc/[0-9]*; do
  # Anchored: this very script also mentions gunicorn.
  tr '\\0' ' ' < $d/cmdline 2>/dev/null | grep -q '^[^ ]*python[^ ]* [^ ]*/gunicorn ' || continue
  awk -v pid=${d#/proc/} '/^VmRSS/{rss=$2} /^VmHWM/{hwm=$2} END{print pid, rss, hwm}' $d/status
done"""


def sh(*args: str, check: bool = True) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(args[:4])} failed:\n{result.stdout[-2000:]}{result.stderr[-4000:]}")
    return result.stdout


class Stack:
    """A disposable Postgres, Redis and API image on their own network."""

    def __init__(self, image: str, cap: str, work: Path):
        self.image, self.cap, self.work = image, cap, work
        self.name = f"refmem-{uuid.uuid4().hex[:8]}"
        self.db, self.redis, self.api = (f"{self.name}-{role}" for role in ("db", "redis", "api"))

    def __enter__(self):
        try:
            sh("docker", "network", "create", self.name)
            sh(
                "docker", "run", "-d", "--name", self.db, "--network", self.name, "-e", "POSTGRES_PASSWORD=postgres",
                "-e", "POSTGRES_DB=gtmt_api", "postgres:16.4",
            )  # fmt: skip
            sh("docker", "run", "-d", "--name", self.redis, "--network", self.name, "redis:7.4-alpine")
            self._wait(lambda: sh("docker", "exec", self.db, "pg_isready", "-h", "127.0.0.1", check=False), "accepting")
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        for container in (self.api, self.db, self.redis):
            sh("docker", "rm", "-f", "-v", container, check=False)
        sh("docker", "network", "rm", self.name, check=False)

    @staticmethod
    def _wait(probe, expected: str, seconds: int = 180) -> None:
        deadline = time.monotonic() + seconds
        while expected not in probe():
            if time.monotonic() > deadline:
                raise RuntimeError(f"timed out waiting for {expected!r}")
            time.sleep(0.5)

    def _env(self, database: str) -> list[str]:
        values = {
            "APP_PORT": "8000",
            "SECRET_KEY": "benchmark-secret",
            "PIPELINE_API_KEY": "benchmark-pipeline-key",
            "CURATION_API_KEY": CURATION_KEY,
            "GOOGLE_OAUTH_CLIENT_ID": "benchmark",
            "ADMIN_GOOGLE_SUB": "benchmark",
            "YOUTUBE_API_KEY": "benchmark",
            "TRUSTED_PROXY_COUNT": "0",
            "WEB_DB_STATEMENT_TIMEOUT_MS": "30000",
            "GROW_ENVIRONMENT": "local",
            "GROW_BACKGROUND_BACKEND": "legacy",
            "ALLOWED_HOSTS": "localhost,127.0.0.1",
            "DATABASE_URL": f"postgresql://postgres:postgres@{self.db}:5432/{database}",
            "REDIS_URL": f"redis://{self.redis}:6379/0",
            "DJANGO_SETTINGS_MODULE": "grow.settings",
            "PYTHONPATH": "/home/app",
        }
        return [part for key, value in values.items() for part in ("-e", f"{key}={value}")]

    def tool(self, database: str, *command: str) -> str:
        return sh(
            "docker", "run", "--rm", "--network", self.name, *self._env(database), "-v", f"{HERE}:/bench:ro",
            "-v", f"{self.work}:/work", self.image, *command,
        )  # fmt: skip

    def helper(self, database: str, *args: str) -> dict:
        output = self.tool(database, "python3", "/bench/helper.py", *args)
        return json.loads(output.strip().splitlines()[-1]) if output.strip() else {}

    def clone(self, source: str, target: str) -> None:
        sh("docker", "exec", self.db, "dropdb", "-U", "postgres", "--if-exists", "--force", target)
        sh("docker", "exec", self.db, "createdb", "-U", "postgres", "-T", source, target)

    def start_api(self, database: str) -> None:
        sh("docker", "rm", "-f", self.api, check=False)
        sh(
            "docker", "run", "-d", "--name", self.api, "--network", self.name, "--memory", self.cap,
            "--memory-swap", self.cap, "-p", "127.0.0.1:0:8000", *self._env(database), self.image,
        )  # fmt: skip
        self.url = f"http://{sh('docker', 'port', self.api, '8000').split()[0]}"
        deadline = time.monotonic() + 900
        while self.request("GET", "/health/")[0] != 200:
            if time.monotonic() > deadline or not self.running():
                raise RuntimeError(f"the API did not start (running: {self.running()}):\n{self.logs(30)}")
            time.sleep(0.5)
        # Both workers serve the authenticated path before anything is measured.
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: self.request("GET", CHANGESETS), range(16)))

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        request = urllib.request.Request(
            self.url + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-API-Key": CURATION_KEY, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return response.status, _json(response.read())
        except urllib.error.HTTPError as error:
            return error.code, _json(error.read())
        except (OSError, urllib.error.URLError) as error:
            return 0, {"error": str(error)}

    def logs(self, tail: int) -> str:
        result = subprocess.run(
            ["docker", "logs", "--tail", str(tail), self.api], capture_output=True, text=True, check=False
        )
        return result.stdout + result.stderr

    def running(self) -> bool:
        return sh("docker", "inspect", "-f", "{{.State.Running}}", self.api, check=False).strip() == "true"

    def cgroup(self, name: str) -> str:
        return sh("docker", "exec", self.api, "cat", f"/sys/fs/cgroup/{name}", check=False)

    def events(self) -> dict:
        return {key: int(value) for key, value in (line.split() for line in self.cgroup("memory.events").splitlines())}

    def processes(self) -> dict:
        output = sh("docker", "exec", self.api, "sh", "-c", PROCESSES, check=False)
        rows = (line.split() for line in output.splitlines())
        return {row[0]: {"rss": int(row[1]) * 1024, "hwm": int(row[2]) * 1024} for row in rows if len(row) == 3}


def _json(raw: bytes) -> dict:
    try:
        return json.loads(raw)
    except ValueError:
        return {"body": raw[:200].decode(errors="replace")}


class Sampler:
    def __init__(self, container: str):
        self.current, self.anon = 0, 0
        self.process = subprocess.Popen(
            ["docker", "exec", container, "sh", "-c", SAMPLER], stdout=subprocess.PIPE, text=True
        )
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            values = line.split()
            if len(values) == 2:
                self.current, self.anon = max(self.current, int(values[0])), max(self.anon, int(values[1]))

    def stop(self) -> None:
        self.process.kill()
        self.process.wait()
        self.thread.join()


class Recorder:
    """Requests of one operation, each checked against what it must answer."""

    def __init__(self, stack: Stack):
        self.stack, self.requests = stack, []

    def call(self, method: str, path: str, body: dict | None, status: int, code: str | None = None) -> dict:
        started = time.monotonic()
        got, data = self.stack.request(method, path, body)
        entry = {"request": f"{method} {path}", "status": got, "seconds": round(time.monotonic() - started, 3)}
        if got != status or (code and data.get("code") != code):
            entry["error"] = f"{method} {path}: {got} {json.dumps(data)[:300]}, expected {status} {code or ''}"
        if problems := data.get("problems") or data.get("conflicts"):
            entry["error"] = f"{method} {path}: {json.dumps(problems)[:300]}"
        self.requests.append(entry)
        return data


def measured(stack: Stack, operation) -> dict:
    measure = {
        "startup_peak": int(stack.cgroup("memory.peak") or 0),
        "baseline": int(stack.cgroup("memory.current") or 0),
        "events_before": stack.events(),
        "pids_before": sorted(stack.processes()),
    }
    recorder = Recorder(stack)
    sampler = Sampler(stack.api)
    time.sleep(0.3)
    try:
        operation(recorder)
    except KeyError as error:
        recorder.requests.append({"error": f"response without {error}"})
    finally:
        time.sleep(0.3)
        sampler.stop()
    processes = stack.processes()
    return {
        **measure,
        "requests": recorder.requests,
        "sampled_max": sampler.current,
        "sampled_anon_max": sampler.anon,
        "peak": int(stack.cgroup("memory.peak") or 0),
        "events_after": stack.events(),
        "pids_after": sorted(processes),
        "processes": processes,
        "running": stack.running(),
    }


def change(value: dict, place_id: str, label: str) -> dict:
    return {
        "reason": "review",
        "base": {"regionEdition": 1, "genreEdition": None},
        "changes": [{"objectType": "place", "objectId": place_id, "value": {**value, "label": label}}],
    }


def create(record: Recorder, value: dict, place_id: str, label: str) -> str:
    return record.call("POST", CHANGESETS, change(value, place_id, label), 201)["uuid"]


def edit(record: Recorder, value: dict, place_id: str, draft: dict) -> str:
    body = {**change(value, place_id, f"{place_id} edited"), "contentSha256": draft["contentSha256"]}
    return record.call("PUT", f"{CHANGESETS}{draft['uuid']}/", body, 200)["contentSha256"]


def preview(record: Recorder, draft_uuid: str) -> str:
    return record.call("GET", f"{CHANGESETS}{draft_uuid}/preview/", None, 200)["contentSha256"]


def publish(record: Recorder, draft_uuid: str, sha256: str) -> None:
    record.call("POST", f"{CHANGESETS}{draft_uuid}/publish/", {"contentSha256": sha256}, 200)


def sequence(record: Recorder, value: dict, place_id: str) -> None:
    draft_uuid = create(record, value, place_id, f"{place_id} drafted")
    sha256 = record.call("GET", f"{CHANGESETS}{draft_uuid}/", None, 200)["contentSha256"]
    edit(record, value, place_id, {"uuid": draft_uuid, "contentSha256": sha256})
    publish(record, draft_uuid, preview(record, draft_uuid))


def scenarios(values: dict) -> dict:
    """`name: (owner, needs a prepared draft, operation, places the publication must relabel)`."""
    value = values[PLACE]

    def pipeline_draft(record, _):
        create(record, value, PLACE, "France drafted")

    def pipeline_preview(record, draft):
        record.call("GET", f"{CHANGESETS}{draft['uuid']}/preview/", None, 409, "domain_not_owned")

    def pipeline_publish(record, draft):
        body = {"contentSha256": draft["contentSha256"]}
        record.call("POST", f"{CHANGESETS}{draft['uuid']}/publish/", body, 409, "domain_not_owned")

    def grow_draft(record, _):
        create(record, value, PLACE, "France drafted")

    def grow_edit(record, draft):
        sha256 = edit(record, value, PLACE, draft)
        stale = {**change(value, PLACE, "stale"), "contentSha256": draft["contentSha256"]}
        record.call("PUT", f"{CHANGESETS}{draft['uuid']}/", stale, 409, "changeset_changed")
        assert sha256 != draft["contentSha256"]

    def grow_preview(record, draft):
        preview(record, draft["uuid"])

    def grow_publish(record, draft):
        publish(record, draft["uuid"], draft["contentSha256"])

    def grow_sequence(record, _):
        sequence(record, value, PLACE)
        with ThreadPoolExecutor(2) as pool:
            others = (OTHER_PLACE, THIRD_PLACE)
            list(pool.map(lambda place_id: sequence(record, values[place_id], place_id), others))

    def concurrent_drafts(record, _):
        with ThreadPoolExecutor(2) as pool:
            places = (PLACE, OTHER_PLACE)
            list(pool.map(lambda place_id: create(record, values[place_id], place_id, "concurrent"), places))

    def grow_two_previews(record, draft):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: preview(record, draft["uuid"]), range(2)))

    def grow_preview_with_publish(record, draft):
        other = create(record, values[OTHER_PLACE], OTHER_PLACE, "previewed")
        with ThreadPoolExecutor(2) as pool:
            running = [
                pool.submit(publish, record, draft["uuid"], draft["contentSha256"]),
                pool.submit(preview, record, other),
            ]
        for future in running:
            future.result()

    return {
        "pipeline-two-drafts": ("pipeline", False, concurrent_drafts, {}),
        "grow-two-drafts": ("grow", False, concurrent_drafts, {}),
        "grow-two-previews": ("grow", True, grow_two_previews, {}),
        "grow-preview-with-publish": ("grow", True, grow_preview_with_publish, {PLACE: "prepared"}),
        "pipeline-draft": ("pipeline", False, pipeline_draft, {}),
        "pipeline-preview": ("pipeline", True, pipeline_preview, {}),
        "pipeline-publish": ("pipeline", True, pipeline_publish, {}),
        "grow-draft": ("grow", False, grow_draft, {}),
        "grow-edit": ("grow", True, grow_edit, {}),
        "grow-preview": ("grow", True, grow_preview, {}),
        "grow-publish": ("grow", True, grow_publish, {PLACE: "prepared"}),
        "grow-sequence": (
            "grow",
            False,
            grow_sequence,
            {place_id: f"{place_id} edited" for place_id in (PLACE, OTHER_PLACE, THIRD_PLACE)},
        ),
    }


def check_persisted(stack: Stack, relabelled: dict, values: dict) -> list[str]:
    """What was published, and that the other places did not move."""
    state = stack.helper("work", "state", PLACE, OTHER_PLACE, THIRD_PLACE)
    editions = 1 + (1 if len(relabelled) == 1 else len(relabelled))
    found = []
    if state["editions"] != editions or state["edition"] != editions:
        found.append(f"expected {editions} editions, found {state['editions']}")
    for place_id, value in values.items():
        expected = {**value, "label": relabelled.get(place_id, value["label"])}
        if state["values"][place_id] != expected:
            found.append(f"{place_id} is not as expected: {state['values'][place_id]['label']!r}")
    return found


def run(args) -> list[dict]:
    args.output.mkdir(parents=True, exist_ok=True)
    args.output.chmod(0o777)
    commit = sh("git", "-C", str(ROOT), "rev-parse", "HEAD").strip()
    if sh("git", "-C", str(ROOT), "status", "--porcelain", "--", "grow", "packages", "scripts", "Dockerfile").strip():
        commit += "+local"
    image = f"refmem-api:{uuid.uuid4().hex[:8]}"
    if args.image:
        image = args.image
    else:
        sh("docker", "build", "-t", image, str(ROOT))
    try:
        with Stack(image, args.cap, args.output.resolve()) as stack:
            results = measure_all(stack, args)
    finally:
        if not args.image:
            sh("docker", "rmi", image, check=False)
    report = {"commit": commit, "cap": args.cap, "places": args.places, "measures": results["measures"]}
    report["fixture"] = results["fixture"]
    path = args.output / f"results-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(report, indent=1))
    print(f"commit {commit}, cap {args.cap}, fixture {json.dumps(results['fixture'])}")
    print(summary(results["measures"]))
    print(path)
    return results["measures"]


def measure_all(stack: Stack, args) -> dict:
    stack.tool("gtmt_api", "python3", "manage.py", "migrate", "--verbosity", "0")
    stack.helper("gtmt_api", "own", "pipeline")
    fixture = stack.helper("gtmt_api", "generate", str(args.places), "/work/places.json")
    started = time.monotonic()
    stack.tool("gtmt_api", "python3", "manage.py", "seed_region_reference", "/work/places.json")
    fixture["seed_seconds"] = round(time.monotonic() - started, 1)
    state = stack.helper("gtmt_api", "state", PLACE, OTHER_PLACE, THIRD_PLACE)
    values = state.pop("values")
    fixture |= {key: state[key] for key in ("raw_bytes", "compressed_bytes")}
    stack.clone("gtmt_api", "pipeline_seeded")
    stack.clone("gtmt_api", "grow_seeded")
    stack.helper("grow_seeded", "own", "grow")

    measures = []
    all_scenarios = scenarios(values)
    for name in args.scenarios or all_scenarios:
        owner, needs_draft, operation, relabelled = all_scenarios[name]
        for repetition in range(1, args.repeat + 1):
            stack.clone(f"{owner}_seeded", "work")
            draft = stack.helper("work", "draft", "prepared", PLACE) if needs_draft else None
            stack.start_api("work")
            measure = measured(stack, lambda record, operation=operation, draft=draft: operation(record, draft))
            found = failures(measure)
            if not found:
                found = check_persisted(stack, relabelled, values)
            measure |= {"scenario": name, "repetition": repetition, "failures": found}
            if found:
                (args.output / f"{name}-{repetition}.log").write_text(stack.logs(200))
            measures.append(measure)
            # Written as it goes: a full run is long and its completed measures stay usable.
            (args.output / "partial.json").write_text(json.dumps({"fixture": fixture, "measures": measures}, indent=1))
            peaks = f"peak {measure['sampled_max'] / MB:.0f} MB, anon {measure['sampled_anon_max'] / MB:.0f} MB"
            events = measure["events_after"]
            print(
                f"{name} #{repetition}: {peaks}, oom_kill {events.get('oom_kill')}: {'; '.join(found)[:300] or 'ok'}",
                flush=True,
            )
    return {"fixture": fixture, "measures": measures}


def summary(measures: list[dict]) -> str:
    lines = [
        "| operation | runs | startup peak | warm | peak (current) | peak (anon) | cgroup peak | seconds | verdict |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name in dict.fromkeys(measure["scenario"] for measure in measures):
        rows = [measure for measure in measures if measure["scenario"] == name]

        def top(key, rows=rows):
            return f"{max(row.get(key, 0) for row in rows) / MB:.0f} MB"

        seconds = max((request.get("seconds", 0) for row in rows for request in row["requests"]), default=0)
        failed = sum(bool(row["failures"]) for row in rows)
        lines.append(
            f"| {name} | {len(rows)} | {top('startup_peak')} | {top('baseline')} | {top('sampled_max')} "
            f"| {top('sampled_anon_max')} | {top('peak')} | {seconds:.2f} "
            f"| {f'{failed} failed' if failed else 'ok'} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--places", type=int, default=45_008)
    parser.add_argument("--cap", default="384m", help="Memory and memory-swap cap of the API container.")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--scenarios", nargs="*")
    parser.add_argument("--image", help="Measure an already built image instead of building one.")
    parser.add_argument("--output", type=Path, default=ROOT / ".agent-tmp" / "reference_memory")
    measures = run(parser.parse_args())
    raise SystemExit(1 if any(measure["failures"] for measure in measures) else 0)


if __name__ == "__main__":
    main()
