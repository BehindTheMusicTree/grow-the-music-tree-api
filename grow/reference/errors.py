from dataclasses import dataclass
from typing import Any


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

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ReferenceRefused(ReferenceFailure):
    pass


class EditionConflict(ReferenceFailure):
    def __init__(self, conflicts: list[Conflict]):
        super().__init__("edition_conflict")
        self.conflicts = conflicts


class ReferenceInvalid(ReferenceFailure):
    def __init__(self, problems: list):
        super().__init__("reference_invalid")
        self.problems = problems
