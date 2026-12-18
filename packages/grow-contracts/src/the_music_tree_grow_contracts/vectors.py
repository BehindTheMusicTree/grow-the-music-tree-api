"""Versioned song-umbrella vectors shared by Grow's API tests and Gold's replay tests."""

import json
from importlib.resources import files
from typing import Any


def load_song_umbrella_vectors() -> dict[str, Any]:
    return json.loads(files(__package__).joinpath("fixtures/song_umbrella_v1.json").read_text(encoding="utf-8"))
