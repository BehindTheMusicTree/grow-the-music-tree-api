"""Set-based retirement publication, with complete before/after assignment archives."""

from uuid import uuid4

from django.db import connection

from .assignments import register_evidence_with_count
from .models import (
    GenreGraphAssignmentState,
    GenreGraphAttribution,
    GenreGraphAttributionEvidence,
    GenreGraphAttributionRevision,
    GenreGraphEvidence,
)
from .publication import archive_population
from .statistics import analyze_changed_tables


def remap_retirements(*, dataset, decisions, nodes, previous_revision):
    if not decisions:
        return
    from the_music_tree_genre_kit.track.Track import Track

    registered, evidence_created = register_evidence_with_count(
        dataset, [decision["provenance"] for decision in decisions.values()]
    )
    changes = {GenreGraphEvidence._meta.db_table: evidence_created}
    quote = connection.ops.quote_name
    attribution, link, track = (
        quote(model._meta.db_table) for model in (GenreGraphAttribution, GenreGraphAttributionEvidence, Track)
    )
    mapping = quote(f"graph_retirements_{uuid4().hex}")
    affected = quote(f"graph_retired_tracks_{uuid4().hex}")
    with connection.cursor() as cursor:
        cursor.execute(
            f"""CREATE TEMPORARY TABLE {affected} AS
            SELECT a.track_id, a.id AS attribution_id, a.node_id FROM {attribution} a
            WHERE a.dataset_id = %s AND a.node_id = ANY(%s::bigint[])""",
            [dataset.pk, [nodes[identity].pk for identity in decisions]],
        )
        count = cursor.rowcount
        if not count:
            analyze_changed_tables(cursor, changes)
            cursor.execute(f"DROP TABLE {affected}")
            return
        cursor.execute(f"CREATE UNIQUE INDEX ON {affected} (track_id)")
        cursor.execute(f"ANALYZE {affected}")
        cursor.execute(
            f"CREATE TEMPORARY TABLE {mapping} (node_id bigint PRIMARY KEY, target_id bigint, evidence_id bigint)"
        )
        cursor.executemany(
            f"INSERT INTO {mapping} VALUES (%s, %s, %s)",
            [
                (
                    nodes[identity].pk,
                    nodes[decision["target"]].pk if decision["target"] else None,
                    registered[decision["provenance"]["decisionId"]].pk,
                )
                for identity, decision in decisions.items()
            ],
        )
        cursor.execute(f"ANALYZE {mapping}")
        joined = f"{affected} c JOIN {mapping} m USING (node_id)"
        cursor.execute(f"SELECT bool_or(m.target_id IS NOT NULL), bool_or(m.target_id IS NULL) FROM {joined}")
        move, clear = cursor.fetchone()
        # PERFORM discards rows in the backend instead of returning a catalogue to Python.
        cursor.execute(
            f"DO $$ BEGIN PERFORM t.uuid FROM {track} t JOIN {affected} c ON c.track_id = t.uuid ORDER BY t.uuid FOR UPDATE OF t; END $$"
        )
        published_revision = dataset.revision
        dataset.revision = previous_revision
        try:
            archived = archive_population(cursor, dataset=dataset, affected=affected)
        finally:
            dataset.revision = published_revision
        links_changed = 0
        if move:
            # There is at most one attribution per dataset and track. Moving it keeps its existing evidence links.
            cursor.execute(f"""UPDATE {attribution} a SET node_id = m.target_id
                FROM {joined} WHERE a.id = c.attribution_id AND m.target_id IS NOT NULL""")
            cursor.execute(f"""INSERT INTO {link} (attribution_id, evidence_id)
                SELECT c.attribution_id, m.evidence_id FROM {joined} WHERE m.target_id IS NOT NULL
                ON CONFLICT (attribution_id, evidence_id) DO NOTHING""")
            links_changed += cursor.rowcount
        if clear:
            cursor.execute(f"""DELETE FROM {link} l USING {joined}
                WHERE l.attribution_id = c.attribution_id AND m.target_id IS NULL""")
            links_changed += cursor.rowcount
            cursor.execute(f"""DELETE FROM {attribution} a USING {joined}
                WHERE a.id = c.attribution_id AND m.target_id IS NULL""")
        archived += archive_population(cursor, dataset=dataset, affected=affected)
        changes.update(
            {
                GenreGraphAttribution._meta.db_table: count,
                GenreGraphAttributionEvidence._meta.db_table: links_changed,
                GenreGraphAssignmentState._meta.db_table: count,
                GenreGraphAttributionRevision._meta.db_table: archived,
            }
        )
        analyze_changed_tables(cursor, changes)
        cursor.execute(f"DROP TABLE {affected}")
        cursor.execute(f"DROP TABLE {mapping}")
