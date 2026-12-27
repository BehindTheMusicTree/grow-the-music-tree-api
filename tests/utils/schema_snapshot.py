"""Deterministic description of the migrated `public` schema, built from PostgreSQL's own definitions."""

import json

_QUERIES = {
    "tables": """
        SELECT c.relname, jsonb_build_object(
            'kind', c.relkind, 'persistence', c.relpersistence, 'options', c.reloptions,
            'row_security', c.relrowsecurity)
        FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm')
    """,
    "columns": """
        SELECT c.relname || '.' || a.attname, jsonb_build_object(
            'type', format_type(a.atttypid, a.atttypmod), 'not_null', a.attnotnull,
            'default', pg_get_expr(d.adbin, d.adrelid), 'identity', a.attidentity, 'generated', a.attgenerated,
            'collation', co.collname, 'storage', a.attstorage, 'statistics', a.attstattarget)
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        LEFT JOIN pg_collation co ON co.oid = a.attcollation
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm')
          AND a.attnum > 0 AND NOT a.attisdropped
    """,
    "constraints": """
        SELECT conrelid::regclass::text || '.' || conname, to_jsonb(pg_get_constraintdef(oid)
            || CASE WHEN convalidated THEN '' ELSE ' [not validated]' END)
        FROM pg_constraint WHERE connamespace = 'public'::regnamespace
    """,
    "indexes": """
        SELECT c.relname, to_jsonb(pg_get_indexdef(i.indexrelid)
            || CASE WHEN i.indisvalid THEN '' ELSE ' [invalid]' END)
        FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
        WHERE c.relnamespace = 'public'::regnamespace
    """,
    "sequences": """
        SELECT s.relname, jsonb_build_object(
            'type', format_type(q.seqtypid, NULL), 'start', q.seqstart, 'increment', q.seqincrement,
            'owner', (SELECT d.refobjid::regclass::text || '.' || a.attname FROM pg_depend d
                JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
                WHERE d.objid = s.oid AND d.deptype IN ('a', 'i') LIMIT 1))
        FROM pg_sequence q JOIN pg_class s ON s.oid = q.seqrelid
        WHERE s.relnamespace = 'public'::regnamespace
    """,
    "functions": """
        SELECT p.oid::regprocedure::text, to_jsonb(pg_get_functiondef(p.oid))
        FROM pg_proc p
        WHERE p.pronamespace = 'public'::regnamespace AND p.prokind IN ('f', 'p')
          AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
    """,
    "triggers": """
        SELECT tgrelid::regclass::text || '.' || tgname, to_jsonb(pg_get_triggerdef(oid) || ' ' || tgenabled::text)
        FROM pg_trigger WHERE NOT tgisinternal
    """,
    "types": """
        SELECT t.typname, to_jsonb(t.typtype::text) FROM pg_type t
        WHERE t.typnamespace = 'public'::regnamespace AND t.typtype IN ('e', 'd')
    """,
    "extensions": "SELECT extname, to_jsonb(extversion) FROM pg_extension",
}


def snapshot(connection) -> dict:
    """Return `{category: {object name: definition}}` for everything the migrations install."""
    with connection.cursor() as cursor:
        result = {}
        for category, query in _QUERIES.items():
            cursor.execute(f"SELECT jsonb_object_agg(name, definition) FROM ({query}) AS q(name, definition)")
            value = cursor.fetchone()[0]
            result[category] = _decode(value)
    return result


def _decode(value):
    # Django leaves jsonb undecoded on a raw cursor.
    return json.loads(value) if isinstance(value, str) else (value or {})
