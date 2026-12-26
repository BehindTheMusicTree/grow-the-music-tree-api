"""Publish changesets as complete, immutable region and genre editions.

Lock order, see `grow.genre_music.source_gate.lock_catalogue_sources`: the changeset row, the catalogue source gate
when a touched domain needs it, then the `ReferenceState` row.
"""

import gzip
from collections.abc import Mapping
from dataclasses import dataclass

from django.db import connection, transaction

from grow.genre_music.source_gate import lock_catalogue_sources
from grow.reference import content, domains
from grow.reference.content import load_content
from grow.reference.domains import Domain, EditionKind, Problem, Reference, Touched
from grow.reference.errors import Conflict, EditionConflict, ReferenceInvalid, ReferenceRefused
from grow.reference.models import (
    Changeset,
    GenreEdition,
    ReferenceContent,
    ReferenceOwnership,
    ReferenceState,
    RegionEdition,
    Revision,
)

__all__ = [
    "Conflict",
    "Preview",
    "PublishedEditions",
    "ReferenceOwnership",
    "create_changeset",
    "load_content",
    "preview",
    "publish",
    "revert",
]


@dataclass(frozen=True)
class PublishedEditions:
    """Numbers of the editions a publication created, `None` for a kind it left unchanged."""

    region: int | None
    genre: int | None


@dataclass(frozen=True)
class Preview:
    conflicts: list[Conflict]
    problems: list[Problem]
    touched: Touched
    songs_touched: int
    region_changes: bool
    genre_changes: bool


@dataclass(frozen=True)
class _Prepared:
    conflicts: list[Conflict]
    problems: list[Problem]
    touched: Touched
    domains: list[Domain]
    kinds: frozenset[EditionKind]
    before: Reference
    after: Reference


def _domain_of(object_type: str) -> Domain:
    for domain in domains.DOMAINS:
        if object_type in domain.object_types:
            return domain
    raise ReferenceRefused("unknown_object_type")


def _domains_of(object_types) -> list[Domain]:
    by_name = {domain.name: domain for domain in map(_domain_of, sorted(object_types))}
    return list(by_name.values())


def _current(state: ReferenceState) -> Reference:
    return Reference(
        region=load_content(state.current_region) if state.current_region else None,
        genre=load_content(state.current_genre) if state.current_genre else None,
    )


def _value(reference: Reference, object_type: str, object_id: str) -> dict | None:
    edition = reference.region if _domain_of(object_type).kind is EditionKind.REGION else reference.genre
    return (edition or {}).get(object_type, {}).get(object_id)


def _same(first: dict | None, second: dict | None) -> bool:
    # `==` alone would treat `True` and `1` as the same value.
    return content.canonical_bytes(first) == content.canonical_bytes(second)


def create_changeset(
    *,
    author,
    reason: str,
    changes: Mapping[tuple[str, str], dict],
    origin: str = Changeset.Origin.MANUAL,
) -> Changeset:
    """Record a draft: `changes` maps `(object_type, object_id)` to the new value. `revert` drafts reverts."""
    if not changes:
        raise ReferenceRefused("empty_changeset")
    if origin == Changeset.Origin.REVERT or not reason:
        raise ReferenceRefused("invalid_value")
    content.check_text(reason)
    max_id_length = Revision._meta.get_field("object_id").max_length
    for (object_type, object_id), after in changes.items():
        _domain_of(object_type)
        if not 0 < len(object_id) <= max_id_length:
            raise ReferenceRefused("invalid_value")
        content.check_text(object_id)
        content.check_value(after)
    with transaction.atomic():
        state = ReferenceState.objects.get(pk=1)
        current = _current(state)
        revisions = []
        for (object_type, object_id), after in changes.items():
            before = _value(current, object_type, object_id)
            if _same(before, after):
                raise ReferenceRefused("empty_changeset")
            revisions.append(Revision(object_type=object_type, object_id=object_id, before=before, after=after))
        return _save_draft(state, revisions, author=author, reason=reason, origin=origin)


