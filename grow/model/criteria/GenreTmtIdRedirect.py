from django.db import models


class GenreTmtIdRedirect(models.Model):
    """A released `tmtId` that resolves to the genre that absorbed its former holder. An id is on exactly one `Criteria`
    row or in exactly one redirect, never both."""

    tmt_id = models.CharField(primary_key=True, max_length=16)
    genre = models.ForeignKey("grow.Criteria", on_delete=models.PROTECT, related_name="tmt_id_redirects")

    class Meta:
        db_table = "grow_genre_tmt_id_redirect"
