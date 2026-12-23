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
    ("pyproject", "plan", "branch", "commit", "expected"),
    [
        ("18.0.1", "19.0.0", "develop", SHA, "19.0.0-dev.g5aa05fa"),
        ("19.0.0", "19.0.0", "develop", SHA, "19.0.0+dev.g5aa05fa"),
        ("19.0.0", "19.0.0", "main", SHA, "19.0.0"),
        # All-digit sha7 with a leading zero: a bare prerelease identifier would be invalid SemVer.
        ("18.0.1", "19.0.0", "develop", "0123456789abcdef0123456789abcdef01234567", "19.0.0-dev.g0123456"),
    ],
)
def test_build_version_by_branch_and_plan(pyproject, plan, branch, commit, expected):
    assert build_version.build_version(branch, pyproject, plan, commit) == expected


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


def test_build_cli_fails_on_feature_branch(tmp_path, capsys):
    root = _release_tree(tmp_path, "19.0.0", "19.0.0", "19.0.0")

    exit_code = build_version.main(["build", "--branch", "feature/x", "--commit", SHA, "--root", str(root)])

    assert exit_code == 1
    assert "main or develop" in capsys.readouterr().err


def test_build_cli_main_needs_only_pyproject(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "grow"\nversion = "19.0.0"\n', encoding="utf-8")

    exit_code = build_version.main(["build", "--branch", "main", "--commit", SHA, "--root", str(tmp_path)])

    assert exit_code == 0
    assert capsys.readouterr().out == "19.0.0\n"


def test_build_cli_reports_missing_plan_on_develop(tmp_path, capsys):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "grow"\nversion = "19.0.0"\n', encoding="utf-8")

    exit_code = build_version.main(["build", "--branch", "develop", "--commit", SHA, "--root", str(tmp_path)])

    assert exit_code == 1
    assert "error:" in capsys.readouterr().err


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


def test_build_cli_reports_wrong_plan_shape(tmp_path, capsys):
    root = _release_tree(tmp_path, "18.0.1", 1, "19.0.0")

    exit_code = build_version.main(["build", "--branch", "develop", "--commit", SHA, "--root", str(root)])

    assert exit_code == 1
    assert "error:" in capsys.readouterr().err
