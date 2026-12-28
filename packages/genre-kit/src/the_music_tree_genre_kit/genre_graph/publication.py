"""SQL assignment publication for a staged population under its dataset write lock."""

from contextlib import contextmanager, nullcontext
from uuid import uuid4

from django.db import DatabaseError, connection
from the_music_tree_genre_graph import GraphValidationError

from .models import (
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphEvidence,
    GenreGraphNode,
)


def archive_population(cursor, *, dataset, affected, fresh=False) -> int:
    """Archive SQL populations; only graph-sized decisions ever enter Python.

    `fresh` asserts every state revision of `affected` was just minted, so none is archived yet: the history
    insert then never reads the table it writes, whose statistics cannot reflect the rows it adds.
    """
    quote = connection.ops.quote_name
    attribution, link, evidence, node, state, history = (
        quote(model._meta.db_table)
        for model in (
            GenreGraphAttribution,
            GenreGraphAttributionEvidence,
            GenreGraphEvidence,
            GenreGraphNode,
            GenreGraphAssignmentState,
            GenreGraphAttributionRevision,
        )
    )
    evidence_json = "jsonb_build_object('decisionId', e.decision_id, 'source', e.source, 'rationale', e.rationale)"
    archived = "" if fresh else f" AND NOT EXISTS (SELECT 1 FROM {history} h WHERE h.revision = s.revision)"
    # The inner grouping captures complete assignments, including unaffected destinations.
    cursor.execute(
        f"""INSERT INTO {history} (revision, dataset_id, track_id, graph_revision, attributions, created_at)
        SELECT s.revision, s.dataset_id, s.track_id, %s, COALESCE(population.attributions, '{{}}'::jsonb), CURRENT_TIMESTAMP
        FROM {state} s JOIN {affected} changed ON changed.track_id = s.track_id
        LEFT JOIN (
            SELECT track_id, jsonb_object_agg(identity, evidence) AS attributions FROM (
                SELECT track_id, identity, jsonb_agg(evidence ORDER BY decision_id) AS evidence FROM (
                    SELECT a.track_id, n.identity, e.decision_id, {evidence_json} AS evidence
                    FROM {attribution} a JOIN {node} n ON n.id = a.node_id
                    JOIN {affected} changed ON changed.track_id = a.track_id
                    JOIN {link} l ON l.attribution_id = a.id JOIN {evidence} e ON e.id = l.evidence_id
                    WHERE a.dataset_id = %s ORDER BY a.track_id, n.identity, e.decision_id
                ) ordered_evidence GROUP BY track_id, identity
            ) sets GROUP BY track_id
        ) population ON population.track_id = s.track_id
        WHERE s.dataset_id = %s{archived}""",
        [
            GenreGraphAttributionRevision._meta.get_field("graph_revision").get_db_prep_value(
                dataset.revision, connection
            ),
            dataset.pk,
            dataset.pk,
        ],
    )
    return cursor.rowcount


BYPASS_SETTING = "the_music_tree_genre_kit.staged_publication"


@contextmanager
def _staged_publication_bypass(cursor):
    """Let the row-level guards of migration 0025 stand down; the set-wise checks of this module replace them."""
    cursor.execute("SELECT set_config(%s, 'on', true)", [BYPASS_SETTING])
    try:
        yield
    finally:
        try:
            cursor.execute("SELECT set_config(%s, 'off', true)", [BYPASS_SETTING])
        except DatabaseError:
            # The transaction is already aborted; its rollback restores the transaction-local setting.
            pass


