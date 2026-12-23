import os
import re
import tomllib
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

# SemVer 2.0.0 as published at semver.org, so a prerelease or build-metadata version from the build is accepted.
SEMVER = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?"
)


def resolve_app_version(base_dir: Path) -> str:
    # The image passes APP_VERSION from the build; a local run without it reports the pyproject version.
    with open(base_dir / "pyproject.toml", "rb") as pyproject:
        version = os.environ.get("APP_VERSION") or tomllib.load(pyproject)["project"]["version"]
    if SEMVER.fullmatch(version) is None:
        raise ImproperlyConfigured(f"APP_VERSION must be a SemVer version, got {version!r}")
    return version
