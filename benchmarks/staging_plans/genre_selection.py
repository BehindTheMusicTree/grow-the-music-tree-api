"""Measure a genre's song selection on staging, through each selection path.

Manual tool: CI runs its unit tests, never a measurement. It reads the staging database through ``vps-read.sh db-query`` (read-only role,
``statement_timeout`` 30 s), so it needs the SSH alias set up in ``~/git/infrastructure``. It prints a Markdown
table to stdout (progress goes to stderr) for a PR description or the performance plan::

    PYTHONPATH=. uv run python -m benchmarks.staging_plans.genre_selection \\
        [--nodes 21379,18938] [--paths semi,array] [--parts none,true,false] [--runs 2] [--country FR]

``--route list`` (default) measures the first page of ``/library/songs/``: ``semi`` is the semi-join of
``select_tracks``, ``array`` the id array of ``_select(small=True)``; global genre nodes only.

``--route selection`` measures ``/library/songs/selection/`` with the ``extended`` scope, on any node::

    PYTHONPATH=. uv run python -m benchmarks.staging_plans.genre_selection --route selection \
        --nodes 21354,19665 [--paths semi,array,probe,genre] [--anchors none,<uuid>] \
        [--statements page,predecessors,count] [--parts none,true] [--country ""]

``playable`` pages the playable songs looked up on their genre column (``select_songs`` with few playable songs, playable
page only), ``probe`` looks up each song's node in pk order (``_probe``), ``genre`` matches the songs' genre column (playable
counts, #956; it needs no page), ``attribution`` counts the attributions matched on their node (all songs, #993; it
needs no page either), an anchor is a ``from`` song, ``predecessors`` counts the rows before it and ``successors`` those
from it on (playable ones, or all of them on ``attribution``), and ``--country ""`` is an unknown country. Selection
timings are PostgreSQL execution times
with JIT disabled, as in the API. A page measures the primary query, not the anchor lookup or serializer prefetches.

``--route ordered`` measures a page ordered by title or album year, read from ``grow_song_order``: the reader's own
statements and the hydration of the page's songs (its album join, not the separate prefetches), for the first page and
the one after its 100th song::

    PYTHONPATH=. uv run python -m benchmarks.staging_plans.genre_selection --route ordered \
        --nodes 21354 [--orderings title,-title,albumYear,-albumYear] [--parts none,true] [--country FR]

Statements are built with the API's own code from an in-memory genre graph node, so no local database is needed.
``GROW_VPS_READ`` overrides the path of ``vps-read.sh``.
"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from uuid import UUID

ENV = "staging"
DEFAULT_DB = "gtmt-api"
DEFAULT_NODES = (23659, 24416, 21379, 18938, 18422, 22764, 18990, 21000, 19665)
ROUTES = ("list", "selection", "ordered")
ORDERINGS = ("title", "-title", "albumYear", "-albumYear")
PATHS = ("semi", "array")
SELECTION_PATHS = (*PATHS, "playable", "probe", "genre", "attribution")
STATEMENTS = ("page", "predecessors", "successors", "count")
RANGE_LOOKUPS = {"predecessors": "lt", "successors": "gte"}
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


def _selection_songs(node_id: int, path: str, country: str | None):
    """The ``extended`` selection of one ``/selection/`` path, before any part, anchor or order."""
    setup_django()
    from django.contrib.postgres.expressions import ArraySubquery
    from django.db.models import F
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode, GraphScope

    from grow.genre_graph.selection import _InIdArray, _membership_genres, _probe, _selection_track_ids
    from grow.model.song.Song import Song
    from grow.youtube_regions import attemptable, with_region_status

    node = GenreGraphNode(id=node_id, dataset_id="grow", is_active=True)
    parts = ((GraphScope.EXTENDED, True),)
    songs = Song.objects.all()
    if path in ("genre", "playable"):
        matched = songs.filter(_InIdArray(F("membership_genre_id"), ArraySubquery(_membership_genres(node, parts))))
        if path == "genre":
            return matched
        ids = with_region_status(matched, country).filter(attemptable(country)).order_by().values("pk")
        return songs.filter(_InIdArray(F("pk"), ArraySubquery(ids)))
    if path == "probe":
        return _probe(songs, node, parts)
    track_ids = _selection_track_ids(node, parts)
    if path == "array":
        return songs.filter(_InIdArray(F("pk"), ArraySubquery(track_ids)))
    return songs.filter(pk__in=track_ids)


def _attribution_statement(node_id: int, statement: str, anchor: UUID | None) -> str:
    """A count of the ``extended`` selection's attributions, matched as ``selected_genre_attributions`` does."""
    setup_django()
    from django.contrib.postgres.expressions import ArraySubquery
    from django.db.models import F
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphAttribution, GenreGraphNode, GraphScope

    from grow.genre_graph.selection import _InIdArray, _selected_nodes

    node = GenreGraphNode(id=node_id, dataset_id="grow", is_active=True)
    nodes = _selected_nodes(node, ((GraphScope.EXTENDED, True),))
    qs = GenreGraphAttribution.objects.filter(_InIdArray(F("node_id"), ArraySubquery(nodes)), dataset_id="grow")
    if anchor is not None:
        qs = qs.filter(**{f"track_id__{RANGE_LOOKUPS.get(statement, 'gte')}": anchor})
    sql = render_sql(*qs.order_by().values("track_id").query.sql_with_params())
    return f"SELECT count(*) FROM ({sql}) AS counted"


