import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "build_version", Path(__file__).resolve().parents[2] / "scripts" / "build_version.py"
)
build_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_version)

SHA = "5aa05fa2c0ffee1234567890abcdef1234567890"


@pytest.mark.parametrize(
    ("pyproject", "plan", "branch", "expected"),
    [
        ("18.0.1", "19.0.0", "develop", "19.0.0-dev.5aa05fa"),
        ("19.0.0", "19.0.0", "develop", "19.0.0+dev.5aa05fa"),
        ("19.0.0", "19.0.0", "main", "19.0.0"),
    ],
)
def test_build_version_by_branch_and_plan(pyproject, plan, branch, expected):
    assert build_version.build_version(branch, pyproject, plan, SHA) == expected


@pytest.mark.parametrize(
    ("branch", "pyproject", "plan", "commit", "message"),
    [
        ("develop", "18.0.1", "19.0", SHA, r"X\.Y\.Z"),
        ("develop", "18.0.1", "19.0.0-rc.1", SHA, r"X\.Y\.Z"),
        ("develop", "18.0.1", "19.0.0", "not-a-sha", "hex SHA"),
        ("feature/x", "18.0.1", "19.0.0", SHA, "main or develop"),
    ],
)
def test_build_version_rejects_invalid_input(branch, pyproject, plan, commit, message):
    with pytest.raises(ValueError, match=message):
        build_version.build_version(branch, pyproject, plan, commit)


def _release_tree(root: Path, pyproject: str, plan: str, client: str) -> Path:
    (root / "packages/grow-api-client").mkdir(parents=True)
    (root / ".github").mkdir()
    (root / "pyproject.toml").write_text(f'[project]\nname = "grow"\nversion = "{pyproject}"\n', encoding="utf-8")
    (root / ".github/api-client-release-plan.json").write_text(json.dumps({"apiVersion": plan}), encoding="utf-8")
    (root / "packages/grow-api-client/package.json").write_text(json.dumps({"version": client}), encoding="utf-8")
    return root


def test_check_release_passes_when_versions_agree(tmp_path):
    root = _release_tree(tmp_path, "19.0.0", "19.0.0", "19.0.0")

    assert build_version.check_release(root) == []


def test_check_release_reports_mismatch(tmp_path):
    root = _release_tree(tmp_path, "19.0.0", "19.0.0", "18.0.1")

    mismatches = build_version.check_release(root)

    assert mismatches == [
        "pyproject.toml is 19.0.0",
        ".github/api-client-release-plan.json is 19.0.0",
        "packages/grow-api-client/package.json is 18.0.1",
    ]
