"""Changesets and the immutable editions they publish.

Published rows are protected by the triggers of migration 0235.
"""

from uuid import uuid7

from django.conf import settings
from django.db import models


class ReferenceContent(models.Model):
    """Content of editions, addressed by its sha256 so that identical editions share it."""

    sha256 = models.CharField(max_length=64, primary_key=True)
    body = models.BinaryField()
    size = models.PositiveBigIntegerField()

    class Meta:
        db_table = "grow_reference_content"


class Changeset(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft"
        PUBLISHED = "published"
        ABANDONED = "abandoned"

    class Origin(models.TextChoices):
        MANUAL = "manual"
        PROPOSAL = "proposal"
        IMPORT = "import"
        REVERT = "revert"

    uuid = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT)
    origin = models.CharField(max_length=16, choices=Origin.choices)
    reverts = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="+")
    base_region_edition = models.ForeignKey("RegionEdition", null=True, on_delete=models.PROTECT, related_name="+")
    base_genre_edition = models.ForeignKey("GenreEdition", null=True, on_delete=models.PROTECT, related_name="+")
    created_on = models.DateTimeField(auto_now_add=True)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "grow_reference_changeset"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(origin="import") | models.Q(author__isnull=False),
                name="reference_changeset_author",
            ),
            models.CheckConstraint(condition=~models.Q(reason=""), name="reference_changeset_reason"),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "published", "abandoned"]),
                name="reference_changeset_status",
            ),
            models.CheckConstraint(
                condition=models.Q(origin__in=["manual", "proposal", "import", "revert"]),
                name="reference_changeset_origin",
            ),
            models.CheckConstraint(
                condition=models.Q(origin="revert", reverts__isnull=False)
                | (~models.Q(origin="revert") & models.Q(reverts__isnull=True)),
                name="reference_changeset_reverts",
            ),
        ]


class Revision(models.Model):
    """One object changed by a changeset. This is the history of reference objects."""

    changeset = models.ForeignKey(Changeset, on_delete=models.CASCADE, related_name="revisions")
    object_type = models.CharField(max_length=64)
    object_id = models.CharField(max_length=255)
    # SQL NULL for a creation.
    before = models.JSONField(null=True)
    after = models.JSONField()

    class Meta:
        db_table = "grow_reference_revision"
        constraints = [
            models.UniqueConstraint(
                fields=["changeset", "object_type", "object_id"], name="reference_revision_unique_object"
            ),
        ]
        indexes = [models.Index(fields=["object_type", "object_id"], name="reference_revision_object")]


class RegionEdition(models.Model):
    number = models.PositiveIntegerField(primary_key=True)
    changeset = models.OneToOneField(Changeset, on_delete=models.PROTECT, related_name="region_edition")
    content = models.ForeignKey(ReferenceContent, on_delete=models.PROTECT, related_name="+")
    rules_version = models.CharField(max_length=64)
    published_on = models.DateTimeField(auto_now_add=True)
    licenses = models.JSONField()

    class Meta:
        db_table = "grow_region_edition"


class GenreEdition(models.Model):
    number = models.PositiveIntegerField(primary_key=True)
    changeset = models.OneToOneField(Changeset, on_delete=models.PROTECT, related_name="genre_edition")
    content = models.ForeignKey(ReferenceContent, on_delete=models.PROTECT, related_name="+")
    region_edition = models.ForeignKey(RegionEdition, on_delete=models.PROTECT, related_name="genre_editions")
    rules_version = models.CharField(max_length=64)
    published_on = models.DateTimeField(auto_now_add=True)
    licenses = models.JSONField()

    class Meta:
        db_table = "grow_genre_edition"


class ReferenceState(models.Model):
    """The current editions. Its single row is also the publication lock."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    current_region = models.ForeignKey(RegionEdition, null=True, on_delete=models.PROTECT, related_name="+")
    current_genre = models.ForeignKey(GenreEdition, null=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "grow_reference_state"
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1), name="reference_state_singleton"),
            models.CheckConstraint(
                condition=models.Q(current_genre__isnull=True) | models.Q(current_region__isnull=False),
                name="reference_state_genre_needs_region",
            ),
        ]


class PlaceRedirect(models.Model):
    """The latest region edition's retirements, with redirect chains already flattened."""

    old_id = models.CharField(max_length=255, primary_key=True)
    place_id = models.CharField(max_length=255, null=True)
    reason = models.TextField()

    class Meta:
        db_table = "grow_reference_place_redirect"


class ReferenceOwnership(models.Model):
    """Who writes a domain: the pipeline imports, or grow's own changesets. Never both."""

    class Domain(models.TextChoices):
        PLACES = "places"
        GENRES = "genres"
        TAGS = "tags"

    class Owner(models.TextChoices):
        PIPELINE = "pipeline"
        GROW = "grow"

    domain = models.CharField(max_length=16, primary_key=True, choices=Domain.choices)
    owner = models.CharField(max_length=16, choices=Owner.choices)

    class Meta:
        db_table = "grow_reference_ownership"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(domain__in=["places", "genres", "tags"]), name="reference_ownership_domain"
            ),
            models.CheckConstraint(
                condition=models.Q(owner__in=["pipeline", "grow"]), name="reference_ownership_owner"
            ),
        ]
