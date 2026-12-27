import os
import subprocess
import uuid

import psycopg
import pytest
from django.db import connection
from psycopg import sql

from grow.model.artist.Artist import Artist


@pytest.mark.django_db(transaction=True)
def test_custom_archive_restores_generated_artist_columns(tmp_path):
    artist = Artist.objects.create(name="Björk")
    artist.aliases.create(name="ÉCOLE")
    settings = connection.settings_dict
    env = os.environ.copy()
    env.update(
        PGHOST=settings["HOST"],
        PGPORT=str(settings["PORT"]),
        PGUSER=settings["USER"],
        PGPASSWORD=settings["PASSWORD"],
    )
    source = settings["NAME"]
    destination = "grow_restore_" + uuid.uuid4().hex
    archive = tmp_path / "backup.dump"
    admin = psycopg.connect(
        dbname=source,
        host=settings["HOST"],
        port=settings["PORT"],
        user=settings["USER"],
        password=settings["PASSWORD"],
        autocommit=True,
    )
    try:
        admin.execute(sql.SQL("CREATE DATABASE {} ").format(sql.Identifier(destination)))
        subprocess.run(["pg_dump", "-Fc", "-f", str(archive), source], env=env, check=True, capture_output=True)
        subprocess.run(
            ["pg_restore", "--exit-on-error", "--no-owner", "--no-privileges", "-d", destination, str(archive)],
            env=env,
            check=True,
            capture_output=True,
        )
        with psycopg.connect(
            dbname=destination,
            host=settings["HOST"],
            port=settings["PORT"],
            user=settings["USER"],
            password=settings["PASSWORD"],
        ) as restored:
            assert restored.execute("SELECT name, folded_name FROM grow_artist WHERE name = 'Björk'").fetchall() == [
                ("Björk", "bjork")
            ]
            assert restored.execute("SELECT name, folded_name FROM grow_artist_alias").fetchall() == [
                ("ÉCOLE", "ecole")
            ]
            assert (
                restored.execute(
                    "SELECT count(*) FROM pg_index WHERE indexrelid IN "
                    "(SELECT oid FROM pg_class WHERE relname IN ('grow_artist_folded_name_trgm', 'grow_artist_alias_folded_name_trgm')) "
                    "AND indisvalid"
                ).fetchone()[0]
                == 2
            )
    finally:
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(destination)))
        admin.close()
