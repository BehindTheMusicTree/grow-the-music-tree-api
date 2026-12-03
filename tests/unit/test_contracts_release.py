import importlib.util
import subprocess
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "contracts_release", Path(__file__).resolve().parents[2] / "scripts" / "contracts_release.py"
)
contracts_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contracts_release)


def _git(tag_listed: bool, diff_code: int = 0):
    def git(args):
        if args[0] == "ls-remote":
            return subprocess.CompletedProcess(args, 0, "abc\trefs/tags/x\n" if tag_listed else "", "")
        if args[0] == "diff":
            return subprocess.CompletedProcess(args, diff_code, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    return git


def test_prerelease_version():
    assert contracts_release.prerelease_version("0.5.0", "7") == "0.5.0.dev7"


@pytest.mark.parametrize(("version", "run"), [("0.5.0rc1", "7"), ("0.5.0", "0"), ("0.5.0", "x"), ("0", "1")])
def test_prerelease_version_rejects(version, run):
    with pytest.raises(ValueError, match="Expected"):
        contracts_release.prerelease_version(version, run)


def test_released_and_changed_tag_absent():
    assert contracts_release.released_and_changed("0.5.0", _git(False)) is False


def test_released_and_changed_tag_present_unchanged():
    assert contracts_release.released_and_changed("0.5.0", _git(True, 0)) is False


def test_released_and_changed_tag_present_changed():
    assert contracts_release.released_and_changed("0.5.0", _git(True, 1)) is True


def test_released_and_changed_git_error():
    with pytest.raises(RuntimeError):
        contracts_release.released_and_changed("0.5.0", _git(True, 128))


def test_read_version(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "x"\nversion = "1.2.3"\n')
    assert contracts_release.read_version(pyproject) == "1.2.3"
    pyproject.write_text('[project]\nname = "x"\nversion = "1.2.3.dev1"\n')
    with pytest.raises(ValueError, match="stable"):
        contracts_release.read_version(pyproject)
