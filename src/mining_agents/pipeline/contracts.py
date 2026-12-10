"""Stable pipeline contracts independent of legacy numeric step names."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class PipelineStage(str, Enum):
    GENERATION = "generation"
    BRANCH_GENERATION = "branch_generation"
    EDGE_GENERATION = "edge_generation"
    CANNED_EXTRACTION = "canned_extraction"
    CANONICALIZATION = "canonicalization"
    ASSEMBLY = "assembly"
    VALIDATION = "validation"
    TRANSLATION = "translation"


@dataclass(frozen=True)
class PipelineDefect:
    code: str
    owner: PipelineStage
    message: str
    severity: str = "blocking"
    artifact: str = ""
    source: str = ""
    source_node_id: str = ""
    expected_target_id: str = ""
    expected_condition: str = ""
    expected_action: str = ""
    evidence: str = ""
    requirement_id: str = ""
    repairability: str = "manual"
    issue_id: str = ""
    category: str = "semantic"
    repair_owner: str = ""
    affected_ids: List[str] = field(default_factory=list)
    allowed_ids: List[str] = field(default_factory=list)
    allowed_source_unit_ids: List[str] = field(default_factory=list)
    allowed_operations: List[str] = field(default_factory=list)
    must_not_change: List[str] = field(default_factory=list)
    problem: str = ""
    expected_fix: str = ""
    acceptance_check: str = ""

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["owner"] = self.owner.value
        return payload


@dataclass(frozen=True)
class Step3RepairRequest:
    """Allowlisted request for one targeted Step8 -> Step3 repair round."""

    base_graph_hash: str
    repair_round: int
    issues: List[Dict[str, Any]] = field(default_factory=list)
    affected_source_sections: List[str] = field(default_factory=list)
    allowed_state_ids: List[str] = field(default_factory=list)
    preserve_state_ids: List[str] = field(default_factory=list)
    invalidate_downstream: List[str] = field(default_factory=list)
    repair_owner: str = "step3_rework"
    status: str = "requested"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReworkDecision:
    required: bool
    restart_stage: Optional[PipelineStage] = None
    restart_step: Optional[int] = None
    reason: str = ""
    defects: List[PipelineDefect] = field(default_factory=list)
    candidates: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "required": self.required,
            "restart_stage": (
                self.restart_stage.value if self.restart_stage is not None else None
            ),
            "restart_step": self.restart_step,
            "reason": self.reason,
            "defects": [item.to_dict() for item in self.defects],
            "candidates": list(self.candidates),
        }
