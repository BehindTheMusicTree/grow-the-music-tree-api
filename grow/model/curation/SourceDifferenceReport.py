from django.db import models


class SourceDifferenceReport(models.Model):
    """The last report of the differences between the sources and the reference for one object type.

    A missing row means no report was ever received, unlike a report with a count of zero."""

    object_type = models.CharField(max_length=64, primary_key=True)
    reported_on = models.DateTimeField()
    count = models.PositiveIntegerField()

    class Meta:
        db_table = "grow_source_difference_report"
