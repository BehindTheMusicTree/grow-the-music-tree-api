from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class ReferenceCode(StrEnum):
    UNKNOWN_OBJECT_TYPE = "unknown_object_type"
    INVALID_VALUE = "invalid_value"
    EMPTY_CHANGESET = "empty_changeset"
    UNKNOWN_BASE_EDITION = "unknown_base_edition"
    REFERENCE_INVALID = "reference_invalid"
    CHANGESET_NOT_DRAFT = "changeset_not_draft"
    CHANGESET_NOT_PUBLISHED = "changeset_not_published"
    CHANGESET_CHANGED = "changeset_changed"
    IMPORT_NOT_REVERTIBLE = "import_not_revertible"
    IMPORT_NOT_EDITABLE = "import_not_editable"
    DOMAIN_NOT_OWNED = "domain_not_owned"
    REFERENCE_NOT_SEEDED = "reference_not_seeded"
    REGION_EDITION_MISSING = "region_edition_missing"
    EDITION_CONFLICT = "edition_conflict"


@dataclass(frozen=True)
class Conflict:
    """An object changed since the changeset read it."""

    object_type: str
    object_id: str
    base: dict[str, Any] | None
    current: dict[str, Any] | None
    proposed: dict[str, Any]


class ReferenceFailure(Exception):
    """A refused operation on the reference, identified by a stable `code`."""

    def __init__(self, code: ReferenceCode, message: str | None = None):
        super().__init__(code)
        self.code = code
        self.message = message


class ReferenceRefused(ReferenceFailure):
    pass


class EditionConflict(ReferenceFailure):
    def __init__(self, conflicts: list[Conflict]):
        super().__init__(ReferenceCode.EDITION_CONFLICT)
        self.conflicts = conflicts


class ReferenceInvalid(ReferenceFailure):
    def __init__(self, problems: list):
        super().__init__(ReferenceCode.REFERENCE_INVALID)
        self.problems = problems