def _affected_select(*, population, desired, attribution, link, state, dataset_pk):
    """SQL and parameters selecting `(n, track_id, had_state, has_desired)` for the tracks whose stored set differs.

    `had_state` and `has_desired` let the later writes skip reading `state` and `desired` per row: on a first
    load these tables have no statistics, and a statement reading the table it fills degenerates quadratically.

    Anti/semi-joins on both sides of the difference between the stored and the desired sets; a stored
    attribution without evidence never matches, so it always counts as a difference. Never put an EXISTS under
    an OR: the planner then cannot turn it into a semi-join and, once the hash no longer fits in memory (16 M
    tracks), runs a non-hashed subplan per row. Split the OR into UNION branches instead.
    """
    has_state = f"EXISTS (SELECT 1 FROM {state} s WHERE s.dataset_id = %s AND s.track_id = {{track}})"
    current = (
        f"SELECT a.track_id, a.node_id, l.evidence_id FROM {attribution} a "
        f"JOIN {population} p ON p.track_id = a.track_id "
        f"LEFT JOIN {link} l ON l.attribution_id = a.id WHERE a.dataset_id = %s"
    )
    select = f"""SELECT row_number() OVER (ORDER BY changed.track_id) AS n, changed.track_id,
                    s.track_id IS NOT NULL AS had_state, d.track_id IS NOT NULL AS has_desired FROM (
                    SELECT p.track_id FROM {population} p
                    WHERE NOT {has_state.format(track="p.track_id")}
                        AND EXISTS (SELECT 1 FROM {desired} d WHERE d.track_id = p.track_id)
                    UNION
                    SELECT p.track_id FROM {population} p
                    WHERE NOT {has_state.format(track="p.track_id")}
                        AND EXISTS (SELECT 1 FROM {attribution} a
                            WHERE a.dataset_id = %s AND a.track_id = p.track_id)
                    UNION
                    SELECT c.track_id FROM ({current}) c
                    WHERE {has_state.format(track="c.track_id")} AND NOT EXISTS (
                        SELECT 1 FROM {desired} d
                        WHERE d.track_id = c.track_id AND d.node_id = c.node_id AND d.evidence_id = c.evidence_id)
                    UNION
                    SELECT d.track_id FROM {desired} d
                    WHERE {has_state.format(track="d.track_id")} AND NOT EXISTS (
                        SELECT 1 FROM {attribution} a JOIN {link} l ON l.attribution_id = a.id
                        WHERE a.dataset_id = %s AND a.track_id = d.track_id AND a.node_id = d.node_id
                            AND l.evidence_id = d.evidence_id)
                ) changed
                LEFT JOIN {state} s ON s.dataset_id = %s AND s.track_id = changed.track_id
                LEFT JOIN (SELECT DISTINCT track_id FROM {desired}) d ON d.track_id = changed.track_id"""
    return select, [dataset_pk] * 8