def _save_draft(state: ReferenceState, revisions: list[Revision], **fields) -> Changeset:
    changeset = Changeset.objects.create(
        base_region_edition_id=state.current_region_id, base_genre_edition_id=state.current_genre_id, **fields
    )
    for revision in revisions:
        revision.changeset = changeset
    Revision.objects.bulk_create(revisions)
    return changeset


def _owner(domain: str) -> str:
    return ReferenceOwnership.objects.get(domain=domain).owner


def _apply(current: Mapping | None, revisions: list[Revision]) -> dict:
    result = {object_type: dict(objects) for object_type, objects in (current or {}).items()}
    for revision in revisions:
        result.setdefault(revision.object_type, {})[revision.object_id] = revision.after
    return result


def _prepare(changeset: Changeset, state: ReferenceState) -> _Prepared:
    """Decide what publishing `changeset` on `state` would do. Writes nothing."""
    revisions = list(changeset.revisions.order_by("object_type", "object_id"))
    touched_domains = _domains_of({revision.object_type for revision in revisions})
    is_import = changeset.origin == Changeset.Origin.IMPORT
    required = ReferenceOwnership.Owner.PIPELINE if is_import else ReferenceOwnership.Owner.GROW
    if any(_owner(domain.name) != required for domain in touched_domains):
        raise ReferenceRefused("domain_not_owned")

    kinds = {domain.kind for domain in touched_domains}
    current_ids = {EditionKind.REGION: state.current_region_id, EditionKind.GENRE: state.current_genre_id}
    # Only an import creates the first edition of a kind.
    if not is_import and any(current_ids[kind] is None for kind in kinds):
        raise ReferenceRefused("reference_not_seeded")
    # Genres follow the regions only once grow owns them: a stale bootstrap edition must not block region changes.
    if (
        EditionKind.REGION in kinds
        and state.current_genre_id is not None
        and _owner(ReferenceOwnership.Domain.GENRES) == ReferenceOwnership.Owner.GROW
    ):
        kinds.add(EditionKind.GENRE)
    if EditionKind.GENRE in kinds and EditionKind.REGION not in kinds and state.current_region_id is None:
        raise ReferenceRefused("region_edition_missing")

    before = _current(state)
    conflicts = []
    for revision in revisions:
        current = _value(before, revision.object_type, revision.object_id)
        if not _same(revision.before, current):
            conflicts.append(
                Conflict(revision.object_type, revision.object_id, revision.before, current, revision.after)
            )

    after = before
    problems: list[Problem] = []
    if not conflicts:
        by_kind: dict[EditionKind, list[Revision]] = {kind: [] for kind in EditionKind}
        for revision in revisions:
            by_kind[_domain_of(revision.object_type).kind].append(revision)
        after = Reference(
            region=_apply(before.region, by_kind[EditionKind.REGION]) if EditionKind.REGION in kinds else before.region,
            genre=_apply(before.genre, by_kind[EditionKind.GENRE]) if EditionKind.GENRE in kinds else before.genre,
        )
        for domain in domains.DOMAINS:
            if domain.kind in kinds:
                problems.extend(domain.validate(after))

    return _Prepared(
        conflicts=conflicts,
        problems=problems,
        touched=frozenset((revision.object_type, revision.object_id) for revision in revisions),
        domains=touched_domains,
        kinds=frozenset(kinds),
        before=before,
        after=after,
    )


def preview(changeset: Changeset) -> Preview:
    with transaction.atomic():
        changeset = Changeset.objects.get(pk=changeset.pk)
        if changeset.status != Changeset.Status.DRAFT:
            raise ReferenceRefused("changeset_not_draft")
        prepared = _prepare(changeset, ReferenceState.objects.get(pk=1))
        songs_touched = 0
        if not prepared.conflicts:
            songs_touched = sum(
                domain.count_songs(prepared.before, prepared.after, prepared.touched) for domain in prepared.domains
            )
    return Preview(
        conflicts=prepared.conflicts,
        problems=prepared.problems,
        touched=prepared.touched,
        songs_touched=songs_touched,
        region_changes=EditionKind.REGION in prepared.kinds,
        genre_changes=EditionKind.GENRE in prepared.kinds,
    )


