from enum import StrEnum


class SubgenreScope(StrEnum):
    GLOBAL = "global"
    REGIONAL = "regional"
    ALL = "all"


def parse_subgenres(value, coverage, tree_name):
    from rest_framework.exceptions import ValidationError
    from the_music_tree_genre_kit.criteria.selection.coverage import CriteriaCoverage

    if coverage == CriteriaCoverage.ONLY:
        if value is not None:
            raise ValidationError({"subgenres": "Subgenre scope requires inclusive coverage."})
        return None
    try:
        scope = (
            SubgenreScope(value)
            if value is not None
            else (SubgenreScope.GLOBAL if tree_name == "global" else SubgenreScope.ALL)
        )
    except ValueError:
        raise ValidationError({"subgenres": "Invalid subgenre scope."}) from None
    if tree_name == "regional" and scope != SubgenreScope.ALL:
        raise ValidationError({"subgenres": "Regional genres require the all scope."})
    return scope
