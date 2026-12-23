"""Tests for scripts/retry_deferred_deploy.py, run against a fake `gh` CLI on PATH."""

import importlib.util
import json
import os
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "retry_deferred_deploy.py"
_spec = importlib.util.spec_from_file_location("retry_deferred_deploy", SCRIPT)
retry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(retry)

REPO = "BehindTheMusicTree/grow-the-music-tree-api"
HEAD = "a" * 40
OTHER_SHA = "b" * 40
RUN_ID = 1001
WORKFLOW_PATH = f"repos/{REPO}/actions/workflows/build-and-deploy.yml"

# Fake `gh`: answers "METHOD path" keys from responses.json, logs every call, and serves
# `run download` from downloads/<run_id>-<name>/. A {"seq": [...]} entry changes between reads.
FAKE_GH_BODY = """
import json, os, shutil, sys
from pathlib import Path

state = Path(os.environ["FAKE_GH_STATE"])
args = sys.argv[1:]


def log(entry):
    with (state / "calls.jsonl").open("a") as handle:
        handle.write(json.dumps(entry) + "\\n")


if args[:2] == ["run", "download"]:
    run_id = args[2]
    name = args[args.index("--name") + 1]
    target = args[args.index("--dir") + 1]
    log({"call": "run download", "run": run_id, "name": name})
    source = state / "downloads" / f"{run_id}-{name}"
    if not source.is_dir():
        print(f"no artifact named {name}", file=sys.stderr)
        sys.exit(1)
    shutil.copytree(source, target, dirs_exist_ok=True)
    sys.exit(0)

if args[0] != "api":
    print(f"unexpected gh call: {args}", file=sys.stderr)
    sys.exit(2)

path = args[1]
method = args[args.index("-X") + 1] if "-X" in args else "GET"
body = sys.stdin.read() if "--input" in args else None
key = f"{method} {path}"
log({"call": key, "body": body})
responses = json.loads((state / "responses.json").read_text())
if key not in responses:
    print(f"unexpected gh api call: {key}", file=sys.stderr)
    sys.exit(2)
entry = responses[key]
if isinstance(entry, dict) and "seq" in entry:
    counter_file = state / "counters.json"
    counters = json.loads(counter_file.read_text()) if counter_file.exists() else {}
    index = counters.get(key, 0)
    counters[key] = index + 1
    counter_file.write_text(json.dumps(counters))
    entry = entry["seq"][min(index, len(entry["seq"]) - 1)]
if isinstance(entry, dict) and "__error__" in entry:
    print(entry["__error__"], file=sys.stderr)
    sys.exit(1)
if entry is not None:
    print(json.dumps(entry))
"""


class FakeGh:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = tmp_path / "gh-state"
        (self.state / "downloads").mkdir(parents=True)
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(f"#!{sys.executable}\n{FAKE_GH_BODY}")
        gh.chmod(0o755)
        (self.state / "responses.json").write_text("{}")
        self.set(f"POST {WORKFLOW_PATH}/dispatches", None)  # 204 No Content
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("FAKE_GH_STATE", str(self.state))
        monkeypatch.setenv("GITHUB_REPOSITORY", REPO)

    def set(self, key: str, value: object) -> None:
        responses = json.loads((self.state / "responses.json").read_text())
        responses[key] = value
        (self.state / "responses.json").write_text(json.dumps(responses))

    def branch(self, branch: str, run: dict | None, *, head: str = HEAD, artifacts: list | None = None) -> None:
        self.set(
            f"GET {WORKFLOW_PATH}/runs?branch={branch}&per_page=1&exclude_pull_requests=true",
            {"workflow_runs": [] if run is None else [run]},
        )
        self.set(f"GET repos/{REPO}/commits/{branch}", {"sha": head})
        if run is not None:
            self.set(
                f"GET repos/{REPO}/actions/runs/{run['id']}/artifacts?per_page=100",
                {"artifacts": artifacts or []},
            )

    def marker(self, content: str | None, *, run_id: int = RUN_ID, attempt: int = 1) -> None:
        if content is None:
            return
        source = self.state / "downloads" / f"{run_id}-deploy-deferred-{attempt}"
        source.mkdir(parents=True, exist_ok=True)
        (source / retry.MARKER_FILE).write_text(content)

    def posts(self) -> list[dict]:
        calls_file = self.state / "calls.jsonl"
        if not calls_file.exists():
            return []
        calls = [json.loads(line) for line in calls_file.read_text().splitlines()]
        return [c for c in calls if c.get("call", "").startswith("POST ")]


def run(**overrides: object) -> dict:
    return {
        "id": RUN_ID,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "event": "push",
        "head_sha": HEAD,
    } | overrides


