import contextlib
import io
import subprocess
import unittest
from unittest import mock
from uuid import UUID

from benchmarks.staging_plans import genre_selection as tool


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class RenderSqlTest(unittest.TestCase):
    def test_inlines_literals(self):
        sql = tool.render_sql("SELECT %s, %s, %s, %s", ("it's", True, None, 7))
        self.assertEqual(sql, "SELECT 'it''s', TRUE, NULL, 7")


class SelectionStatementTest(unittest.TestCase):
    def test_array_path_pages_through_an_id_array(self):
        sql = tool.selection_statement(21379, "array", "none", "FR")
        self.assertIn("= ANY(ARRAY(SELECT", sql)
        self.assertIn("LIMIT 101", sql)

    def test_semi_path_uses_a_subquery(self):
        sql = tool.selection_statement(21379, "semi", "none", "FR")
        self.assertIn("IN (SELECT", sql)
        self.assertNotIn("= ANY(ARRAY(SELECT", sql)

    def test_each_playable_part_is_its_own_statement(self):
        all_songs = tool.selection_statement(21379, "array", "none", "FR")
        playable = tool.selection_statement(21379, "array", "true", "FR")
        unplayable = tool.selection_statement(21379, "array", "false", "FR")
        self.assertEqual(len({all_songs, playable, unplayable}), 3)

    def test_size_statement_reads_the_catalogue_counts(self):
        self.assertIn("grow_genre_catalogue_count", tool.size_statement(21379))

    def test_api_path_switches_at_the_threshold(self):
        tool.setup_django()
        from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS

        self.assertEqual(tool.api_path(SMALL_SELECTION_MAX_SONGS), "array")
        self.assertEqual(tool.api_path(SMALL_SELECTION_MAX_SONGS + 1), "semi")


ANCHOR = UUID("80000000-0000-0000-0000-000000000000")