def route_statement(node_id: int, path: str, statement: str, anchor: UUID | None, part: str, country: str) -> str:
    """One statement of a ``/selection/`` read: a page, the rows before or from ``anchor``, or a live count."""
    if path == "attribution":
        return _attribution_statement(node_id, statement, anchor)
    setup_django()
    from django.db.models import F

    from grow.serializer.schema.genre_selection import SelectionSongSerializer
    from grow.view.pagination.keyset import SORT_KEY, seek
    from grow.youtube_regions import attemptable, with_region_status

    viewer = country or None
    qs = _selection_songs(node_id, path, viewer)
    if part != "none":
        predicate = attemptable(viewer)
        qs = with_region_status(qs, viewer).filter(predicate if part == "true" else ~predicate)
    if statement in RANGE_LOOKUPS:
        qs = qs.filter(**{f"pk__{RANGE_LOOKUPS[statement]}": anchor}).order_by().values("pk")
    else:
        if anchor is not None:
            qs = seek(qs.annotate(**{SORT_KEY: F("pk")}), None, anchor, descending=False, inclusive=True, keyed=False)
        if statement == "page":
            qs = SelectionSongSerializer.setup_queryset(qs.order_by("pk"))[:PAGE_LIMIT]
        else:
            qs = qs.order_by().values("pk")
    sql = render_sql(*qs.query.sql_with_params())
    return sql if statement == "page" else f"SELECT count(*) FROM ({sql}) AS counted"


def attribution_size_statement(node_id: int) -> str:
    """The songs of the ``extended`` selection, sized as ``_fits_id_array`` does: on its attributions, stopping past the
    threshold, since a full count of the largest scopes hits the statement timeout."""
    setup_django()
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode, GraphScope

    from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS, _selection_track_ids

    node = GenreGraphNode(id=node_id, dataset_id="grow", is_active=True)
    track_ids = _selection_track_ids(node, ((GraphScope.EXTENDED, True),))[: SMALL_SELECTION_MAX_SONGS + 1]
    sql = render_sql(*track_ids.query.sql_with_params())
    return f"SELECT count(*) AS size FROM ({sql}) AS selected"


def playable_size_statement(node_id: int) -> str:
    """The playable songs of the ``extended`` selection, read from the projection as ``_playable_count`` does."""
    setup_django()
    from django.db.models import Sum
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode, GraphScope

    from grow.genre_graph.selection import _selected_nodes
    from grow.genre_selection_counts.models import GenreSelectionCount

    node = GenreGraphNode(id=node_id, dataset_id="grow", is_active=True)
    nodes = _selected_nodes(node, ((GraphScope.EXTENDED, True),))
    counts = GenreSelectionCount.objects.filter(node_id__in=nodes).values("node_id", "unknown_playable")
    sql = render_sql(*counts.query.sql_with_params())
    return f"SELECT coalesce(sum(unknown_playable), 0) AS size FROM ({sql}) AS counted"


def size_label(size: int) -> str:
    """A bounded size past the threshold only says that it is over."""
    setup_django()
    from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS

    return f">{SMALL_SELECTION_MAX_SONGS:,}" if size > SMALL_SELECTION_MAX_SONGS else f"{size:,}"


def route_api_path(
    size: int, statement: str, part: str, anchor: UUID | None = None, playable: int | None = None
) -> str:
    """The path ``/selection/`` takes in pk order. Totals do not depend on the size: the projection without an anchor,
    index counts from one (playable songs on the genre column, all songs on the attributions, unplayable ones on
    both)."""
    if statement == "count" and anchor is None:
        return "projection"
    if statement != "page":
        return {"true": "genre", "none": "attribution", "false": "attribution-genre"}[part]
    if part == "true" and playable is not None:
        from grow.genre_graph.selection import SPARSE_PLAYABLE_MAX_SONGS

        if playable <= SPARSE_PLAYABLE_MAX_SONGS:
            return "playable"
    path = api_path(size)
    return "probe" if path == "semi" else path


