import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "perf_route.py"
_spec = importlib.util.spec_from_file_location("perf_route", SCRIPT)
perf_route = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(perf_route)


@pytest.mark.parametrize(
    "paths, mode",
    [
        (["README.md", "docs/performance/x.png", "CHANGELOG.md"], "skip"),
        (["CHANGELOG.md", "grow/views.py"], "full"),
        ([".github/workflows/perf.yml"], "full"),
        (["scripts/perf_route.py"], "full"),
        (["scripts/perf_ab.sh"], "full"),
        ([".github/workflows/validate.yml"], "skip"),
        (["grow/x.py", "docs/x.py"], "full"),  # rename grow/x.py -> docs/x.py lists both names
        (["docs/deleted.md"], "skip"),
        ([], "full"),
        (["Unknown.cfg"], "full"),
        ([".github/workflows/new.yml"], "full"),
        (["pyproject.toml"], "full"),
        (["uv.lock"], "full"),
        (["tests/utils/AppApiClient.py"], "full"),
        (["benchmarks/catalogue/catalogue_restore.py"], "full"),
        (["benchmarks/catalogue/tests/test_x.py"], "skip"),
    ],
)
def test_classify(paths, mode):
    assert perf_route.classify(paths)[0] == mode


def test_allowlist_entries_exist():
    for f in perf_route.SKIP_FILES:
        assert (ROOT / f).is_file(), f
    for prefix in perf_route.SKIP_PREFIXES:
        if prefix != ".pr-descriptions/":  # created on demand
            assert (ROOT / prefix).is_dir(), prefix


@pytest.mark.parametrize(
    "stdin, line", [(b"README.md\0docs/a.md\0", "mode=skip"), (b"README.md\0grow/a.py\0", "mode=full")]
)
def test_cli(stdin, line):
    out = subprocess.run([sys.executable, str(SCRIPT)], input=stdin, capture_output=True, check=True).stdout
    assert out.decode().strip() == line


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("config", "commit.gpgsign", "false")

    def commit(path=None, content=None):
        if path is not None:
            Path(path).write_text(content)
        git("add", "--all")
        git("commit", "-qm", str(path), "--allow-empty")
        return git("rev-parse", "HEAD")

    return git, commit


def test_workflow_mode_compares_the_complete_push(repository, monkeypatch):
    git, commit = repository
    before = commit("service.py", "base")
    first = commit("service.py", "runtime change")
    after = commit("README.md", "docs")
    monkeypatch.setattr(perf_route, "previous_perf_succeeded", lambda repository, sha: True)

    def mode(base, event="push", ref="refs/heads/develop", head=after, end=after):
        return perf_route.workflow_mode(event, ref, head, base, end, "owner/repo")

    assert mode(first) == "skip"
    assert mode(before) == "full"
    assert mode("0" * 40) == "full"
    assert mode("c" * 40) == "full"
    assert mode(after) == "full"
    assert mode(first, end=before) == "full"
    assert mode(first, ref="refs/heads/main") == "full"
    assert mode(first, event="workflow_dispatch") == "full"
    assert mode(before, event="pull_request") == "skip"

    git("mv", "service.py", "service.md")
    renamed = commit()
    assert mode(after, head=renamed, end=renamed) == "full"
    git("checkout", "--detach", first)
    divergent = commit("README.md", "different docs")
    assert mode(after, head=divergent, end=divergent) == "full"


@pytest.mark.parametrize(
    "status, conclusion, count, expected",
    [
        ("completed", "success", 1, "skip"),
        ("completed", "failure", 1, "full"),
        ("completed", "cancelled", 1, "full"),
        ("in_progress", None, 1, "full"),
        ("completed", "success", 2, "full"),
        ("completed", "success", 0, "full"),
    ],
)
def test_develop_skip_requires_a_unique_successful_previous_push(
    repository, monkeypatch, status, conclusion, count, expected
):
    _, commit = repository
    before = commit("README.md", "before")
    after = commit("README.md", "after")
    checkout_command = subprocess.check_output

    def check_output(args, **kwargs):
        if args[0] == "gh":
            assert f"head_sha={before}" in args[2]
            run = {
                "head_sha": before,
                "head_branch": "develop",
                "head_repository": {"full_name": "owner/repo"},
                "event": "push",
                "status": status,
                "conclusion": conclusion,
            }
            return json.dumps({"total_count": count, "workflow_runs": [run] * count}).encode()
        return checkout_command(args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", check_output)
    assert perf_route.workflow_mode("push", "refs/heads/develop", after, before, after, "owner/repo") == expected
