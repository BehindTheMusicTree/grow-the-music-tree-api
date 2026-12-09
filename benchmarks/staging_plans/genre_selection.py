"""Measure a genre's song selection on staging, through both selection paths.

Manual tool, never run in CI. It reads the staging database through ``vps-read.sh db-query`` (read-only role,
``statement_timeout`` 30 s), so it needs the SSH alias set up in ``~/git/infrastructure``. It prints a Markdown
table to stdout (progress goes to stderr) for a PR description or the performance plan::

    PYTHONPATH=. uv run python -m benchmarks.staging_plans.genre_selection \\
        [--nodes 21379,18938] [--paths semi,array] [--parts none,true,false] [--runs 2] [--country FR]

``semi`` is the semi-join of ``select_tracks``, ``array`` the id array of ``_select(small=True)``. Both statements
are built with the API's own code from an in-memory genre graph node, so no local database is needed.
``GROW_VPS_READ`` overrides the path of ``vps-read.sh``.
"""

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ENV = "staging"
DEFAULT_DB = "gtmt-api"
DEFAULT_NODES = (23659, 24416, 21379, 18938, 18422, 22764, 18990, 21000, 19665)
PATHS = ("semi", "array")
PARTS = ("none", "true", "false")
PART_LABELS = {"none": "all", "true": "playable", "false": "unplayable"}
# First page of the songs list: 100 rows plus one, to know whether there is a next page.
PAGE_LIMIT = 101
DEFAULT_VPS_READ = "~/git/infrastructure/scripts/vps-read.sh"
# Output and timeouts of vps-read.sh: the server cancels at 30 s, the SSH call needs time on top of it.
DEFAULT_BUDGET = 200
COMMAND_TIMEOUT_S = 180
TIMEOUT_MARKER = "canceling statement due to statement timeout"
EXECUTION_TIME = re.compile(r"^Execution Time: ([0-9.]+) ms$", re.MULTILINE)


@dataclass(frozen=True)
class Vps:
    """``vps-read.sh db-query`` against the application database of the staging VPS."""

    db: str
    budget: int

    def run(self, sql: str) -> subprocess.CompletedProcess[str]:
        command = [
            str(vps_read_path()),
            "db-query",
            "--env",
            ENV,
            "--db",
            self.db,
            "--budget",
            str(self.budget),
            "--query",
            sql,
        ]
        return subprocess.run(command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False)


def vps_read_path() -> Path:
    path = Path(os.environ.get("GROW_VPS_READ", DEFAULT_VPS_READ)).expanduser()
    if not os.access(path, os.X_OK):
        raise SystemExit(f"vps-read.sh is not executable at {path}: set GROW_VPS_READ to its path")
    return path


def setup_django() -> None:
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings")
    import django

    django.setup()


def render_sql(sql: str, params: tuple) -> str:
    """Inline Django's bound parameters: the server takes SQL text, not bind parameters."""

    def literal(value: object) -> str:
        if value is None:
            return "NULL"
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, int | float):
            return str(value)
        return "'" + str(value).replace("'", "''") + "'"

    return sql % tuple(literal(param) for param in params)


def api_path(size: int) -> str:
    """The path ``select_songs`` takes for a selection of this size."""
    setup_django()
    from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS

    return "array" if size <= SMALL_SELECTION_MAX_SONGS else "semi"


def selection_statement(node_id: int, path: str, part: str, country: str) -> str:
    """The first page of the songs of one selection path, restricted to one playable part (global nodes only)."""
    setup_django()
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode, GraphScope
    from the_music_tree_genre_kit.genre_graph.storage import select_tracks

    from grow.genre_graph.selection import _select
    from grow.model.song.Song import Song
    from grow.youtube_regions import attemptable, with_region_status

    node = GenreGraphNode(id=node_id, dataset_id="grow", is_active=True, state="global")
    songs = Song.objects.filter(user__isnull=True)
    # The default panel selection (genre_and_subgenres) of a global genre node: restricted scope, descendants included.
    scope = GraphScope.RESTRICTED
    if path == "semi":
        selected = select_tracks(songs, node=node, scope=scope, include_descendants=True)
    else:
        selected = _select(songs, node=node, scope=scope, include_descendants=True, small=True)
    # Same filter as SongFilterSet.filter_playable.
    qs = with_region_status(selected.order_by("pk"), country)
    if part != "none":
        predicate = attemptable(country)
        qs = qs.filter(predicate if part == "true" else ~predicate)
    sql, params = qs[:PAGE_LIMIT].query.sql_with_params()
    return render_sql(sql, params)