def _store(value: Mapping) -> ReferenceContent:
    raw = content.canonical_bytes(value)
    sha256 = content.digest(raw)
    stored = ReferenceContent.objects.filter(sha256=sha256).defer("body").first()
    if stored:
        return stored
    return ReferenceContent.objects.create(sha256=sha256, body=gzip.compress(raw, mtime=0), size=len(raw))


def publish(changeset: Changeset, *, actor) -> PublishedEditions:
    """Publish a draft in one transaction, or raise without writing anything."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SHOW transaction_isolation")
            # Rows re-read after waiting for a lock must show the publication that held it.
            if cursor.fetchone()[0] != "read committed":
                raise ValueError("Reference publication requires READ COMMITTED isolation")
        changeset = Changeset.objects.select_for_update().get(pk=changeset.pk)
        if changeset.status != Changeset.Status.DRAFT:
            raise ReferenceRefused("changeset_not_draft")
        object_types = changeset.revisions.values_list("object_type", flat=True).distinct()
        if any(domain.needs_catalogue_gate for domain in _domains_of(object_types)):
            lock_catalogue_sources()
        state = ReferenceState.objects.select_for_update().get(pk=1)
        prepared = _prepare(changeset, state)
        if prepared.conflicts:
            raise EditionConflict(prepared.conflicts)
        if prepared.problems:
            raise ReferenceInvalid(prepared.problems)

        region = genre = None
        if EditionKind.REGION in prepared.kinds:
            region = RegionEdition.objects.create(
                number=(state.current_region_id or 0) + 1,
                changeset=changeset,
                content=_store(prepared.after.region),
                rules_version=domains.RULES_VERSIONS[EditionKind.REGION],
            )
            state.current_region = region
        if EditionKind.GENRE in prepared.kinds:
            genre = GenreEdition.objects.create(
                number=(state.current_genre_id or 0) + 1,
                changeset=changeset,
                content=_store(prepared.after.genre),
                region_edition_id=state.current_region_id,
                rules_version=domains.RULES_VERSIONS[EditionKind.GENRE],
            )
            state.current_genre = genre
        for domain in prepared.domains:
            domain.project(prepared.before, prepared.after, prepared.touched)
        state.save(update_fields=["current_region", "current_genre"])
        changeset.status = Changeset.Status.PUBLISHED
        changeset.published_by = actor
        changeset.save(update_fields=["status", "published_by"])
    return PublishedEditions(region=region and region.number, genre=genre and genre.number)


def revert(changeset: Changeset, *, actor) -> Changeset:
    """Draft the inverse of a published changeset. A published ID is never removed: a creation gets retired."""
    with transaction.atomic():
        changeset = Changeset.objects.get(pk=changeset.pk)
        if changeset.status != Changeset.Status.PUBLISHED:
            raise ReferenceRefused("changeset_not_published")
        if changeset.origin == Changeset.Origin.IMPORT:
            raise ReferenceRefused("import_not_revertible")
        revisions = []
        for revision in changeset.revisions.order_by("object_type", "object_id"):
            after = revision.before
            if after is None:
                after = {**revision.after, "status": "retired", "replacedBy": None}
            if _same(revision.after, after):
                continue
            revisions.append(
                Revision(
                    object_type=revision.object_type,
                    object_id=revision.object_id,
                    before=revision.after,
                    after=after,
                )
            )
        if not revisions:
            raise ReferenceRefused("empty_changeset")
        return _save_draft(
            ReferenceState.objects.get(pk=1),
            revisions,
            author=actor,
            reason=f"Revert: {changeset.reason}",
            origin=Changeset.Origin.REVERT,
            reverts=changeset,
        )
