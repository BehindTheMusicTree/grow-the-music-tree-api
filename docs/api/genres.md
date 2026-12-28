# Genres

## Overview

Manage genre hierarchies and trees.

## Base Path

`/v1/genres/`

Authentication: `X-API-Key` header (single static key, `PIPELINE_API_KEY`). grow-api is a
single-tenant service — this is the canonical reference dataset, not scoped per user.

## Reference graph

`PUT {base}graph/` (pipeline or admin) takes `graph`, `mapping` and `expectedRevision`. A `null` mapping
keeps the identity's existing binding; otherwise it adopts the ownerless genre whose `wikidata_id` equals the
identity (never by label), or creates a genre. Several genres sharing that `wikidata_id`, or one already bound
to another identity, answer 400 and change nothing. Publication sets every bound genre's `wikidata_id` to its
graph identity, a Wikidata QID or a `LOCAL:` key.

A stale `expectedRevision` answers 409, except when the body's graph and retirements equal those of the current revision (a retry of the import that produced it, whatever its `expectedRevision`): that retry answers with the current revisions and writes nothing. Restores and initial imports (`expectedRevision: null`) never take this path.

The import answers 400 and writes nothing while a genre, excluded ones included, would be left without a node in the graph (its `graph_node_id` unset and not bound by the graph). The check runs before the retry path above, so such a retry is refused too. The response lists those genres, up to a fixed number, with the rest counted.

`POST {base}` answers 405: genres are created through curation (below), never directly.

## Creating a genre through curation

Admin only. No `Genre`, history entry or tree version is written: the next graph import creates the genre.

- `POST /v1/curation/genres/` with `{"name", "parent"}`, `parent` being the uuid of a global genre of the reference
  graph, not excluded. It writes a `genre_additions` entry and a `classification` edge and answers 201
  `{itemId, name, parent}`. It answers 400 on `name` (blank, over 256 characters, already used by a genre, a tag or a
  pending declaration), on `parent` (including a placement the edge rules refuse, such as a third scene child) or on an
  unknown field.
- `DELETE /v1/curation/genres/{itemId}/` cancels the declaration: 204, 404 when none is pending, 409 `{detail}` when
  the genre is already imported, another curation rule names it, or an export not applied yet holds it.

Both answer 503 while curation is busy.

Curation entry responses (`curation/{list}/entries/`, and `results` of `curation/rules/`) carry
`pendingGenreCreation`: true for a `genre_additions` genre, not an overview, that no import has created yet. It does
not promise the cancellation succeeds: the two other 409 causes above still apply.

## Endpoints

#### List

`GET {base}`

#### Retrieve

`GET {base}{id}/`

#### Update

`PUT {base}{id}/`

#### Make root

`PUT {base}{id}/` with `parent: null` (admin only)

Records a `global_roots` entry for a global genre known to curation and removes its curated global `classification` asserts (overview memberships stay). The genre is locked, `isUnacceptedRoot` is cleared, and a `parent_changed` history entry (`newValue` null) is recorded. An actual change is refused for regional, excluded or pop-side genres. Repeating the effective placement is a no-op.

A non-null `parent` removes the `global_roots` entry and replaces the curated global classification parent, prohibiting other published global classification parents. In both cases the published tree and classification fields remain unchanged until the next graph import. `parent` is still accepted as input but is no longer returned in genre responses or accepted as a genre list filter.

#### Delete

`DELETE {base}{id}/`

#### Tree

`GET {base}tree/`

Returns the published reference genre graph. It takes no parameters.

#### History

`GET {base}{id}/history/`

Public. The genre's modification log, newest first:

```json
[
  {
    "uuid": "…",
    "action": "parent_changed",
    "actorPseudo": "Gardener",
    "oldValue": null,
    "newValue": "Electronic",
    "createdOn": "2026-09-30T12:00:00Z"
  }
]
```

`action` is one of `created`, `parent_changed`, `renamed`, `side_changed`, `excluded`,
`genre_changed`, `updated`, `deleted`, `name_conflict_resolved`, `root_accepted` (the shared
`HistoryAction` enum: genres never record `genre_changed`, but clients should accept every value).
`updated` with `newValue` `adopted into curation as <itemId>` marks, in older entries, an app-created genre
adopted as a curation node. `side_changed` carries `core`/`pop` in `oldValue`/`newValue`. `actorPseudo` is the admin's public pseudo, or `null`
when the pipeline import made the change. No email is ever exposed. Pseudos are set server-side
with `manage.py set_user_pseudo <email> <pseudo>`.