class OrderedRouteTest(unittest.TestCase):
    def test_reads_are_the_reader_statements(self):
        dated, undated = tool.ordered_reads(21354, "-albumYear", "true", None, "FR")
        self.assertIn('FROM "grow_song_order"', dated)
        self.assertIn("LIMIT 101", dated)
        self.assertIn('"grow_song_order"."album_year" IS NULL', undated)
        (title,) = tool.ordered_reads(21354, "title", "none", ("it's", ANCHOR), "")
        self.assertIn("(grow_song_order.title, grow_song_order.song_id) > ('it''s',", title)
        self.assertIn("UNION ALL", title)

    def test_rows_are_read_from_csv(self):
        output = _completed('json_build_array\n"[""80000000-0000-0000-0000-000000000000"", ""a, b""]"\n')
        self.assertEqual(tool.json_rows(output), [(ANCHOR, "a, b")])

    def test_first_and_next_pages_are_measured(self):
        rows = "json_build_array\n" + f'"[""{ANCHOR}"", ""a""]"\n' * tool.PAGE_LIMIT

        def run(vps, sql):
            if "EXPLAIN" in sql:
                return _completed("Execution Time: 1.0 ms\n")
            return _completed("size\n400000\n" if "AS size" in sql else rows)

        with (
            mock.patch.object(tool.Vps, "run", run),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            tool.main(["--route", "ordered", "--nodes", "1", "--orderings", "title", "--parts", "none", "--runs", "1"])
        self.assertIn("| 1 | >300,000 | walk | title | all | next | hydration | 1 |", out.getvalue())

    def test_a_timed_out_read_does_not_stop_the_run(self):
        def run(vps, sql):
            if "AS size" in sql:
                return _completed("size\n400000\n")
            return _completed(stderr=tool.TIMEOUT_MARKER, returncode=1)

        with (
            mock.patch.object(tool.Vps, "run", run),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            tool.main(
                ["--route", "ordered", "--nodes", "1", "--orderings", "title,-title", "--parts", "none", "--runs", "1"]
            )
        self.assertIn("| -title | all | first | rows | timeout |", out.getvalue())

    def test_ordered_api_path(self):
        tool.setup_django()
        from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS, SPARSE_PLAYABLE_ORDERED_MAX_SONGS

        large = SMALL_SELECTION_MAX_SONGS + 1
        self.assertEqual(tool.ordered_api_path(SMALL_SELECTION_MAX_SONGS, "none", None), "queryset")
        self.assertEqual(tool.ordered_api_path(large, "true", SPARSE_PLAYABLE_ORDERED_MAX_SONGS), "queryset")
        self.assertEqual(tool.ordered_api_path(large, "true", SPARSE_PLAYABLE_ORDERED_MAX_SONGS + 1), "walk")


class RouteStatementTest(unittest.TestCase):
    def _page(self, path: str, anchor: UUID | None = None) -> str:
        return tool.route_statement(21354, path, "page", anchor, "true", "")

    def test_playable_path_looks_ids_up_on_the_genre_column(self):
        sql = self._page("playable")
        self.assertIn('"grow_song"."track_id" = ANY(ARRAY(', sql)
        self.assertIn('."genre_id" = ANY(ARRAY(', sql)

    def test_api_path_of_a_playable_page_with_few_playable_songs(self):
        tool.setup_django()
        from grow.genre_graph.selection import SPARSE_PLAYABLE_MAX_SONGS

        self.assertEqual(tool.route_api_path(100, "page", "true", playable=SPARSE_PLAYABLE_MAX_SONGS), "playable")
        self.assertEqual(tool.route_api_path(100, "page", "true", playable=SPARSE_PLAYABLE_MAX_SONGS + 1), "array")
        self.assertEqual(tool.route_api_path(100, "page", "none", playable=0), "array")

    def test_each_path_has_its_marker(self):
        array, probe, semi = (self._page(path) for path in ("array", "probe", "semi"))
        self.assertIn('"grow_song"."track_id" = ANY(ARRAY(', array)
        self.assertNotIn('"grow_song"."track_id" = ANY(ARRAY(', probe)
        self.assertIn(") = ANY(ARRAY(", probe)
        self.assertIn('"grow_song"."track_id" IN (SELECT', semi)
        self.assertNotIn("= ANY(ARRAY(", semi)

    def test_page_includes_the_serializers_album_join(self):
        sql = self._page("probe")
        self.assertIn('LEFT OUTER JOIN "grow_album"', sql)
        self.assertNotIn('"user_id" IS NULL', sql)

    def test_anchor_seeks_on_the_primary_key(self):
        sql = self._page("probe", ANCHOR)
        self.assertIn(f'"grow_song"."track_id" >= \'{ANCHOR}\'', sql)
        self.assertNotIn('"track_id" IS NULL', sql)
        self.assertIn("LIMIT 101", sql)

    def test_predecessors_count_every_row_before_the_anchor(self):
        sql = tool.route_statement(21354, "genre", "predecessors", ANCHOR, "true", "FR")
        self.assertTrue(sql.startswith("SELECT count(*) FROM ("))
        self.assertIn(f'"grow_song"."track_id" < \'{ANCHOR}\'', sql)
        self.assertIn('"grow_song"."genre_id" = ANY(ARRAY(', sql)
        self.assertNotIn("LIMIT", sql)
        self.assertNotIn('JOIN "grow_album"', sql)

    def test_successors_count_every_row_from_the_anchor(self):
        sql = tool.route_statement(21354, "genre", "successors", ANCHOR, "true", "FR")
        self.assertIn(f'"grow_song"."track_id" >= \'{ANCHOR}\'', sql)
        self.assertNotIn("LIMIT", sql)

    def test_attribution_ranges_count_on_the_node(self):
        for statement, operator in (("predecessors", "<"), ("successors", ">=")):
            sql = tool.route_statement(21354, "attribution", statement, ANCHOR, "none", "FR")
            self.assertTrue(sql.startswith("SELECT count(*) FROM ("))
            self.assertIn(f"\"track_id\" {operator} '{ANCHOR}'", sql)
            self.assertIn('"node_id" = ANY(ARRAY(', sql)
            self.assertNotIn("grow_song", sql)

    def test_count_counts_the_whole_part(self):
        sql = tool.route_statement(21354, "semi", "count", ANCHOR, "true", "FR")
        self.assertTrue(sql.startswith("SELECT count(*) FROM ("))
        self.assertNotIn("LIMIT", sql)

    def test_size_is_read_from_the_attributions(self):
        sql = tool.attribution_size_statement(21354)
        self.assertIn("genregraphattribution", sql)
        self.assertNotIn("grow_genre_catalogue_count", sql)
        self.assertIn("LIMIT 300001", sql)

    def test_api_paths_of_the_selection_statements(self):
        tool.setup_django()
        from grow.genre_graph.selection import SMALL_SELECTION_MAX_SONGS

        over = SMALL_SELECTION_MAX_SONGS + 1
        self.assertEqual(tool.route_api_path(over, "page", "true"), "probe")
        self.assertEqual(tool.route_api_path(over, "predecessors", "true"), "genre")
        self.assertEqual(tool.route_api_path(over, "successors", "none"), "attribution")
        self.assertEqual(tool.route_api_path(over, "count", "false"), "projection")
        self.assertEqual(tool.route_api_path(over, "count", "true", ANCHOR), "genre")
        self.assertEqual(tool.route_api_path(over, "count", "false", ANCHOR), "attribution-genre")
        self.assertEqual(tool.route_api_path(SMALL_SELECTION_MAX_SONGS, "page", "none"), "array")


class MainTest(unittest.TestCase):
    def _main(self, argv: list[str], *outputs: subprocess.CompletedProcess[str]) -> tuple[list[str], list[str]]:
        stdout = io.StringIO()
        with mock.patch.object(tool, "Vps") as vps, contextlib.redirect_stdout(stdout):
            vps.return_value.run.side_effect = outputs
            with contextlib.redirect_stderr(io.StringIO()):
                tool.main(argv)
        return stdout.getvalue().splitlines(), [call.args[0] for call in vps.return_value.run.call_args_list]

    def test_list_route_output_is_unchanged(self):
        lines, _ = self._main(
            ["--nodes", "21379", "--paths", "array", "--parts", "none", "--runs", "1"],
            _completed(stdout="state\nglobal\n"),
            _completed(stdout="size\n20000\n"),
            _completed(stdout="Execution Time: 34.0 ms\n"),
        )
        self.assertEqual(
            lines,
            [
                "| node | songs | API path | path | part | run 1 |",
                "| --- | ---: | --- | --- | --- | ---: |",
                "| 21379 | 20,000 | array | array | all | 34 |",
            ],
        )

    def test_selection_route_skips_predecessors_without_an_anchor(self):
        args = ["--route", "selection", "--nodes", "21354", "--paths", "probe", "--parts", "none", "--runs", "1"]
        lines, queries = self._main(
            [*args, "--anchors", f"none,{ANCHOR}", "--statements", "predecessors", "--country", ""],
            _completed(stdout="size\n426000\n"),
            _completed(stdout="Execution Time: 500.0 ms\n"),
        )
        self.assertEqual(lines[-1], "| 21354 | >300,000 | genre | probe | predecessors | 80000000 | playable | 500 |")
        self.assertIn("country unknown", lines[0])
        self.assertTrue(queries[-1].startswith("SET LOCAL jit = off; EXPLAIN (ANALYZE, BUFFERS) "))

    def test_selection_route_names_the_playable_api_path_without_measuring_it(self):
        args = ["--route", "selection", "--nodes", "21354", "--paths", "probe", "--parts", "true", "--runs", "1"]
        lines, _ = self._main(
            [*args, "--statements", "page"],
            _completed(stdout="size\n426000\n"),
            _completed(stdout="size\n269\n"),
            _completed(stdout="Execution Time: 500.0 ms\n"),
        )
        self.assertEqual(lines[-1], "| 21354 | >300,000 | playable | probe | page | - | playable | 500 |")

    def test_list_route_refuses_the_probe(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            tool.parse_args(["--paths", "probe"])


class ExplainMsTest(unittest.TestCase):
    def test_reads_the_execution_time(self):
        output = _completed(
            stdout="QUERY PLAN\nLimit  (cost=0.00..1.00)\nPlanning Time: 0.1 ms\nExecution Time: 221.534 ms\n"
        )
        self.assertEqual(tool.explain_ms(output), 221.534)

    def test_statement_timeout_is_none(self):
        output = _completed(stderr="ERROR: ERROR:  canceling statement due to statement timeout\n", returncode=2)
        self.assertIsNone(tool.explain_ms(output))

    def test_missing_execution_time_fails(self):
        with self.assertRaises(RuntimeError):
            tool.explain_ms(_completed(stdout="QUERY PLAN\nLimit  (cost=0.00..1.00)\n"))

    def test_other_failures_fail(self):
        with self.assertRaises(RuntimeError):
            tool.explain_ms(_completed(stderr="ERROR: relation does not exist\n", returncode=2))


class NodeStateTest(unittest.TestCase):
    def test_statement_reads_the_node_state(self):
        sql = tool.node_state_statement(21379)
        self.assertIn("state", sql)
        self.assertIn("21379", sql)

    def test_reads_the_state(self):
        self.assertEqual(tool.node_state(_completed(stdout="state\nglobal\n"), 21379), "global")

    def test_no_row_fails(self):
        with self.assertRaises(RuntimeError):
            tool.node_state(_completed(stdout="state\n"), 21379)

    def test_failed_query_fails(self):
        with self.assertRaises(RuntimeError):
            tool.node_state(_completed(stderr="ERROR: boom\n", returncode=2), 21379)

    def test_main_refuses_a_regional_node(self):
        with mock.patch.object(tool, "Vps") as vps:
            vps.return_value.run.return_value = _completed(stdout="state\nregional\n")
            with self.assertRaises(RuntimeError), contextlib.redirect_stdout(io.StringIO()):
                tool.main(["--nodes", "21379"])


class ScalarSizeTest(unittest.TestCase):
    def test_reads_the_size(self):
        self.assertEqual(tool.scalar_size(_completed(stdout="size\n152000\n"), 21379), 152000)

    def test_no_row_fails(self):
        with self.assertRaises(RuntimeError):
            tool.scalar_size(_completed(stdout="size\n"), 21379)
