import contextlib
import io
import subprocess
import unittest
from unittest import mock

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
