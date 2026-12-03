"""Version and guard for the `the-music-tree-grow-contracts` prereleases published from `develop`.

`check` fails when the package version is already released (tag `contracts-v<version>` exists) while the package
content differs from that tag: such a change must bump `project.version`, otherwise `<version>.devN` would sort
below the stable release it follows. `version <run_number>` runs `check`, then prints `<version>.dev<run_number>`.
Stdlib only: runs on the runner's system python.
"""

import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

PACKAGE_DIR = "packages/grow-contracts"
PYPROJECT = Path(PACKAGE_DIR) / "pyproject.toml"
TRACKED_PATHS = (f"{PACKAGE_DIR}/src", f"{PACKAGE_DIR}/pyproject.toml")
STABLE_VERSION = re.compile(r"\d+\.\d+\.\d+")
RUN_NUMBER = re.compile(r"[1-9]\d*")

Git = Callable[[list[str]], subprocess.CompletedProcess[str]]


def run_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=False)


def read_version(pyproject: Path) -> str:
    version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    if not STABLE_VERSION.fullmatch(version):
        raise ValueError(f"Expected a stable X.Y.Z project.version in {pyproject}, got {version!r}")
    return version


def prerelease_version(version: str, run_number: str) -> str:
    if not STABLE_VERSION.fullmatch(version):
        raise ValueError(f"Expected a stable X.Y.Z version, got {version!r}")
    if not RUN_NUMBER.fullmatch(run_number):
        raise ValueError(f"Expected a positive integer run number, got {run_number!r}")
    return f"{version}.dev{run_number}"


def released_and_changed(version: str, git: Git = run_git) -> bool:
    tag = f"contracts-v{version}"
    listing = git(["ls-remote", "--tags", "origin", f"refs/tags/{tag}"])
    if listing.returncode != 0:
        raise RuntimeError(f"git ls-remote failed: {listing.stderr.strip()}")
    if not listing.stdout.strip():
        return False
    fetched = git(["fetch", "--depth=1", "origin", "tag", tag])
    if fetched.returncode != 0:
        raise RuntimeError(f"git fetch of {tag} failed: {fetched.stderr.strip()}")
    diff = git(["diff", "--quiet", tag, "HEAD", "--", *TRACKED_PATHS])
    if diff.returncode not in (0, 1):
        raise RuntimeError(f"git diff against {tag} failed: {diff.stderr.strip()}")
    return diff.returncode == 1


def check() -> str:
    version = read_version(PYPROJECT)
    if released_and_changed(version):
        raise SystemExit(f"contracts {version} is already released; bump project.version in {PYPROJECT}")
    return version


def main(argv: list[str]) -> int:
    if argv[:1] == ["check"] and len(argv) == 1:
        check()
    elif argv[:1] == ["version"] and len(argv) == 2:
        print(prerelease_version(check(), argv[1]))
    else:
        print("usage: contracts_release.py check | version <run_number>", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
