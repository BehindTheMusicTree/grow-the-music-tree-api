"""Version reported by /health/ for a build, and the release-version gate for PRs to main.

`build` prints the version baked into the image: `main` ships the pyproject version; `develop`
ships the planned version as a SemVer prerelease when the plan is ahead of pyproject, otherwise
pyproject with commit build metadata. `check` fails unless pyproject, the client release plan and
the client package agree.
"""

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

SEMVER_CORE = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
SHA_PATTERN = re.compile(r"[0-9a-f]{7,40}")


def parse_core(version: str, label: str) -> tuple[int, int, int]:
    match = SEMVER_CORE.fullmatch(version)
    if match is None:
        raise ValueError(f"{label} must be X.Y.Z, got {version!r}")
    return int(match[1]), int(match[2]), int(match[3])


def build_version(branch: str, pyproject: str, plan: str | None, commit: str) -> str:
    current = parse_core(pyproject, "pyproject version")
    if branch == "main":
        return pyproject
    if branch != "develop":
        raise ValueError(f"branch must be main or develop, got {branch!r}")
    if plan is None:
        raise ValueError("develop builds need the plan apiVersion")
    planned = parse_core(plan, "plan apiVersion")
    if SHA_PATTERN.fullmatch(commit) is None:
        raise ValueError(f"commit must be a hex SHA, got {commit!r}")
    # The g prefix keeps an all-digit sha7 from becoming a SemVer identifier with a leading zero, which is invalid.
    sha7 = f"g{commit[:7]}"
    if planned > current:
        return f"{plan}-dev.{sha7}"
    return f"{pyproject}+dev.{sha7}"


def read_pyproject(root: Path) -> str:
    return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def read_plan(root: Path) -> str:
    return json.loads((root / ".github/api-client-release-plan.json").read_text(encoding="utf-8"))["apiVersion"]


def read_client(root: Path) -> str:
    return json.loads((root / "packages/grow-api-client/package.json").read_text(encoding="utf-8"))["version"]


def read_versions(root: Path) -> dict[str, str]:
    return {
        "pyproject.toml": read_pyproject(root),
        ".github/api-client-release-plan.json": read_plan(root),
        "packages/grow-api-client/package.json": read_client(root),
    }


def check_release(root: Path) -> list[str]:
    versions = read_versions(root)
    for name, value in versions.items():
        parse_core(value, name)
    if len(set(versions.values())) == 1:
        return []
    return [f"{name} is {value}" for name, value in versions.items()]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build")
    build.add_argument("--branch", required=True)
    build.add_argument("--commit", required=True)
    build.add_argument("--root", type=Path, default=Path())

    check = commands.add_parser("check")
    check.add_argument("--root", type=Path, default=Path())

    args = parser.parse_args(argv)
    if args.command == "build":
        # Only develop reads the plan: a main build must not depend on a file it does not use.
        try:
            pyproject = read_pyproject(args.root)
            plan = read_plan(args.root) if args.branch == "develop" else None
            print(build_version(args.branch, pyproject, plan, args.commit))
        except (OSError, KeyError, TypeError, ValueError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        return 0

    try:
        mismatches = check_release(args.root)
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if mismatches:
        print("release versions disagree: " + "; ".join(mismatches), file=sys.stderr)
        return 1
    print("release versions agree")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