def artifact(*, attempt: int = 1, age: timedelta = timedelta(hours=1), expired: bool = False) -> dict:
    created = (datetime.now(UTC) - age).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"name": f"deploy-deferred-{attempt}", "created_at": created, "expired": expired}


# Recent relative to the run: the script skips a chain older than 24 hours, so a fixed date would expire.
SINCE = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def marker(*, branch: str = "develop", sha: str = HEAD, run_id: int = RUN_ID, attempt: int = 1, since=SINCE) -> str:
    return json.dumps({"branch": branch, "sha": sha, "run_id": run_id, "run_attempt": attempt, "deferred_since": since})


def deferred(gh: FakeGh, branch: str = "develop", **overrides: object) -> None:
    """A successful deferred run on `branch` with a fresh, exact marker."""
    gh.branch(branch, run(**overrides), artifacts=[artifact()])
    gh.marker(marker(branch=branch))


def no_run_on_main(gh: FakeGh) -> None:
    gh.branch("main", None)


def test_dispatches_exact_retry_for_develop_and_skips_main_without_marker(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    deferred(gh, "develop")
    gh.branch("main", run(id=2002, event="push"), artifacts=[])

    assert retry.main() == 0

    assert gh.posts() == [
        {
            "call": f"POST {WORKFLOW_PATH}/dispatches",
            "body": json.dumps({"ref": "develop", "inputs": {"retry_sha": HEAD, "deferred_since": SINCE}}),
        }
    ]
    out = capsys.readouterr().out
    assert f"develop: retry of {HEAD} (deferred since {SINCE}) dispatched" in out
    assert "main: skip (no deferred marker for attempt 1)" in out


def test_skips_when_branch_moved_since_the_deployed_run(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), head=OTHER_SHA, artifacts=[artifact()])
    gh.marker(marker())
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "superseded" in capsys.readouterr().out


def test_skips_marker_of_an_earlier_attempt(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(run_attempt=2), artifacts=[artifact(attempt=1)])
    gh.marker(marker(attempt=1), attempt=1)
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "no deferred marker for attempt 2" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [
        ("in_progress", None, "last run is in_progress"),
        ("completed", "failure", "last run concluded failure"),
        ("completed", "cancelled", "last run concluded cancelled"),
    ],
)
def test_skips_run_that_is_not_a_successful_completed_deferral(
    tmp_path, monkeypatch, capsys, status, conclusion, expected
):
    gh = FakeGh(tmp_path, monkeypatch)
    deferred(gh, "develop", status=status, conclusion=conclusion)
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert expected in capsys.readouterr().out


def test_skips_success_without_marker(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[])
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "no deferred marker for attempt 1" in capsys.readouterr().out


def test_skips_expired_marker(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact(expired=True)])
    gh.marker(marker())
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "deferred marker expired" in capsys.readouterr().out


def test_skips_marker_older_than_24_hours(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact(age=timedelta(hours=25))])
    gh.marker(marker())
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "older than 24 hours" in capsys.readouterr().out


def test_skips_chain_whose_first_deferral_is_over_24_hours_old_even_with_a_fresh_marker(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact()])
    gh.marker(marker(since="2000-01-01T00:00:00Z"))
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "over 24 hours" in capsys.readouterr().out


def test_skips_marker_for_another_sha(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact()])
    gh.marker(marker(sha=OTHER_SHA))
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "does not match the last run" in capsys.readouterr().out


def test_skips_marker_that_is_not_json(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact()])
    gh.marker("{not json")
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "not valid JSON" in capsys.readouterr().out


@pytest.mark.parametrize("event", ["schedule", "pull_request"])
def test_skips_run_not_triggered_by_push_or_dispatch(tmp_path, monkeypatch, capsys, event):
    gh = FakeGh(tmp_path, monkeypatch)
    deferred(gh, "develop", event=event)
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert f"triggered by {event}" in capsys.readouterr().out


