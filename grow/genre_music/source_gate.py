from django.db import connections

# The shared source gate: `grow_song_genre_gate` (SQL) takes the same key, see the migration that installs it.
SOURCE_LOCK_KEY = 716731928417


def lock_catalogue_sources(*, using: str = "default") -> None:
    """Take the existing source gate before loading state for a managed mutation.

    Canonical lock order for every writer, so no two can deadlock: this source gate, then the genre dataset row
    (`FOR UPDATE`), then the curation write lock (`lock_writes`), then track rows. Network calls happen before the gate.

    A reference publication (`grow.reference.service.publish`) extends it: its changeset row (`FOR UPDATE`, taken only
    by `grow/reference/`), then this gate if a touched domain needs it, then the `ReferenceState` row, then the locks
    its projections take, in the order above. Never take this gate while holding `ReferenceState`: a region publication
    goes without it, so that it does not wait for a titles merge. The place redirect projection takes the curation
    write lock only when its rows change, and curation writers must not take `ReferenceState` in reverse order.
    Any change of `ReferenceOwnership` must lock `ReferenceState`.

    The seed (`grow.reference.seed`) takes `ReferenceState` before its own new changeset, which is safe only while its
    `places` domain does not need this gate.
    """
    with connections[using].cursor() as cursor:
        cursor.execute("SHOW transaction_isolation")
        if cursor.fetchone()[0] != "read committed":
            raise ValueError("Catalogue writes require READ COMMITTED isolation")
        cursor.execute(f"SELECT pg_advisory_xact_lock({SOURCE_LOCK_KEY})")
