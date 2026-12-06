from uuid import uuid4

from grow.bulk_import.BulkImportRun import BulkImportRun
from grow.model.import_run.ImportRun import ImportRun


def create_reviewed_song_run(**kwargs):
    metadata = {
        "graph_revision": uuid4(),
        "membership_revision": uuid4(),
        "expected_parts": {"songs": 1, "assignments": 1},
    }
    return BulkImportRun.objects.create(kind=ImportRun.Kind.SONGS, **(metadata | kwargs))


def create_import_run(kind, **kwargs):
    """A run of any kind; a songs run carries the review metadata its check constraint requires."""
    if kind == ImportRun.Kind.SONGS:
        return create_reviewed_song_run(**kwargs)
    return BulkImportRun.objects.create(kind=kind, **kwargs)