def test_skips_when_last_run_changes_while_checking(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.set(
        f"GET {WORKFLOW_PATH}/runs?branch=develop&per_page=1&exclude_pull_requests=true",
        {
            "seq": [
                {"workflow_runs": [run()]},
                {"workflow_runs": [run(id=RUN_ID + 1, status="in_progress", conclusion=None)]},
            ]
        },
    )
    gh.set(f"GET repos/{REPO}/commits/develop", {"sha": HEAD})
    gh.set(
        f"GET repos/{REPO}/actions/runs/{RUN_ID}/artifacts?per_page=100",
        {"artifacts": [artifact()]},
    )
    gh.marker(marker())
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "last run changed while checking" in capsys.readouterr().out


def test_gh_error_on_develop_does_not_stop_main_and_fails_the_job(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.set(
        f"GET {WORKFLOW_PATH}/runs?branch=develop&per_page=1&exclude_pull_requests=true",
        {"__error__": "HTTP 503: service unavailable"},
    )
    deferred(gh, "main")

    assert retry.main() == 1

    assert gh.posts() == [
        {
            "call": f"POST {WORKFLOW_PATH}/dispatches",
            "body": json.dumps({"ref": "main", "inputs": {"retry_sha": HEAD, "deferred_since": SINCE}}),
        }
    ]
    out = capsys.readouterr().out
    assert "::error::develop:" in out
    assert "main: retry of" in out


RUNS_PATH = f"GET {WORKFLOW_PATH}/runs?branch=develop&per_page=1&exclude_pull_requests=true"


def source_run(monkeypatch, gh: FakeGh, *states: dict, source_run_id: str = str(RUN_ID)) -> None:
    """A deferred develop run whose list entry goes through `states`, the run having dispatched this retry."""
    deferred(gh, "develop")
    gh.set(RUNS_PATH, {"seq": [{"workflow_runs": [state]} for state in states]})
    no_run_on_main(gh)
    monkeypatch.setenv("SOURCE_RUN_ID", source_run_id)
    monkeypatch.setattr(retry, "SOURCE_POLL", 0.01)


RUNNING = {"status": "in_progress", "conclusion": None}


def test_waits_for_the_run_that_dispatched_the_retry(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    source_run(monkeypatch, gh, run(**RUNNING), run(**RUNNING), run())

    assert retry.main() == 0

    assert gh.posts() == [
        {
            "call": f"POST {WORKFLOW_PATH}/dispatches",
            "body": json.dumps({"ref": "develop", "inputs": {"retry_sha": HEAD, "deferred_since": SINCE}}),
        }
    ]


def test_fails_when_the_source_run_never_completes(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    source_run(monkeypatch, gh, run(**RUNNING))
    monkeypatch.setattr(retry, "SOURCE_WAIT", 0.05)

    assert retry.main() == 1

    assert gh.posts() == []
    assert f"::error::develop: source run {RUN_ID} is still in_progress" in capsys.readouterr().out


def test_does_not_wait_for_another_run(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    source_run(monkeypatch, gh, run(**RUNNING), source_run_id=str(RUN_ID + 1))

    assert retry.main() == 0

    assert gh.posts() == []
    assert "develop: skip (last run is in_progress)" in capsys.readouterr().out


def test_fails_when_the_source_run_chain_expired_before_the_retry(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    source_run(monkeypatch, gh, run())
    gh.marker(marker(since="2000-01-01T00:00:00Z"))

    assert retry.main() == 1

    assert gh.posts() == []
    assert "::error::develop: deferred since 2000-01-01T00:00:00Z, over 24 hours ago" in capsys.readouterr().out


def test_fails_fast_on_a_non_numeric_source_run_id(tmp_path, monkeypatch, capsys):
    FakeGh(tmp_path, monkeypatch)
    monkeypatch.setenv("SOURCE_RUN_ID", "abc")

    assert retry.main() == 1

    assert "SOURCE_RUN_ID 'abc' is not a run id" in capsys.readouterr().err


def test_fails_fast_without_github_repository(tmp_path, monkeypatch, capsys):
    FakeGh(tmp_path, monkeypatch)
    monkeypatch.delenv("GITHUB_REPOSITORY")

    assert retry.main() == 1

    assert "GITHUB_REPOSITORY is not set" in capsys.readouterr().err


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"branch": "develop", "sha": HEAD, "run_id": RUN_ID, "run_attempt": 1}),
        marker(since="yesterday"),
        marker(since=None),
        marker(since="2026-12-21 08:00"),
    ],
    ids=["missing-deferred_since", "not-a-timestamp", "null", "wrong-format"],
)
def test_skips_marker_without_a_valid_deferred_since(tmp_path, monkeypatch, capsys, content):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact()])
    gh.marker(content)
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
    assert "develop: skip (marker" in capsys.readouterr().out


def test_skips_marker_with_an_unexpected_extra_key(tmp_path, monkeypatch, capsys):
    gh = FakeGh(tmp_path, monkeypatch)
    gh.branch("develop", run(), artifacts=[artifact()])
    gh.marker(
        json.dumps(
            {"branch": "develop", "sha": HEAD, "run_id": RUN_ID, "run_attempt": 1, "deferred_since": SINCE, "extra": 1}
        )
    )
    no_run_on_main(gh)

    assert retry.main() == 0

    assert gh.posts() == []