def size_statement(node_id: int) -> str:
    """The selection size the API reads for the default panel selection of this genre node."""
    setup_django()
    from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage

    from grow.genre_graph.selection import _parts_size
    from grow.model.criteria.children.genre.Genre import Genre

    sizes = (
        Genre.objects.filter(graph_node_id=node_id)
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


def ordered_api_path(size: int, part: str, playable: int | None) -> str:
    """Whether ``/selection/`` walks the sort-key index (once ready) for an ordered page, or keeps its queryset."""
    setup_django()
    from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS, SPARSE_PLAYABLE_ORDERED_MAX_SONGS

    sparse = part == "true" and playable is not None and playable <= SPARSE_PLAYABLE_ORDERED_MAX_SONGS
    return "queryset" if size <= SMALL_SELECTION_MAX_SONGS or sparse else "walk"


def ordered_reads(node_id: int, ordering: str, part: str, after: tuple[object, UUID] | None, country: str) -> list[str]:
    """The reader's statements for one page of the ``extended`` selection, after the row ``after`` (key, song id).

    Each is limited to a whole page: a later one only runs while the page is short, and then asks for fewer rows.
    """
    setup_django()
    from the_music_tree_genre_kit.genre_graph.models import GenreGraphNode, GraphScope

    from grow.genre_graph.selection import _probe
    from grow.song_order import page as song_order_page
    from grow.view.pagination.song_cursor import SongCursor

    node = GenreGraphNode(id=node_id, dataset_id="grow", is_active=True)
    reads = song_order_page.reads(
        partial(_probe, node=node, parts=((GraphScope.EXTENDED, True),)),
        ordering,
        None if after is None else SongCursor(ordering, *after),
        inclusive=False,
        playable=None if part == "none" else part == "true",
        country=country or None,
    )
    return [render_sql(*read(PAGE_LIMIT).query.sql_with_params()) for read in reads]


def rows_statement(sql: str) -> str:
    """A read's rows as one JSON value each, so that the output's CSV keeps a title apart from its song id."""
    return f"SELECT json_build_array(song_id, sort_key) FROM ({sql}) AS page(song_id, sort_key)"


def json_rows(output: subprocess.CompletedProcess[str]) -> list[tuple[UUID, object]]:
    lines = output.stdout.splitlines()
    if output.returncode != 0 or not lines or lines[0] not in ("json_build_array", "(no rows)"):
        raise RuntimeError(f"no page rows: {output.stdout[-300:]!r} {output.stderr.strip()[-300:]}")
    rows = [json.loads(value) for (value,) in csv.reader(lines[1:])]
    return [(UUID(song_id), key) for song_id, key in rows]


def hydration_statement(song_ids: list[UUID]) -> str:
    setup_django()
    from grow.model.song.Song import Song
    from grow.serializer.schema.genre_selection import SelectionSongSerializer

    songs = SelectionSongSerializer.setup_queryset(Song.objects.filter(pk__in=song_ids))
    return render_sql(*songs.query.sql_with_params())


def measure_ordered(args: argparse.Namespace, vps: Vps) -> None:
    def explain(sql: str) -> str:
        timings = [
            explain_ms(vps.run(f"SET LOCAL jit = off; EXPLAIN (ANALYZE, BUFFERS) {sql}")) for _ in range(args.runs)
        ]
        return " / ".join(_format_ms(timing) for timing in timings)

    print(f"`ordered` route, `extended` scope, country {args.country or 'unknown'}; execution time in ms (JIT off).\n")
    print("| node | songs | API path | ordering | part | page | statement | runs |")
    print("| --- | ---: | --- | --- | --- | --- | --- | --- |")
    for node_id in args.nodes:
        size = scalar_size(vps.run(attribution_size_statement(node_id)), node_id)
        playable = scalar_size(vps.run(playable_size_statement(node_id)), node_id) if "true" in args.parts else None
        for ordering in args.orderings:
            for part in args.parts:
                after = None
                for label in ("first", "next"):
                    print(f"measuring node {node_id} {ordering} {part} {label}", file=sys.stderr)
                    api = ordered_api_path(size, part, playable)
                    cells = f"| {node_id} | {size_label(size)} | {api} | {ordering} | {PART_LABELS[part]} | {label}"
                    rows: list[tuple[UUID, object]] = []
                    for index, sql in enumerate(ordered_reads(node_id, ordering, part, after, args.country), 1):
                        print(f"{cells} | read {index} | {explain(sql)} |", flush=True)
                        # The API reads with JIT off, and a timed out read gives no rows to continue from.
                        output = vps.run(f"SET LOCAL jit = off; {rows_statement(sql)}")
                        if output.returncode != 0 and TIMEOUT_MARKER in output.stderr:
                            print(f"{cells} | rows | timeout |", flush=True)
                            rows = []
                            break
                        rows += json_rows(output)
                        if len(rows) >= PAGE_LIMIT:
                            break
                    page = rows[: PAGE_LIMIT - 1]
                    if not page:
                        break
                    print(f"{cells} | hydration | {explain(hydration_statement([song for song, _ in page]))} |")
                    if len(rows) < PAGE_LIMIT:
                        break
                    song_id, key = page[-1]
                    after = (key, song_id)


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


def _anchors(text: str) -> tuple[UUID | None, ...]:
    return tuple(None if value == "none" else UUID(value) for value in text.split(","))


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--nodes", type=_node_ids, default=DEFAULT_NODES, help="genre graph node ids")
    parser.add_argument("--route", choices=ROUTES, default="list", help="songs list or selection endpoint")
    parser.add_argument("--paths", type=_csv(SELECTION_PATHS), help="semi, array, probe, playable (selection only)")
    parser.add_argument("--anchors", type=_anchors, help="selection: none or a `from` song uuid")
    parser.add_argument("--statements", type=_csv(STATEMENTS), help="selection: page, predecessors, count")
    parser.add_argument("--orderings", type=_csv(ORDERINGS), help="ordered: title, -title, albumYear, -albumYear")
    parser.add_argument("--parts", type=_csv(PARTS), default=PARTS, help="none (all), true, false")
    parser.add_argument("--runs", type=int, default=2, help="EXPLAIN runs per cell (first run may be cold)")
    parser.add_argument("--country", default="FR", help='country of the playable part, "" (selection) if unknown')
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="output line budget of vps-read.sh")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if args.route != "ordered" and args.orderings:
        parser.error("--orderings needs --route ordered")
    if args.route == "ordered":
        if args.paths or args.anchors or args.statements:
            parser.error("--paths, --anchors and --statements do not apply to --route ordered")
        args.orderings = args.orderings or ORDERINGS
    elif args.route == "list":
        if args.anchors or args.statements:
            parser.error("--anchors and --statements need --route selection")
        if args.paths and set(args.paths) - set(PATHS):
            parser.error("the playable, probe, genre and attribution paths need --route selection")
        args.paths = args.paths or PATHS
    else:
        args.paths = args.paths or SELECTION_PATHS
        args.anchors = args.anchors or (None,)
        args.statements = args.statements or STATEMENTS
    return args


