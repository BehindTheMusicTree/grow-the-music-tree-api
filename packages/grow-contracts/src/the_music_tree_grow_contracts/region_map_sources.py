from collections import Counter
from typing import Any

ODBL = "ODbL-1.0"


def region_map_sources_errors(sources: dict[str, Any] | None) -> list[str]:
    """Semantic checks of the optional `sources` block, shared by the version 1 index and the version 2 graph."""
    if sources is None:
        return []
    geography = sources["geography"]
    credits = geography["credits"]
    errors: list[str] = []
    keys = [_sort_key(credit) for credit in credits]
    for key, count in Counter(keys).items():
        if count > 1:
            errors.append(f"sources.geography.credits: duplicate credit {key[1]}")
    if keys != sorted(keys):
        errors.append("sources.geography.credits: not sorted")
    listed_odbl = any(credit["license"] == ODBL for credit in credits)
    if (geography["databaseLicense"] is not None) != listed_odbl:
        errors.append(f"sources.geography.databaseLicense must be {ODBL} iff an {ODBL} credit is listed")
    return errors


def _sort_key(credit: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return (
        credit["license"],
        credit["credit"],
        credit["licenseUrl"] or "",
        credit["sourceUrl"] or "",
        credit["citation"] or "",
    )
