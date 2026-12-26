from django.db import models


class SourceDifference(models.Model):
    """One difference of the last report, see the `source_differences` contract. Reports are replaced, never kept.

    Uniqueness is checked by the contract, not by an index: `source_value` is unbounded."""

    report = models.ForeignKey("grow.SourceDifferenceReport", on_delete=models.CASCADE, related_name="differences")
    object_id = models.CharField(max_length=255)
    object_label = models.TextField(null=True)
    object_kind = models.TextField(null=True)
    field = models.CharField(max_length=64)
    source = models.CharField(max_length=64)
    source_value = models.TextField(null=True)
    suggested_value = models.TextField(null=True)
    reference_value = models.TextField(null=True)
    value_label = models.TextField(null=True)

    class Meta:
        db_table = "grow_source_difference"
