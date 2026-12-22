"""Fails when openapi.yaml breaks the contract of the last release without a planned major.

The baseline is the openapi.yaml of the highest `vX.Y.Z` tag. A breaking change passes only when the major of
`apiVersion` in the client release plan is above the major of that tag. An oasdiff error always fails.
"""

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from build_version import parse_core, read_plan

SPEC = "openapi.yaml"
RELEASE_TAG = re.compile(r"v(\d+\.\d+\.\d+)")
# Releases up to this one predate the committed openapi.yaml.
LAST_TAG_WITHOUT_SPEC = (18, 0, 1)
# oasdiff accepts these by default (warning or info), yet each can break a client of the last release. They are
# raised one by one: failing on every warning also fails on schema changes oasdiff cannot tell are equivalent.
CHECKS_RAISED_TO_ERROR = (
    "api-path-removed-with-deprecation",
    "api-removed-with-deprecation",
    "optional-response-header-removed",
    "request-optional-property-became-read-only",
    "request-parameter-pattern-changed",
    "request-parameter-property-removed",
    "request-parameter-property-type-changed",
    "request-parameter-removed",
    "request-parameter-removed-with-deprecation",
    "request-property-pattern-changed",
    "request-property-removed",
    "request-property-removed-with-deprecation",
    "request-required-property-became-read-only",
    "response-media-type-name-changed",
    "response-optional-property-removed",
    "response-property-pattern-changed",
    "response-required-property-removed-with-deprecation",
    "webhook-removed-with-deprecation",
)
# Additions to a response, which oasdiff reports as errors: the published client accepts them, as its response schemas
# drop unknown fields and accept any string where the contract lists string values.
CHECKS_LOWERED_TO_WARNING = (
    "response-optional-property-added",
    "response-property-enum-value-added",
    "response-required-property-added",
)
OASDIFF_BREAKING_EXIT = 1


def git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def last_release(root: Path) -> tuple[str, tuple[int, int, int]]:
    releases = [
        (parse_core(match[1], "release tag"), tag)
        for tag in git(root, "tag", "--list", "v*").splitlines()
        if (match := RELEASE_TAG.fullmatch(tag))
    ]
    if not releases:
        raise ValueError("no vX.Y.Z release tag found: the checkout must fetch tags")
    version, tag = max(releases)
    return tag, version


def find_breaking_changes(base: str, revision: Path, oasdiff: str) -> str | None:
    """The oasdiff report when `revision` breaks `base`, None when it does not."""
    with tempfile.TemporaryDirectory() as directory:
        base_path = Path(directory) / "base.yaml"
        base_path.write_text(base, encoding="utf-8")
        levels = Path(directory) / "severity-levels.txt"
        overrides = dict.fromkeys(CHECKS_RAISED_TO_ERROR, "err")
        overrides |= dict.fromkeys(CHECKS_LOWERED_TO_WARNING, "warn")
        levels.write_text("".join(f"{check} {level}\n" for check, level in overrides.items()), encoding="utf-8")
        command = [oasdiff, "breaking", str(base_path), str(revision)]
        command += ["--fail-on", "ERR", "--severity-levels", str(levels)]
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode == 0:
        return None
    if result.returncode == OASDIFF_BREAKING_EXIT:
        return result.stdout
    raise ValueError(f"oasdiff failed with exit code {result.returncode}: {result.stderr.strip()}")


def check(root: Path, oasdiff: str) -> int:
    tag, released = last_release(root)
    if not git(root, "ls-tree", "--name-only", tag, "--", SPEC).strip():
        if released > LAST_TAG_WITHOUT_SPEC:
            raise ValueError(f"{tag} has no {SPEC}")
        print(f"notice: no baseline, {tag} predates {SPEC}: compatibility is not checked")
        return 0
    report = find_breaking_changes(git(root, "show", f"{tag}:{SPEC}"), root / SPEC, oasdiff)
    if report is None:
        print(f"{SPEC} is compatible with {tag}")
        return 0
    print(report)
    planned = read_plan(root)
    if parse_core(planned, "plan apiVersion")[0] > released[0]:
        print(f"breaking changes since {tag} are covered by the planned major release {planned}")
        return 0
    print(
        f"error: breaking changes since {tag}, but the planned release {planned} is not a new major. "
        'Keep the contract compatible or follow "Breaking API changes" in CONTRIBUTING.md.',
        file=sys.stderr,
    )
    return 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--oasdiff", default="oasdiff")
    args = parser.parse_args(argv)
    try:
        return check(args.root, args.oasdiff)
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
