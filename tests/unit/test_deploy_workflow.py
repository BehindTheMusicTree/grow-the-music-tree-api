"""Contract of the deploy jobs in build-and-deploy.yml under the pipeline lock (scripts/deploy-migrate.py).

Reads the workflow statically and runs the bash of the gating steps, so a renamed step or an edited condition
fails here rather than on a deploy. The retry marker is checked against scripts/retry_deferred_deploy.py.
"""

import importlib.util
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/build-and-deploy.yml"
RETRY_SCRIPT = ROOT / "scripts/retry_deferred_deploy.py"

_spec = importlib.util.spec_from_file_location("retry_deferred_deploy", RETRY_SCRIPT)
retry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(retry)

SHA = "c" * 40
MIGRATION = "Drain and migrate under the pipeline lock"
PROMOTION_GATE = (
    "success() && steps.migration.outputs.deferred == 'false' && steps.head_after.outputs.current == 'true'"
)
DEFERRED = "${{ steps.migration.outputs.deferred == 'true' }}"
EXPECTED_ORDER = [
    "Check branch head",
    MIGRATION,
    "Check migration outcome",
    "Record deferred deploy",
    "Publish deferred marker",
    "Check branch head after migration",
    "Log in to GHCR for promotion",
    "Promote migrated image",
    "Trigger gtmt-api deploy",
    "Trigger worker deploy",
]


@dataclass(frozen=True)
class DeployJob:
    job_id: str
    branch: str
    environment: str
    coolify_environment: str
    tag: str
    discord_secret: str


DEPLOY_JOBS = [
    DeployJob("deploy-staging", "develop", "STAGING", "staging", "staging", "DISCORD_WEBHOOK_URL_STATUS_ALERTS"),
    DeployJob("deploy-prod", "main", "PROD", "production", "prod", "DISCORD_WEBHOOK_URL_STATUS_ALERTS_PROD"),
]


@pytest.fixture(scope="module")
def workflow() -> dict:
    # PyYAML reads the unquoted `on:` key as the boolean True.
    return yaml.safe_load(WORKFLOW.read_text())


def step(workflow: dict, job_id: str, name: str) -> dict:
    matches = [s for s in workflow["jobs"][job_id]["steps"] if s.get("name") == name]
    assert len(matches) == 1, f"{job_id}: expected one step named {name!r}, found {len(matches)}"
    return matches[0]


