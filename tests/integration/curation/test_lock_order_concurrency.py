from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

import psycopg
import pytest
from django.contrib.auth import get_user_model
from django.db import connection

from grow.curation.rows import WRITE_LOCK_ID
from grow.genre_music.source_gate import SOURCE_LOCK_KEY
from grow.model.criteria.children.genre.Genre import Genre
from grow.model.song.Song import Song
from grow.model.song.SongCurationManager import SongCurationManager
from grow.model.user.UserProfile import UserProfile
from tests.integration.criteria.catalogue.test_catalogue_projection_concurrency import in_connection
from tests.utils.ModelFixtureFactory import ModelFixtureFactory
from tests.utils.song_graph import install_graph_from_parents

pytestmark = [pytest.mark.django_db(transaction=True)]


def test_curation_and_song_assignment_take_locks_in_one_order():
    """Gate, then curation lock, then rows: concurrent genre edits and song assignments never deadlock."""
    factory = ModelFixtureFactory(default_user=None)
    actor = get_user_model().objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    genre = factory.create_genre("Lock order A", wikidata_id="Q900001")
    other = factory.create_genre("Lock order B", wikidata_id="Q900002")
    songs = [
        factory.create_song(
            f"Lock order {i}", genre, musicbrainz_recording_id=f"00000000-0000-4000-8000-00000000000{i}"
        )
        for i in range(6)
    ]
    install_graph_from_parents()
    # The install writes graph nodes with queryset updates: the in-memory genres must reload them.
    genre.refresh_from_db()
    other.refresh_from_db()

    def assign(i: int):
        song = Song.objects.get(pk=songs[i].pk)
        target = other if i % 2 else genre
        return in_connection(lambda: SongCurationManager().assign_genre([song], target, actor))

    def edit(i: int):
        instance = Genre.objects.get(pk=genre.pk)
        return in_connection(lambda: Genre.objects.update_instance(instance, actor=actor, summary=f"s{i}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(assign, i) for i in range(6)] + [pool.submit(edit, i) for i in range(6)]
        for future in futures:
            future.result(timeout=30)


ADMIN_WRITES = {
    "validate_name_conflict_group": lambda genre, actor: Genre.objects.validate_name_conflict_group(
        {genre.uuid: "Lock order renamed"}, actor=actor
    ),
    "exclude_instance": lambda genre, actor: Genre.objects.exclude_instance(genre, "theme", actor=actor),
    "accept_roots": lambda genre, actor: Genre.objects.accept_roots([genre.uuid], actor=actor),
}


@pytest.mark.parametrize("method", ADMIN_WRITES)
def test_genre_admin_write_waits_for_the_gate_without_the_curation_lock(method):
    """A publication holds the gate, then asks for the curation lock: a write waiting for the gate must not hold it."""
    factory = ModelFixtureFactory(default_user=None)
    actor = get_user_model().objects.create_user(username="curator")
    UserProfile.objects.create(user=actor, pseudo="curator")
    genre = factory.create_genre("Lock order A", wikidata_id="Q900001")
    Genre.objects.filter(pk=genre.pk).update(is_unaccepted_root=True)
    genre.refresh_from_db()
    params = connection.settings_dict

    with (
        psycopg.connect(
            host=params["HOST"],
            port=params["PORT"],
            dbname=params["NAME"],
            user=params["USER"],
            password=params["PASSWORD"],
        ) as holder,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        holder.execute("SELECT pg_advisory_xact_lock(%s)", [SOURCE_LOCK_KEY])
        future = pool.submit(in_connection, lambda: ADMIN_WRITES[method](genre, actor))
        try:
            deadline = monotonic() + 4
            while not holder.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE %s = ANY(pg_blocking_pids(pid)) AND NOT granted)",
                [holder.info.backend_pid],
            ).fetchone()[0]:
                assert not future.done(), future.result()
                assert monotonic() < deadline, "the write never waited for the gate"
                sleep(0.01)
            assert holder.execute("SELECT pg_try_advisory_xact_lock(%s)", [WRITE_LOCK_ID]).fetchone()[0]
        finally:
            holder.rollback()
        future.result(timeout=30)
