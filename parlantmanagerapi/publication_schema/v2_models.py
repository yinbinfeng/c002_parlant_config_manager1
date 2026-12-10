"""Contracts shared by API3 publication projection and validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Tuple


@dataclass(frozen=True)
class PublicationDefect:
    code: str
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "path": self.path, "message": self.message}

    def __str__(self) -> str:
        return f"[{self.code}] {self.path}: {self.message}"


class PublicationSchemaConflictError(ValueError):
    """Raised when old and new aliases coexist in the same source object."""


class PublicationSchemaError(ValueError):
    def __init__(self, defects: list[PublicationDefect]):
        self.defects = list(defects)
        summary = "; ".join(str(defect) for defect in self.defects[:12])
        super().__init__(summary or "API3 publication schema validation failed")


@dataclass(frozen=True)
class PublicationInvariantSnapshot:
    structure: Any
    agent_id: str
    variable_ids: Tuple[str, ...]
    variable_scopes: Tuple[Tuple[str, str], ...]
    canned_response_ids: Tuple[str, ...]
    guideline_ids: Tuple[str, ...]
    guideline_modes: Tuple[Tuple[str, str, str], ...]
    journey_type: str
    state_ids: Tuple[str, ...]
    state_types: Tuple[Tuple[str, str], ...]
    terminal_states: Tuple[Tuple[str, bool], ...]
    transitions: Tuple[Tuple[str, str], ...]
    guideline_canned_references: Tuple[Tuple[str, str], ...]
    guideline_node_references: Tuple[Tuple[str, str], ...]
    canned_guideline_references: Tuple[Tuple[str, str], ...]
    runtime_placeholders: Tuple[Tuple[str, str], ...]