def size_statement(node_id: int) -> str:
    """The selection size the API reads for the default panel selection of this genre node."""
    setup_django()
    from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage

    from grow.genre_graph.selection import _parts_size
    from grow.model.criteria.children.genre.Genre import Genre

    sizes = (
        Genre.objects.filter(graph_node_id=node_id, user__isnull=True)
        .annotate(size=_parts_size(CriteriaCoverage.AND_DESCENDANTS, None))
        .values_list("size", flat=True)
    )
    return render_sql(*sizes.query.sql_with_params())


def node_state_statement(node_id: int) -> str:
    """The state of a genre graph node: selection_statement only models global nodes."""
    setup_django()
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode

    return render_sql(
        *GenreGraphNode.objects.filter(id=node_id).values_list("state", flat=True).query.sql_with_params()
    )


def node_state(output: subprocess.CompletedProcess[str], node_id: int) -> str:
    lines = [line.strip() for line in output.stdout.splitlines() if line.strip()]
    if output.returncode != 0 or len(lines) != 2 or lines[0] != "state":
        raise RuntimeError(f"no state for node {node_id}: {output.stdout!r} {output.stderr.strip()[-300:]}")
    return lines[1]


def explain_ms(output: subprocess.CompletedProcess[str]) -> float | None:
    """Execution time of an ``EXPLAIN (ANALYZE)`` run, or None when the server cancelled it at its timeout."""
    if output.returncode == 0:
        match = EXECUTION_TIME.search(output.stdout)
        if match is None:
            raise RuntimeError(f"no 'Execution Time' in the output (truncated by --budget?):\n{output.stdout[-500:]}")
        return float(match.group(1))
    if TIMEOUT_MARKER in output.stderr:
        return None
    raise RuntimeError(f"db-query failed (exit {output.returncode}): {output.stderr.strip()[-500:]}")


def scalar_size(output: subprocess.CompletedProcess[str], node_id: int) -> int:
    lines = [line.strip() for line in output.stdout.splitlines() if line.strip()]
    if output.returncode != 0 or len(lines) != 2 or lines[0] != "size":
        raise RuntimeError(f"no size for node {node_id}: {output.stdout!r} {output.stderr.strip()[-300:]}")
    return int(lines[1])


def _csv(options: tuple[str, ...]):
    def parse(text: str) -> tuple[str, ...]:
        values = tuple(text.split(","))
        unknown = [value for value in values if value not in options]
        if unknown:
            raise argparse.ArgumentTypeError(f"{unknown} not in {options}")
        return values

    return parse


def _node_ids(text: str) -> tuple[int, ...]:
    return tuple(int(value) for value in text.split(","))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--nodes", type=_node_ids, default=DEFAULT_NODES, help="genre graph node ids")
    parser.add_argument("--paths", type=_csv(PATHS), default=PATHS, help="semi, array, or both")
    parser.add_argument("--parts", type=_csv(PARTS), default=PARTS, help="none (all), true, false")
    parser.add_argument("--runs", type=int, default=2, help="EXPLAIN runs per cell (first run may be cold)")
    parser.add_argument("--country", default="FR", help="country of the playable part")
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="output line budget of vps-read.sh")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    return args


def _format_ms(value: float | None) -> str:
    return "timeout" if value is None else f"{value:.0f}"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    vps = Vps(db=args.db, budget=args.budget)
    run_columns = " | ".join(f"run {index}" for index in range(1, args.runs + 1))
    print(f"| node | songs | API path | path | part | {run_columns} |")
    print("| --- | ---: | --- | --- | --- | " + " | ".join("---:" for _ in range(args.runs)) + " |")
    for node_id in args.nodes:
        state = node_state(vps.run(node_state_statement(node_id)), node_id)
        if state != "global":
            raise RuntimeError(f"node {node_id} is {state!r}: this tool measures global nodes only")
        size = scalar_size(vps.run(size_statement(node_id)), node_id)
        api = api_path(size)
        for path in args.paths:
            for part in args.parts:
                print(f"measuring node {node_id} {path} {part}", file=sys.stderr)
                statement = selection_statement(node_id, path, part, args.country)
                timings = [explain_ms(vps.run(f"EXPLAIN (ANALYZE, BUFFERS) {statement}")) for _ in range(args.runs)]
                cells = " | ".join(_format_ms(timing) for timing in timings)
                print(f"| {node_id} | {size:,} | {api} | {path} | {PART_LABELS[part]} | {cells} |", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
