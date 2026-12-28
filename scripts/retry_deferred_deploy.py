#!/usr/bin/env python3
"""Re-dispatch build-and-deploy for each branch whose last deploy was deferred by the pipeline lock.

Runs from retry-deferred-deploy.yml (started by a deferred run, or by its cron), which checks out the default branch only: nothing from the branch it
re-dispatches is executed here. A deferred run leaves a `deploy-deferred-<run_attempt>` artifact (see
build-and-deploy.yml). A retry is dispatched only when the branch's last run succeeded, its head is still the commit
it deployed, and its marker is fresh and matches that run exactly. Anything else is skipped, never retried.
Stdlib only; talks to GitHub through the `gh` CLI.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

WORKFLOW = "build-and-deploy.yml"
BRANCHES = ("develop", "main")
MARKER_FILE = "deploy-deferred.json"
MARKER_MAX_AGE = timedelta(hours=24)
# The chain's window starts at its first deferral: retries do not extend it.
CHAIN_MAX_AGE = timedelta(hours=24)
# The deferred run that started the retry is still finishing when the retry reads it.
SOURCE_WAIT = 300.0
SOURCE_POLL = 5.0
MARKER_KEYS = frozenset({"branch", "sha", "run_id", "run_attempt", "deferred_since"})
SINCE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
RETRY_EVENTS = ("push", "workflow_dispatch")


class Skip(Exception):
    pass


def gh_json(*args: str, stdin: str | None = None) -> object:
    result = subprocess.run(["gh", "api", *args], input=stdin, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"gh api {' '.join(args)} failed: {result.stderr.strip()}")
    return json.loads(result.stdout) if result.stdout.strip() else None


def latest_run(repo: str, branch: str) -> dict | None:
    data = gh_json(
        f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?branch={branch}&per_page=1&exclude_pull_requests=true"
    )
    runs = data["workflow_runs"]
    return runs[0] if runs else None


def settled_run(repo: str, branch: str, source_run_id: int | None) -> dict | None:
    """The branch's last run, waited for while it is the unfinished run that started this retry."""
    deadline = time.monotonic() + SOURCE_WAIT
    run = latest_run(repo, branch)
    while run is not None and run["id"] == source_run_id and run["status"] != "completed":
        if time.monotonic() >= deadline:
            raise RuntimeError(f"source run {source_run_id} is still {run['status']}")
        time.sleep(SOURCE_POLL)
        run = latest_run(repo, branch)
    return run


def branch_head(repo: str, branch: str) -> str:
    return gh_json(f"repos/{repo}/commits/{branch}")["sha"]


def read_marker(repo: str, run: dict, attempt: int, now: datetime) -> dict:
    name = f"deploy-deferred-{attempt}"
    artifacts = [
        a
        for a in gh_json(f"repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]
        if a["name"] == name
    ]
    if len(artifacts) != 1:
        raise Skip(f"no deferred marker for attempt {attempt}")
    artifact = artifacts[0]
    if artifact["expired"]:
        raise Skip("deferred marker expired")
    created = datetime.fromisoformat(artifact["created_at"].replace("Z", "+00:00"))
    if now - created > MARKER_MAX_AGE:
        raise Skip("deferred marker is older than 24 hours")
    with tempfile.TemporaryDirectory() as directory:
        download = subprocess.run(
            ["gh", "run", "download", str(run["id"]), "--name", name, "--dir", directory],
            capture_output=True,
            text=True,
            check=False,
        )
        if download.returncode != 0:
            raise RuntimeError(f"gh run download {name} failed: {download.stderr.strip()}")
        files = sorted(p.name for p in Path(directory).iterdir())
        if files != [MARKER_FILE]:
            raise Skip(f"deferred marker holds {files}, expected [{MARKER_FILE}]")
        try:
            return json.loads((Path(directory) / MARKER_FILE).read_text())
        except json.JSONDecodeError as error:
            raise Skip(f"deferred marker is not valid JSON: {error}") from error


def decide(repo: str, branch: str, now: datetime, source_run_id: int | None = None) -> tuple[str, str]:
    """Return the commit to retry and the chain's first deferral; raise Skip with the reason otherwise."""
    run = settled_run(repo, branch, source_run_id)
    if run is None:
        raise Skip("no run")
    if run["status"] != "completed":
        raise Skip(f"last run is {run['status']}")
    if run["conclusion"] != "success":
        raise Skip(f"last run concluded {run['conclusion']}; only a successful deferral is retried")
    if run["event"] not in RETRY_EVENTS:
        raise Skip(f"last run was triggered by {run['event']}")
    head = branch_head(repo, branch)
    if run["head_sha"] != head:
        raise Skip(f"superseded: branch is at {head}, last run deployed {run['head_sha']}")

    marker = read_marker(repo, run, run["run_attempt"], now)
    if not isinstance(marker, dict) or set(marker) != MARKER_KEYS:
        raise Skip(f"marker keys do not match {sorted(MARKER_KEYS)}")
    since = marker["deferred_since"]
    if not isinstance(since, str):
        raise Skip("marker deferred_since is not a YYYY-MM-DDTHH:MM:SSZ timestamp")
    try:
        first_deferral = datetime.strptime(since, SINCE_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        raise Skip("marker deferred_since is not a YYYY-MM-DDTHH:MM:SSZ timestamp") from None
    if now - first_deferral > CHAIN_MAX_AGE:
        reason = f"deferred since {since}, over 24 hours ago: retry by hand"
        # The run that started this retry expired between its record and now: only a failed retry alerts it.
        if run["id"] == source_run_id:
            raise RuntimeError(reason)
        raise Skip(reason)
    expected = {"branch": branch, "sha": head, "run_id": run["id"], "run_attempt": run["run_attempt"]}
    if {k: v for k, v in marker.items() if k != "deferred_since"} != expected:
        raise Skip(f"marker {marker} does not match the last run {expected}")

    # Re-read the run: one that started or finished while the marker was checked is not this deferral.
    again = latest_run(repo, branch)
    if again is None or again["id"] != run["id"] or again["run_attempt"] != run["run_attempt"]:
        raise Skip("the branch's last run changed while checking")
    if again["status"] != "completed":
        raise Skip(f"last run is {again['status']}")
    return head, marker["deferred_since"]


def dispatch_retry(repo: str, branch: str, sha: str, since: str) -> None:
    body = json.dumps({"ref": branch, "inputs": {"retry_sha": sha, "deferred_since": since}})
    gh_json(f"repos/{repo}/actions/workflows/{WORKFLOW}/dispatches", "-X", "POST", "--input", "-", stdin=body)


def main() -> int:
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not repo:
        print("ERROR: GITHUB_REPOSITORY is not set.", file=sys.stderr)
        return 1
    source = os.environ.get("SOURCE_RUN_ID", "")
    if source and not source.isdecimal():
        print(f"ERROR: SOURCE_RUN_ID {source!r} is not a run id.", file=sys.stderr)
        return 1
    source_run_id = int(source) if source else None
    now = datetime.now(UTC)
    failed = False
    for branch in BRANCHES:
        try:
            sha, since = decide(repo, branch, now, source_run_id)
            dispatch_retry(repo, branch, sha, since)
            print(f"{branch}: retry of {sha} (deferred since {since}) dispatched")
        except Skip as reason:
            print(f"{branch}: skip ({reason})")
        except RuntimeError as error:
            print(f"::error::{branch}: {error}")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
