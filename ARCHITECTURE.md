# Architecture

This is a from-scratch walkthrough of how the pieces fit together — the domain model, the two kit dependencies, and a full request lifecycle. `AGENTS.md` is the agent operational doc (commands, gotchas, conventions); `README.md` is the setup/API-consumer doc (env vars, routes, features). This file is for understanding the system's shape, not for either of those jobs — where a detail already lives correctly in one of them, this file links to it instead of restating it.

## System summary

`grow` is a Django/DRF service backing the genre/tag/tree domain for `grow-the-music-tree-frontend`. It serves one canonical reference dataset whose rows have no owner (`user IS NULL`); `user = <id>` is reserved for a user's personal variations. `User` rows exist only for Google accounts that have signed in (keyed by their Google `sub`); the pipeline API key is a row-less service principal. There is no custom user model.

## Dependency architecture

Two internal packages sit underneath `grow`. They are vendored in this repo's uv workspace under `packages/` and listed in `pyproject.toml` as workspace sources:

- **`the-music-tree-genre-kit`** (`packages/genre-kit`) — a **direct** dependency. Provides the shared `Track` MTI parent model, `AbstractCriteria`/`AbstractCriteriaManager`, and `TrackMixin`. Song import lives in `grow/track/bulk_import/`, not in the kit.
- **`the-music-tree-api-kit`** (`packages/api-kit`) — a **direct** dependency too, and genre-kit depends on it. Provides `BaseModel`/`BaseManager` (the `.save()` pipeline every model ultimately runs through), `AppModelViewSet` (the real CRUD/pagination/filtering scaffolding `GrowModelViewSet` sits on), the FK/serializer field types (`PrivateForeignKey`, `PrivateOneToOneField`, `PrivateUuidField`, `AppCharField`), the exception handler, and middleware (`CamelToSnakeMiddleware`, `HostValidationMiddleware`).

## Directory layout

| Path | Purpose |
|---|---|
| `grow/model/` | Domain models, one subpackage per model, Django-file-per-class style (`Model.py`, `ModelManager.py`, `Fields.py`). |
| `grow/view/permission/` | Custom DRF permission classes (`AuthenticatedForWritesReturn401`). |
| `grow/view/viewset/` | Per-model viewsets plus the `GrowModelViewSet` base. |
| `grow/serializer/model/<model>/{input,output}/` | Per-model serializers. |
| `grow/filtering/` | django-filter `FilterSet` subclasses and custom filter field classes. |
| `grow/authentication/` | `ApiKeyAuthentication.py` — the single-key auth backend. |
| `grow/migrations/` | Django migrations. The history up to the baseline is squashed into `0001_baseline_core` (artists, albums, criteria, which the genre-kit migrations need) and `0002_baseline_catalogue` (everything else, plus the frozen SQL and seed rows in `_baseline_*`). `grow/management/commands/migrate.py` refuses a database holding only part of the replaced history. |

Known cleanup item, not fixed here: `grow/serializer/model/uploaded_track/`, `grow/filtering/set/uploaded_track/`, and `grow/view/viewset/model/uploaded_track/` still exist as empty directories (only stale `.pyc` cache remnants inside, no `.py` source) — leftover from the `UploadedTrack` model's removal. Safe to `git clean`/delete; not part of live structure.

## Domain model: the Criteria tree

This is the least obvious part of the system and worth understanding before touching anything genre/tag-related.

`Criteria` is the one real table. `Genre` and `Tag` (`grow/model/criteria/children/genre/Genre.py`, `.../tag/Tag.py`) are `proxy=True` subclasses of `Criteria` — not separate tables — distinguished only by a fixed `CriteriaType` that each one's overridden `save()` forces onto every row it creates (`CriteriaTypePks.GENRE` / `CriteriaTypePks.TAG`). A `Criteria` row's "type" is data, not schema.

`Criteria.type` distinguishes genres from tags. Tags still use the self-referential `Criteria` tree. Genre placement comes only from the published reference graph (`grow/genre_graph/parents.py`); on genre rows the shared `parent` stays null and `root` points to the row itself. Songs attach to a graph node through their genre membership.

## Track model

