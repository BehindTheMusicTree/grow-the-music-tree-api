"""Contract of the deploy jobs in build-and-deploy.yml under the pipeline lock (scripts/deploy-migrate.py).

Reads the workflow statically and runs the bash of the gating steps, so a renamed step or an edited condition
fails here rather than on a deploy. The retry marker is checked against scripts/retry_deferred_deploy.py.
"""

import importlib.util
import json
import re
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/build-and-deploy.yml"
RETRY_SCRIPT = ROOT / "scripts/retry_deferred_deploy.py"
RETRY_WORKFLOW = ROOT / ".github/workflows/retry-deferred-deploy.yml"

_spec = importlib.util.spec_from_file_location("retry_deferred_deploy", RETRY_SCRIPT)
retry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(retry)

SHA = "c" * 40
MIGRATION = "Drain and migrate under the pipeline lock"
PROMOTION_GATE = "success() && steps.migration.outputs.deferred == 'false'"
DEFERRED = "${{ steps.migration.outputs.deferred == 'true' }}"
EXPECTED_ORDER = [
    "Check branch head",
    MIGRATION,
    "Check migration outcome",
    "Record deferred deploy",
    "Publish deferred marker",
    "Start the deferred retry",
    "Alert when the retry chain stops",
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
    assert job["timeout-minutes"] == 120
    assert job["permissions"]["actions"] == "write"


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_steps_run_in_gated_order(workflow, spec):
    names = [s.get("name") for s in workflow["jobs"][spec.job_id]["steps"]]
    assert names == EXPECTED_ORDER


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_migration_runs_under_the_lock_within_the_job_timeout(workflow, spec):
    job = workflow["jobs"][spec.job_id]
    migration = step(workflow, spec.job_id, MIGRATION)
    with_ = migration["with"]
    assert with_["pipeline_lock"] == "true"
    # The migration fence: the state file is mounted only with the lock, by an action release that carries it.
    assert with_["migration_state"] == "true"
    uses = migration["uses"]
    assert uses.startswith("BehindTheMusicTree/github-workflows/.github/actions/run-coolify-oneshot@v")
    assert tuple(int(part) for part in uses.rsplit("@v", 1)[1].split(".")) >= (6, 15, 0)
    assert with_["app_name"] == "gtmt-api"
    assert with_["coolify_environment"] == spec.coolify_environment
    assert with_["image"] == "${{ env.IMAGE }}@${{ needs.build.outputs.digest }}"
    assert (
        with_["command"]
        == "python3 scripts/deploy-migrate.py${{ inputs.skip_import_drain && ' --skip-import-drain' || '' }}"
    )
    assert with_["timeout_minutes"] == 110
    assert with_["timeout_minutes"] < job["timeout-minutes"]
    # The script's phase timeouts fire first, so they stop cleanly and clean up before the step is killed. The lock
    # wait is not added: it is taken off the drain.
    source = (ROOT / "scripts" / "deploy-migrate.py").read_text()
    phases = re.search(r"^PHASE_TIMEOUTS = \((\d+)\.0, (\d+)\.0\)", source, re.MULTILINE)
    lock_wait = int(re.search(r"^LOCK_WAIT = (\d+)\.0", source, re.MULTILINE).group(1))
    drain_timeout = int(re.search(r"^DRAIN_TIMEOUT = (\d+)", source, re.MULTILINE).group(1))
    assert sum(map(int, phases.groups())) / 60 < with_["timeout_minutes"] - 5
    # Even after the longest wait, imports keep at least 15 minutes to finish.
    assert drain_timeout - lock_wait >= 900
    # Each link of the retry chain lasts at least this long, which is what keeps it from spinning.
    assert lock_wait >= 1800
    assert with_["discord_webhook_url"] == f"${{{{ secrets.{spec.discord_secret} }}}}"


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_migration_is_skipped_when_the_head_moved(workflow, spec):
    assert step(workflow, spec.job_id, MIGRATION)["if"] == "${{ steps.head_before.outputs.current == 'true' }}"


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_promotion_and_triggers_follow_every_successful_migration(workflow, spec):
    gate = "${{ " + PROMOTION_GATE + " }}"
    for name in (
        "Log in to GHCR for promotion",
        "Promote migrated image",
        "Trigger gtmt-api deploy",
        "Trigger worker deploy",
    ):
        assert step(workflow, spec.job_id, name)["if"] == gate, name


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


def test_retry_guard_deploys_the_head_and_never_repeats_skip(workflow, tmp_path):
    step_def = step(workflow, "build", "Check retry target")
    assert "inputs.deferred_since != ''" in step_def["if"]
    run = step_def["run"]
    summary = tmp_path / "summary.md"
    base = {
        "GITHUB_SHA": SHA,
        "RETRY_SHA": SHA,
        "DEFERRED_SINCE": "",
        "SKIP_IMPORT_DRAIN": "false",
        "GITHUB_STEP_SUMMARY": str(summary),
    }

    assert bash(run, base).returncode == 0

    # The branch moved after the deferral: the run deploys its own head, it does not fail the chain.
    moved = bash(run, {**base, "RETRY_SHA": "d" * 40})
    assert moved.returncode == 0, moved.stdout
    assert "moved to head" in moved.stdout
    assert "moved to head" in summary.read_text()

    skipping = bash(run, {**base, "SKIP_IMPORT_DRAIN": "true"})
    assert skipping.returncode != 0
    assert "never repeats skip_import_drain" in skipping.stdout
    assert bash(run, {**base, "RETRY_SHA": "d" * 40, "SKIP_IMPORT_DRAIN": "true"}).returncode != 0


@pytest.mark.parametrize(
    ("retry_sha", "since", "message"),
    [
        ("", "2026-12-21T08:30:00Z", "deferred_since requires retry_sha"),
        (SHA, "2026-12-21 08:30", "is not YYYY-MM-DDTHH:MM:SSZ"),
        (SHA, "yesterday", "is not YYYY-MM-DDTHH:MM:SSZ"),
    ],
)
def test_retry_guard_rejects_a_malformed_deferred_since(workflow, tmp_path, retry_sha, since, message):
    run = step(workflow, "build", "Check retry target")["run"]

    result = bash(
        run,
        {
            "GITHUB_SHA": SHA,
            "RETRY_SHA": retry_sha,
            "DEFERRED_SINCE": since,
            "SKIP_IMPORT_DRAIN": "false",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        },
    )

    assert result.returncode != 0
    assert message in result.stdout


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_a_deferral_starts_the_retry_workflow_on_the_default_branch(workflow, spec):
    start_step = step(workflow, spec.job_id, "Start the deferred retry")

    assert start_step["if"] == DEFERRED
    assert start_step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert (
        'gh workflow run retry-deferred-deploy.yml --repo "$GITHUB_REPOSITORY" --ref develop '
        '-f source_run_id="$GITHUB_RUN_ID"'
    ) in start_step["run"]


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_a_deferral_that_cannot_retry_alerts(workflow, spec):
    alert = step(workflow, spec.job_id, "Alert when the retry chain stops")

    assert alert["if"] == "${{ failure() && steps.migration.outputs.deferred == 'true' }}"
    assert alert["env"]["DISCORD_WEBHOOK_URL"] == f"${{{{ secrets.{spec.discord_secret} }}}}"
    assert "curl" in alert["run"]


def test_retry_workflow_takes_the_source_run_and_alerts():
    retry_workflow = yaml.safe_load(RETRY_WORKFLOW.read_text())

    declared = retry_workflow[True]["workflow_dispatch"]["inputs"]["source_run_id"]
    assert declared["type"] == "string"
    assert declared["default"] == ""
    assert retry_workflow["concurrency"] == {
        "group": "retry-deferred-deploy",
        "cancel-in-progress": False,
        "queue": "max",
    }
    steps = retry_workflow["jobs"]["retry"]["steps"]
    retrying = next(s for s in steps if s.get("name") == "Retry deferred deploys")
    assert retrying["env"]["SOURCE_RUN_ID"] == "${{ inputs.source_run_id }}"
    alert = steps[-1]
    assert alert["if"] == "${{ failure() }}"
    assert alert["env"]["DISCORD_WEBHOOK_URL"] == "${{ secrets.DISCORD_WEBHOOK_URL_STATUS_ALERTS }}"


def test_deferred_since_is_a_declared_string_input(workflow):
    declared = workflow[True]["workflow_dispatch"]["inputs"]["deferred_since"]
    assert declared["type"] == "string"
    assert declared["default"] == ""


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


def record_env(tmp_path, deferred_since=""):
    return {
        "GITHUB_REF_NAME": "develop",
        "GITHUB_SHA": SHA,
        "GITHUB_RUN_ID": "4242",
        "GITHUB_RUN_ATTEMPT": "3",
        "DEFERRED_SINCE": deferred_since,
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_deferred_marker_matches_what_the_retry_script_expects(workflow, tmp_path, spec):
    run = step(workflow, spec.job_id, "Record deferred deploy")["run"]
    since = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    result = bash(run, record_env(tmp_path, since))

    assert result.returncode == 0, result.stderr
    written = json.loads((tmp_path / "runner" / "deploy-deferred" / retry.MARKER_FILE).read_text())
    assert written == {"branch": "develop", "sha": SHA, "run_id": 4242, "run_attempt": 3, "deferred_since": since}
    assert "Deployment deferred" in (tmp_path / "summary.md").read_text()


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
def test_first_deferral_starts_the_chain_clock_now(workflow, tmp_path, spec):
    run = step(workflow, spec.job_id, "Record deferred deploy")["run"]

    assert bash(run, record_env(tmp_path)).returncode == 0

    written = json.loads((tmp_path / "runner" / "deploy-deferred" / retry.MARKER_FILE).read_text())
    since = datetime.strptime(written["deferred_since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert abs((datetime.now(UTC) - since).total_seconds()) < 60


@pytest.mark.parametrize("spec", DEPLOY_JOBS, ids=lambda s: s.job_id)
@pytest.mark.parametrize(
    ("deferred_since", "message"),
    [
        ("2000-01-01T00:00:00Z", "over 24 hours"),
        ("2999-01-01T00:00:00Z", "in the future"),
    ],
)
def test_deferred_record_fails_the_run_without_a_marker_outside_the_window(
    workflow, tmp_path, spec, deferred_since, message
):
    run = step(workflow, spec.job_id, "Record deferred deploy")["run"]

    result = bash(run, record_env(tmp_path, deferred_since))

    assert result.returncode != 0
    assert message in result.stdout
    assert not (tmp_path / "runner" / "deploy-deferred" / retry.MARKER_FILE).exists()
    if message == "over 24 hours":
        assert "retry by hand" in (tmp_path / "summary.md").read_text()