def _format_ms(value: float | None) -> str:
    return "timeout" if value is None else f"{value:.0f}"


def _selection_cells(args: argparse.Namespace):
    """``(path, statement, anchor, part)`` of each row. A range needs an anchor and counts playable songs, or all of them
    on the attributions, which have no page and no part."""
    for path in args.paths:
        for statement in args.statements:
            if path == "playable":
                if statement == "page" and "true" in args.parts:
                    yield from ((path, statement, anchor, "true") for anchor in args.anchors)
                continue
            if path in ("genre", "attribution") and statement == "page":
                continue
            for anchor in args.anchors:
                if statement not in RANGE_LOOKUPS:
                    parts = ("none",) if path == "attribution" else args.parts
                    yield from ((path, statement, anchor, part) for part in parts)
                elif anchor is not None:
                    yield path, statement, anchor, "none" if path == "attribution" else "true"


def measure_selection(args: argparse.Namespace, vps: Vps) -> None:
    run_columns = " | ".join(f"run {index}" for index in range(1, args.runs + 1))
    country = args.country or "unknown"
    print(f"`selection` route, `extended` scope, country {country}; execution time in ms (JIT off).\n")
    print(f"| node | songs | API path | path | statement | from | part | {run_columns} |")
    print("| --- | ---: | --- | --- | --- | --- | --- | " + " | ".join("---:" for _ in range(args.runs)) + " |")
    for node_id in args.nodes:
        size = scalar_size(vps.run(attribution_size_statement(node_id)), node_id)
        playable = None
        if "page" in args.statements and "true" in args.parts:
            playable = scalar_size(vps.run(playable_size_statement(node_id)), node_id)
        for path, statement, anchor, part in _selection_cells(args):
            print(f"measuring node {node_id} {path} {statement} {anchor} {part}", file=sys.stderr)
            sql = route_statement(node_id, path, statement, anchor, part, args.country)
            timings = [
                explain_ms(vps.run(f"SET LOCAL jit = off; EXPLAIN (ANALYZE, BUFFERS) {sql}")) for _ in range(args.runs)
            ]
            cells = " | ".join(_format_ms(timing) for timing in timings)
            api = route_api_path(size, statement, part, anchor, playable)
            label = "-" if anchor is None else str(anchor)[:8]
            print(
                f"| {node_id} | {size_label(size)} | {api} | {path} | {statement} | {label} | {PART_LABELS[part]} | {cells} |",
                flush=True,
            )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    vps = Vps(db=args.db, budget=args.budget)
    if args.route == "ordered":
        measure_ordered(args, vps)
        return 0
    if args.route == "selection":
        measure_selection(args, vps)
        return 0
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
