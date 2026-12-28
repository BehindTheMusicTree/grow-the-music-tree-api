# Response revalidation

The mutable map index and genre lexicon use `Cache-Control: no-cache`: HTTP
caches may store them but must revalidate before reuse. A fresh shared-cache
lifetime would delay curator edits, so neither response uses a public max-age
or stale-while-revalidate allowance. Artist trees keep their existing no-store
policy.

The map index validator includes its snapshot checksum and content encoding.
The lexicon validator includes a representation version, snapshot checksum and
genre tree token. Matching validators return 304 before loading a stored payload
or serializing JSON; a new snapshot or any genre or view-weight write invalidates the
validator. Both 200 and 304 carry the same ETag and cache policy. The one-hour
server-side payload TTL is bounded by the versioned cache key and does not
permit serving an older tree version.

Client query freshness is a separate policy. The shared lexicon hook currently
keeps an already loaded lexicon for its query lifetime; applications needing live
curator updates must invalidate that query. HTTP revalidation does not override
a client that makes no request.

## Genre tree

`genres/tree/` uses `Cache-Control: no-cache` too. Its validator includes a
payload format version, the genre tree token and the JSON indent, so a matching
validator returns 304 before the tree is read. The server keeps the rendered
compact body in one entry, replaced in place and served only when its stored
validator equals the requested one; indented renderings are never stored.
Changing the payload's keys, order or the way a value is computed requires a
bump of `GENRE_TREE_PAYLOAD_VERSION` (`grow/view/genre_tree.py`).
