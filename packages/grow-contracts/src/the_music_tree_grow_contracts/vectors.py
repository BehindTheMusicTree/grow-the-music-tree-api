"""Versioned vectors shared by Grow's tests and Gold's tests."""

import json
from importlib.resources import files
from typing import Any


def load_song_umbrella_vectors() -> dict[str, Any]:
    return json.loads(files(__package__).joinpath("fixtures/song_umbrella_v1.json").read_text(encoding="utf-8"))


def load_overview_path_vectors() -> dict[str, Any]:
    return json.loads(files(__package__).joinpath("fixtures/overview_path_v1.json").read_text(encoding="utf-8"))
