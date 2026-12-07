from datetime import datetime
from typing import Any

from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from grow.model.curation.CurationExport import CurationExport

CURATION_EXPORTED_ON = "curation_exported_on"


def load_curation_export(value: Any) -> CurationExport:
    """The curation export a graph import was built from, which must be one grow served (and still keeps): a
    replayed older Gold names an older export, so edits made since stay pending."""
    if value is None:
        raise ValidationError({CURATION_EXPORTED_ON: "Required: the curation export this graph was built from"})
    try:
        exported_on = serializers.DateTimeField().run_validation(value)
    except ValidationError as e:
        raise ValidationError({CURATION_EXPORTED_ON: e.detail}) from e
    export = CurationExport.objects.filter(exported_on=exported_on).first()
    if export is None:
        raise ValidationError(
            {CURATION_EXPORTED_ON: "Unknown curation export: never served by grow, or purged after 30 days"}
        )
    return export


def parse_curation_exported_on(value: Any) -> datetime:
    return load_curation_export(value).exported_on