def publish_staged_attributions(*, dataset, population, assignments, chunk_size=None, on_step=None):
    """Replace complete sets for population(track_id) from assignments(track_id,node_id,evidence_id).

    The caller holds the dataset write lock and owns both temporary staging tables.
    Populations stay in SQL. Only tracks whose set changes are touched: tracks without a state and without desired
    assignments get neither a state nor a history. Bulk writes run in chunks of `chunk_size` affected tracks
    (all at once when None), checking deferred constraints after each chunk. `on_step(name)` returns a context
    manager wrapped around each phase (affected, lock, archive_before, write, state, archive_after, analyze).
    """
    from the_music_tree_genre_kit.track.Track import Track

    from .models import GenreGraphDataset
    from .storage import require_graph_write_context

    require_graph_write_context()
    if chunk_size is not None and chunk_size < 1:
        raise ValueError("chunk_size must be positive")

    def step(name):
        return on_step(name) if on_step else nullcontext()

    quote = connection.ops.quote_name
    population, desired = quote(population), quote(assignments)
    attribution, link, evidence, node, state, track, dataset_table = (
        quote(model._meta.db_table)
        for model in (
            GenreGraphAttribution,
            GenreGraphAttributionEvidence,
            GenreGraphEvidence,
            GenreGraphNode,
            GenreGraphAssignmentState,
            Track,
            GenreGraphDataset,
        )
    )
    suffix = uuid4().hex
    affected = quote(f"graph_assignment_changes_{suffix}")
    with connection.cursor() as cursor:
        cursor.execute(
            f"""SELECT EXISTS (
            SELECT 1 FROM {desired} d LEFT JOIN {population} p ON p.track_id = d.track_id
            LEFT JOIN {node} n ON n.id = d.node_id LEFT JOIN {evidence} e ON e.id = d.evidence_id
            WHERE p.track_id IS NULL OR n.id IS NULL OR n.dataset_id <> %s OR NOT n.is_active
                OR e.id IS NULL OR e.dataset_id <> %s
            UNION ALL SELECT 1 FROM {population} p LEFT JOIN {track} t ON t.uuid = p.track_id
            WHERE t.uuid IS NULL OR t.user_id IS NOT NULL
        )""",
            [dataset.pk, dataset.pk],
        )
        if cursor.fetchone()[0]:
            raise GraphValidationError(
                "Staged assignments require ownerless tracks and active dataset identities/evidence"
            )
        cursor.execute(
            f"""SELECT EXISTS (
            SELECT 1 FROM {desired} d JOIN {population} p ON p.track_id = d.track_id
            GROUP BY d.track_id HAVING count(DISTINCT d.node_id) > 1)"""
        )
        if cursor.fetchone()[0]:
            raise GraphValidationError("A track holds at most one node per dataset in staged assignments")
        with step("affected"):
            select, params = _affected_select(
                population=population,
                desired=desired,
                attribution=attribution,
                link=link,
                state=state,
                dataset_pk=dataset.pk,
            )
            cursor.execute(f"CREATE TEMPORARY TABLE {affected} AS {select}", params)
            cursor.execute(f"CREATE UNIQUE INDEX {quote(f'graph_changes_n_{suffix}')} ON {affected} (n)")
            cursor.execute(f"CREATE UNIQUE INDEX {quote(f'graph_changes_track_{suffix}')} ON {affected} (track_id)")
            cursor.execute(f"ANALYZE {affected}")
            cursor.execute(f"SELECT count(*) FROM {affected}")
            total = cursor.fetchone()[0]
            cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {affected} WHERE had_state)")
            any_state = cursor.fetchone()[0]
        with step("lock"):
            cursor.execute(f"SELECT 1 FROM {dataset_table} WHERE key = %s FOR UPDATE", [dataset.pk])
            cursor.execute(
                f"DO $$ BEGIN PERFORM t.uuid FROM {track} t JOIN {affected} a ON a.track_id = t.uuid "
                f"ORDER BY t.uuid FOR UPDATE OF t; END $$"
            )
            cursor.execute(
                f"SELECT EXISTS (SELECT 1 FROM {affected} a JOIN {track} t ON t.uuid = a.track_id "
                f"WHERE t.user_id IS NOT NULL)"
            )
            if cursor.fetchone()[0]:
                raise GraphValidationError("Staged assignments require ownerless tracks")
        with step("archive_before"):
            # Only tracks that already hold a state have something to archive.
            archive_population(cursor, dataset=dataset, affected=affected)
        size = chunk_size or max(total, 1)
        chunks = [(low, low + size - 1) for low in range(1, total + 1, size)]
        tables = [
            model._meta.db_table
            for model in (
                GenreGraphAttribution,
                GenreGraphAttributionEvidence,
                GenreGraphAssignmentState,
                GenreGraphEvidence,
                GenreGraphNode,
                GenreGraphAttributionRevision,
            )
        ]
        cursor.execute(
            "SELECT DISTINCT conname FROM pg_constraint WHERE condeferrable AND NOT condeferred "
            "AND conrelid::regclass::text = ANY(%s)",
            [[quote(table) if quote(table) != table else table for table in tables]],
        )
        restore_immediate = sorted(row[0] for row in cursor.fetchall())

        def check_constraints():
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            # Overrides any mode the caller set; the constraints are re-checked at commit anyway.
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
            if restore_immediate:
                cursor.execute("SET CONSTRAINTS " + ", ".join(quote(name) for name in restore_immediate) + " IMMEDIATE")

        cursor.execute(f"SELECT EXISTS (SELECT 1 FROM {attribution} WHERE dataset_id = %s)", [dataset.pk])
        any_attribution = cursor.fetchone()[0]
        planned = quote(f"graph_planned_attributions_{suffix}")
        # No write below reads the table it fills: their statistics lag behind the rows a statement adds.
        with _staged_publication_bypass(cursor):
            with step("write"):
                for low, high in chunks:
                    bounds = [dataset.pk, low, high]
                    if any_attribution:
                        selected = (
                            f"SELECT a.id FROM {attribution} a JOIN {affected} p ON p.track_id = a.track_id "
                            f"WHERE a.dataset_id = %s AND p.n BETWEEN %s AND %s"
                        )
                        cursor.execute(f"DELETE FROM {link} WHERE attribution_id IN ({selected})", bounds)
                        cursor.execute(f"DELETE FROM {attribution} WHERE id IN ({selected})", bounds)
                    # Ids drawn up front let the links be written without reading the new attributions back.
                    cursor.execute(
                        f"""CREATE TEMPORARY TABLE {planned} AS
                        SELECT nextval(pg_get_serial_sequence(%s, 'id')) AS id, track_id, node_id FROM (
                            SELECT DISTINCT d.track_id, d.node_id FROM {desired} d JOIN {affected} p
                            ON p.track_id = d.track_id WHERE p.n BETWEEN %s AND %s
                        ) chunk""",
                        [attribution, low, high],
                    )
                    cursor.execute(f"ANALYZE {planned}")
                    cursor.execute(
                        f"INSERT INTO {attribution} (id, track_id, node_id, dataset_id) "
                        f"SELECT id, track_id, node_id, %s FROM {planned}",
                        [dataset.pk],
                    )
                    cursor.execute(
                        f"""INSERT INTO {link} (attribution_id, evidence_id)
                        SELECT DISTINCT a.id, d.evidence_id FROM {desired} d
                        JOIN {planned} a ON a.track_id = d.track_id AND a.node_id = d.node_id"""
                    )
                    cursor.execute(f"DROP TABLE {planned}")
                    check_constraints()
            with step("state"):
                for low, high in chunks:
                    if any_state:
                        cursor.execute(
                            f"UPDATE {state} SET revision = gen_random_uuid() WHERE dataset_id = %s AND track_id IN "
                            f"(SELECT track_id FROM {affected} WHERE had_state AND n BETWEEN %s AND %s)",
                            [dataset.pk, low, high],
                        )
                    # New tracks receive their final token directly: nothing was archived for them before.
                    cursor.execute(
                        f"""INSERT INTO {state} (dataset_id, track_id, revision)
                        SELECT %s, p.track_id, gen_random_uuid() FROM {affected} p
                        WHERE NOT p.had_state AND p.has_desired AND p.n BETWEEN %s AND %s""",
                        [dataset.pk, low, high],
                    )
                    check_constraints()
                # The history archive below joins these tables; plan it on their new size.
                for model in (GenreGraphAssignmentState, GenreGraphAttribution, GenreGraphAttributionEvidence):
                    cursor.execute(f"ANALYZE {quote(model._meta.db_table)}")
        if total:
            # The row-level CAS triggers bumped this token; the bypass skips them, so bump it once here.
            cursor.execute(
                f"UPDATE {dataset_table} SET membership_revision = gen_random_uuid() WHERE key = %s", [dataset.pk]
            )
        with step("archive_after"):
            # Every state of `affected` holds a token minted above, so none is archived yet.
            archive_population(cursor, dataset=dataset, affected=affected, fresh=True)
        with step("analyze"):
            for model in (GenreGraphAttributionRevision, GenreGraphEvidence):
                cursor.execute(f"ANALYZE {quote(model._meta.db_table)}")
        cursor.execute(f"DROP TABLE {affected}")
