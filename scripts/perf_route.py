"""Route a PR or develop push to the full `Perf run` job or to a skip.

Reads NUL-separated changed paths on stdin (`git diff --no-renames -z --name-only`, so a rename lists both names)
and prints `mode=skip` or `mode=full`. Skip only when every path is explicitly known to have no effect on the perf
suite; anything unknown, an empty input or a mixed diff runs in full. Stdlib only: runs on the runner's system python.
Add a path here only after checking that `perf/`, `scripts/perf_ab.sh` and what they import do not read it.
"""

import json
import os
import re
import subprocess
import sys

SKIP_SUFFIXES = (".md",)
SKIP_FILES = frozenset(
    {
        "LICENSE",
        ".github/release-policy.json",
        ".github/workflows/validate.yml",
        ".github/workflows/catalogue-benchmark.yml",
        ".github/workflows/agent-drift.yml",
        ".github/workflows/org-conformance.yml",
        ".github/workflows/release-tag.yml",
        ".github/workflows/build-and-deploy.yml",
    }
)
# `benchmarks/` is imported by `export_perf_catalogue`, so only its unittest-only subtree is skippable.
SKIP_PREFIXES = (
    "docs/",
    ".agents/",
    ".claude/",
    ".github/skills/",
    "bruno/",
    ".pr-descriptions/",
    "benchmarks/catalogue/tests/",
)


def is_skippable(path: str) -> bool:
    return path in SKIP_FILES or path.endswith(SKIP_SUFFIXES) or path.startswith(SKIP_PREFIXES)


def classify(paths: list[str]) -> tuple[str, list[str]]:
    """Return ("skip" | "full", the paths that forced a full run)."""
    if not paths:
        return "full", []
    offending = [p for p in paths if not is_skippable(p)]
    return ("full" if offending else "skip"), offending


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def previous_perf_succeeded(repository: str, before: str) -> bool:
    endpoint = f"repos/{repository}/actions/workflows/perf.yml/runs"
    try:
        response = subprocess.check_output(
            ["gh", "api", f"{endpoint}?event=push&branch=develop&head_sha={before}&per_page=2"], timeout=20
        )
        data = json.loads(response)
        [run] = data["workflow_runs"]
        return (
            data["total_count"] == 1
            and run["head_sha"] == before
            and run["head_branch"] == "develop"
            and run["event"] == "push"
            and run["head_repository"]["full_name"].casefold() == repository.casefold()
            and run["status"] == "completed"
            and run["conclusion"] == "success"
        )
    except subprocess.SubprocessError, OSError, ValueError, KeyError, AttributeError, TypeError:
        return False


def workflow_mode(event: str, ref: str, sha: str, before: str, after: str, repository: str) -> str:
    push = event == "push" and ref == "refs/heads/develop"
    if not push and event != "pull_request":
        return "full"
    try:
        if push:
            if (
                not re.fullmatch(r"[0-9a-f]{40}", before)
                or after != sha
                or git("rev-parse", "HEAD").strip().decode() != sha
            ):
                return "full"
            git("merge-base", "--is-ancestor", before, after)
        changed = git("diff", "--no-renames", "-z", "--name-only", before if push else "HEAD^1", "HEAD", "--")
    except subprocess.SubprocessError, OSError:
        return "full"

    mode, _ = classify(decode_paths(changed))
    if mode == "skip" and push and not previous_perf_succeeded(repository, before):
        return "full"
    return mode


def decode_paths(changed: bytes) -> list[str]:
    return [p for p in changed.decode("utf-8", "surrogateescape").split("\0") if p]


def main() -> None:
    if sys.argv[1:] == ["--workflow"]:
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as payload:
            event = json.load(payload)
        mode = workflow_mode(
            os.environ["GITHUB_EVENT_NAME"],
            os.environ["GITHUB_REF"],
            os.environ["GITHUB_SHA"],
            event.get("before", ""),
            event.get("after", ""),
            os.environ["GITHUB_REPOSITORY"],
        )
        print(f"mode={mode}")
        return
    paths = decode_paths(sys.stdin.buffer.read())
    mode, offending = classify(paths)
    if mode == "full":
        print(f"perf_route: full run ({'; '.join(offending[:5]) or 'no changed files reported'})", file=sys.stderr)
    print(f"mode={mode}")


if __name__ == "__main__":
    main()
