from rest_framework import serializers

from the_music_tree_genre_kit.criteria.CriteriaSide import CriteriaSide


class CriteriaSideSerializerMixin:
    """
    Resolves `side` and `wikidata_id` for a serializer whose `Meta.model` is the shared base `Criteria`
    table rather than the concrete `Genre` MTI subtype -- both only exist as columns
    on `Genre` (see `AbstractGenreCriteria`), reached from a base `Criteria` instance via
    the reverse `genre` one-to-one accessor that convention requires concrete `Genre`
    models to declare (`criteria_ptr = ... related_name="genre"`).

    Safe for non-genre criteria (e.g. `Tag`): Django's `RelatedObjectDoesNotExist`
    subclasses both `Genre.DoesNotExist` and `AttributeError`, so
    `getattr(obj, "genre", None)` returns `None` rather than raising.
    """

    side = serializers.SerializerMethodField()
    # DRF's `SerializerMetaclass` only picks up declared fields from a base class via
    # `base._declared_fields` (see `rest_framework.serializers.SerializerMetaclass`),
    # not via plain MRO attribute lookup -- since this mixin isn't itself a `Serializer`
    # subclass, it has to publish `_declared_fields` by hand for `side` to be picked up
    # by consumers that mix it in via ordinary multiple inheritance.
    wikidata_id = serializers.SerializerMethodField()
    _declared_fields = {"side": side, "wikidata_id": wikidata_id}

    def get_side(self, obj) -> CriteriaSide | None:
        genre = getattr(obj, "genre", None)
        return CriteriaSide(genre.side) if genre and genre.side else None

    def get_wikidata_id(self, obj) -> str | None:
        genre = getattr(obj, "genre", None)
        return genre.wikidata_id if genre else None