Single concrete track type: `Song(KitTrack)` (`grow/model/song/Song.py`, table `grow_song`; formerly `Recording`, earlier `YoutubeTrack`), MTI onto the kit's `Track` via `track = PrivateOneToOneField(KitTrack, on_delete=models.CASCADE, parent_link=True, ...)`. `settings.TRACK_MODEL = "grow.Song"` points directly at the concrete child — see `AGENTS.md`'s Architecture section for why (no downcasting/`resolve_concrete` needed since there's only one child).

## Auth & permission layering

Full chain for a single authenticated request:

1. **`ApiKeyAuthentication`** (`grow/authentication/ApiKeyAuthentication.py`) — reads `X-API-Key`, a check against two static settings values (constant-time comparison, no hashing/rotation): `PIPELINE_API_KEY` → row-less `PipelineUser` with the `pipeline` role; `CURATION_API_KEY` → the `curation-bot` `User` (seeded with its profile by migration `0123`, so history has an actor) with the `curator` role, accepted on the curation entries endpoints only. Anything else → unauthenticated. `GoogleIdTokenAuthentication` resolves a bearer ID token to the `User` keyed by its `sub` (created on first sign-in), with the `admin` role for `ADMIN_GOOGLE_SUB` and `viewer` otherwise.
2. **`GrowModelViewSet`** (`grow/view/viewset/GrowModelViewSet.py`) sets `permission_classes = [IsAdminOrReadOnly]` and overrides api-kit's `get_owner` to return `None`:
   - `IsAdminOrReadOnly` — allows anonymous `SAFE_METHODS`; writes need the `admin` role on `request.auth` (401 without credentials, 403 otherwise). It is also `DEFAULT_PERMISSION_CLASSES`.
   - `get_owner` → `None` scopes every query and every created row to canonical data (`user IS NULL`), whoever the caller is.
3. Every concrete viewset inherits `GrowModelViewSet` directly, with no per-viewset override — this permission composition applies uniformly across the whole API surface.

Identity (`request.user`, `request.auth`) decides what a caller may do; `get_owner` alone decides which rows it sees.

## Request lifecycle, traced through Genre

`Genre` (proxy of `Criteria`) → `GenreManager` (`grow/model/criteria/children/genre/GenreManager.py`, extends `CriteriaManager`, filters `type_id=CriteriaTypePks.GENRE`) → serializers in `grow/serializer/model/criteria/` — there are no genre-specific serializer files; Genre reuses the shared `Criteria*Serializer` family (`CriteriaDetailedSerializer`, `CriteriaSimpleSerializer`, `CriteriaPostSerializer`, `CriteriaPutSerializer`) → `CriteriaViewSet` (`grow/view/viewset/model/criteria/CriteriaViewSet.py`) wires `model_class`/`filterset_class`/all four serializer classes and implements `create`/`destroy`/`list`/`retrieve`/`update` → `GenreViewSet` (`grow/view/viewset/model/criteria/children/genre/GenreViewSet.py`) subclasses `HistoryActionMixin` + `CriteriaViewSet`, adding `POST tree/import`, `POST {id}/exclude`, `GET name-conflicts`, `POST name-conflicts/validate`, `GET unaccepted-roots` and `POST unaccepted-roots/accept` (canonical roots the pipeline flagged as not yet accepted; accepting unflags and locks them) → `grow/urls.py` registers it: `router.register(r"genres", GenreViewSet, basename="genre")`.

One thing this trace surfaces that's easy to miss: `AppModelViewSet` (api-kit) defaults **every** action (`list`/`create`/`retrieve`/`update`/`destroy`) to `MethodNotAllowed`. A concrete viewset gets nothing for free — `CriteriaViewSet` has to explicitly implement each one it wants to expose. If a new viewset silently 405s on an action you expected to work, this is why.

`CriteriaDetailedSerializer` (`grow/serializer/model/criteria/output/detailed.py`) is a good example of the composition style used throughout: it nests `CriteriaMinimumSerializer` (parent/root/children), and `CriteriaAscendantSerializer` for ascendants. It returns a track count without embedding the tracks or descendants.

## Settings model

Swappable-model settings — exactly these four, identical in `grow/settings.py` and `tests/settings.py`:

```python
CRITERIA_MODEL = "grow.Criteria"
TRACK_MODEL = "grow.Song"
ARTIST_MODEL = "grow.Artist"
ALBUM_MODEL = "grow.Album"
```

There's no `TAG_MODEL`/`GENRE_MODEL` — Tag/Genre are proxy models of `Criteria` (see above).

`tests/settings.py` is independently maintained, not inherited from `grow/settings.py` (see `AGENTS.md` for the general warning about this). Concrete divergences: a fixed test database (the host and port come from the testcontainers fixture) instead of `DATABASE_URL`, no CORS/Host-validation/CamelCase middleware, hardcoded dummy secrets (`SECRET_KEY`, `PIPELINE_API_KEY`, `CURATION_API_KEY`), and no `GIT_COMMIT` build arg.

## Exception handling

See `AGENTS.md`'s Architecture section for the full behavior (JSON-forcing under pytest, unlogged fallthrough to a generic 500) — wired identically in both settings modules via `REST_FRAMEWORK["EXCEPTION_HANDLER"] = "the_music_tree_api_kit.view.error.exception_handler.custom_exception_handler"`.

## Web processes

Gunicorn workers fork from a preloaded master (`scripts/gunicorn_conf.py`), so code run at import time must open no connection and start no thread.

## Migrations

Migrations are a release phase, not part of container startup. `.github/workflows/build-and-deploy.yml` runs `scripts/deploy-migrate.py` as a single one-off container from the exact image digest being deployed, under the host's pipeline lock: it drains running imports, then runs `manage.py migrate`, before triggering Coolify (`run-coolify-oneshot`, 110-minute timeout). The script waits up to 30 minutes for a busy lock, taken off the drain's budget; after that the deploy is deferred and starts `retry-deferred-deploy.yml`, which retries it. `scripts/start-server.sh` only runs `migrate --check` and fails fast if the schema is behind, so a slow migration can no longer eat Coolify's healthcheck window and roll the deploy back.

Consequences for migration authors:

- The schema changes before the new code takes traffic, so every migration must stay compatible with the code still running (expand first, contract in a later release).
- A non-atomic migration (`atomic = False`, e.g. `CREATE INDEX CONCURRENTLY`) can be killed partway, so every step must be idempotent (`IF [NOT] EXISTS`; wrap `AddField` in `SeparateDatabaseAndState` when needed, as `0075` does).

## Testing & CI

Pytest config (`pyproject.toml`): `DJANGO_SETTINGS_MODULE = "tests.settings"`, `--cov-fail-under=85`. CI (`.github/workflows/ci.yml`) runs `lint / check` (pre-commit: ruff and mypy), `api-schema` and `pytest / check` (PostgreSQL, includes the migration check), aggregated with `coverage` by `Tests success`.