def bash(script: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    # Same shell flags as GitHub Actions' default `run:` on Linux runners.
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_deploy_job_targets_its_branch_and_environment(workflow, spec):
    job = workflow["jobs"][spec.job_id]
    assert job["if"] == f"github.ref == 'refs/heads/{spec.branch}'"
    assert job["environment"] == spec.environment
    assert job["needs"] == ["build"]
    assert job["timeout-minutes"] == 150


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_steps_run_in_gated_order(workflow, spec):
    names = [s.get("name") for s in workflow["jobs"][spec.job_id]["steps"]]
    assert names == EXPECTED_ORDER


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_migration_runs_under_the_lock_within_the_job_timeout(workflow, spec):
    job = workflow["jobs"][spec.job_id]
    with_ = step(workflow, spec.job_id, MIGRATION)["with"]
    assert with_["pipeline_lock"] == "true"
    assert with_["app_name"] == "gtmt-api"
    assert with_["coolify_environment"] == spec.coolify_environment
    assert with_["image"] == "${{ env.IMAGE }}@${{ needs.build.outputs.digest }}"
    assert (
        with_["command"]
        == "python3 scripts/deploy-migrate.py${{ inputs.skip_import_drain && ' --skip-import-drain' || '' }}"
    )
    assert with_["timeout_minutes"] == 115
    assert with_["timeout_minutes"] < job["timeout-minutes"]
    assert with_["discord_webhook_url"] == f"${{{{ secrets.{spec.discord_secret} }}}}"


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_migration_is_skipped_when_the_head_moved(workflow, spec):
    assert step(workflow, spec.job_id, MIGRATION)["if"] == "${{ steps.head_before.outputs.current == 'true' }}"


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_promotion_and_triggers_wait_for_a_migrated_current_head(workflow, spec):
    gate = "${{ " + PROMOTION_GATE + " }}"
    for name in (
        "Log in to GHCR for promotion",
        "Promote migrated image",
        "Trigger gtmt-api deploy",
        "Trigger worker deploy",
    ):
        assert step(workflow, spec.job_id, name)["if"] == gate, name
    assert step(workflow, spec.job_id, "Check branch head after migration")["if"] == (
        "${{ success() && steps.migration.outputs.deferred == 'false' }}"
    )


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_deferred_marker_is_published_only_for_a_deferral(workflow, spec):
    assert step(workflow, spec.job_id, "Record deferred deploy")["if"] == DEFERRED
    upload = step(workflow, spec.job_id, "Publish deferred marker")
    assert upload["if"] == DEFERRED
    assert upload["with"]["name"] == "deploy-deferred-${{ github.run_attempt }}"
    assert Path(upload["with"]["path"]).name == retry.MARKER_FILE
    assert upload["with"]["if-no-files-found"] == "error"


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_tag_is_promoted_to_the_environment_tag(workflow, spec):
    run = step(workflow, spec.job_id, "Promote migrated image")["run"]
    assert f'--tag "$IMAGE:{spec.tag}"' in run


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_triggers_deploy_the_api_before_the_worker(workflow, spec):
    api = step(workflow, spec.job_id, "Trigger gtmt-api deploy")["with"]
    worker = step(workflow, spec.job_id, "Trigger worker deploy")["with"]
    assert api["app_name"] == "gtmt-api"
    assert worker["app_name"] == "worker"
    assert api["coolify_environment"] == worker["coolify_environment"] == spec.coolify_environment


def test_retry_guard_accepts_only_the_head_without_skip(workflow):
    run = step(workflow, "build", "Check retry target")["run"]
    base = {"GITHUB_SHA": SHA, "RETRY_SHA": SHA, "SKIP_IMPORT_DRAIN": "false"}

    assert bash(run, base).returncode == 0

    stale = bash(run, {**base, "RETRY_SHA": "d" * 40})
    assert stale.returncode != 0
    assert "is not the head" in stale.stdout

    skipping = bash(run, {**base, "SKIP_IMPORT_DRAIN": "true"})
    assert skipping.returncode != 0
    assert "never repeats skip_import_drain" in skipping.stdout


@pytest.mark.parametrize(
    ("deferred", "ok"),
    [("true", True), ("false", True), ("", False), ("maybe", False)],
)
def test_migration_outcome_requires_an_explicit_deferred_flag(workflow, deferred, ok):
    run = step(workflow, "deploy-staging", "Check migration outcome")["run"]

    result = bash(run, {"DEFERRED": deferred})

    assert (result.returncode == 0) is ok
    if not ok:
        assert "::error::unexpected deferred output" in result.stdout


def test_deferred_marker_matches_what_the_retry_script_expects(workflow, tmp_path):
    run = step(workflow, "deploy-staging", "Record deferred deploy")["run"]
    runner_temp = tmp_path / "runner"
    summary = tmp_path / "summary.md"

    result = bash(
        run,
        {
            "GITHUB_REF_NAME": "develop",
            "GITHUB_SHA": SHA,
            "GITHUB_RUN_ID": "4242",
            "GITHUB_RUN_ATTEMPT": "3",
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_STEP_SUMMARY": str(summary),
        },
    )

    assert result.returncode == 0, result.stderr
    written = json.loads((runner_temp / "deploy-deferred" / retry.MARKER_FILE).read_text())
    assert written == {"branch": "develop", "sha": SHA, "run_id": 4242, "run_attempt": 3}
    assert "Deployment deferred" in summary.read_text()
