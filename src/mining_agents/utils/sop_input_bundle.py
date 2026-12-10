"""API3 confirmed/evidence SOP contract and conservative shadow reconciliation."""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from typing import Any, Dict, List, Sequence

from .sop_document_parser import SopDocument, parse_sop_document, refresh_sop_document_metadata
from .sop_requirement_manifest import reconcile_sop_sources


SOP_INPUT_BUNDLE_VERSION = "1.0"


def _sha256(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def build_clarification_facts(
    questions: Sequence[Dict[str, Any]] | None,
) -> List[Dict[str, Any]]:
    """Convert already-confirmed Q&A to immutable, traceable facts."""

    facts: List[Dict[str, Any]] = []
    for index, item in enumerate(questions or [], start=1):
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        raw = f"{question}\n{answer}"
        facts.append(
            {
                "fact_id": f"clarification_{index:03d}",
                "question": question,
                "answer": answer,
                "confirmed": True,
                "source_sha256": _sha256(raw),
                "applies_to_source_unit_ids": [],
                "resolves_issue_ids": [],
            }
        )
    return facts


def exclude_clarifications_conflicting_with_source_routes(
    questions: Sequence[Dict[str, Any]],
    source_nodes: Sequence[Dict[str, Any]],
) -> tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Do not let a suggested answer silently fork an explicit source route."""
    explicit_conditions: List[str] = []
    for node in source_nodes:
        if not isinstance(node, dict):
            continue
        for edge in node.get("transitions") or []:
            if not isinstance(edge, dict):
                continue
            if str(edge.get("source") or "") not in {
                "sop_explicit_reference",
                "source_explicit_reference",
            }:
                continue
            condition = re.split(r"[（(]", str(edge.get("condition") or ""), maxsplit=1)[0]
            condition = re.sub(
                r"^(?:若|如果|当)?\s*(?:客户|用户|商家|商户|接听人|对方)"
                r"(?:回复|回答|表示|反馈|选择|确认)?",
                "",
                condition,
            ).strip(" ，,。:：")
            if len(condition) >= 4 and condition not in explicit_conditions:
                explicit_conditions.append(condition)

    kept: List[Dict[str, Any]] = []
    suppressed: List[Dict[str, str]] = []
    alternate_route = re.compile(
        r"(?:若|如果|当).{1,120}(?:继续|进入|转入|跳转).{0,80}[；;]"
        r"\s*(?:否则|不然)"
    )
    for raw in questions or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        question = str(item.get("question") or "")
        answer = str(item.get("answer") or "")
        matched = next(
            (condition for condition in explicit_conditions if condition in question),
            "",
        )
        if matched and alternate_route.search(answer):
            suppressed.append({"question": question, "source_condition": matched})
            continue
        kept.append(item)
    return kept, suppressed


def _document_ir(document: SopDocument) -> Dict[str, Any]:
    refresh_sop_document_metadata(document)
    return {
        "source_format": document.source_format,
        "parse_mode": document.parse_mode,
        "primary_layout": document.primary_layout,
        "features": dict(document.features or {}),
        "segments": [dict(item) for item in document.segments],
        "source_units": [dict(item) for item in document.source_units],
        "nodes": deepcopy([item for item in document.nodes if isinstance(item, dict)]),
        "node_count": len(document.nodes or []),
        "source_sha256": _sha256(document.procedure_text),
    }


def _reconcile_inline_topology(
    confirmed_document: SopDocument,
    evidence_document: SopDocument,
    content_reconciliation: Dict[str, Any],
) -> Dict[str, Any]:
    evidence_flow = (evidence_document.parse_diagnostics or {}).get("inline_flow_ir")
    if not isinstance(evidence_flow, dict):
        return {
            "checked": False,
            "reason": "evidence_has_no_explicit_inline_flow_edges",
            "required_edge_count": 0,
            "preserved_edge_count": 0,
            "missing_edges": [],
        }
    explicit_edges = [
        edge
        for edge in (evidence_flow.get("explicit_edges") or [])
        if isinstance(edge, dict)
    ]
    if not explicit_edges:
        return {
            "checked": False,
            "reason": "evidence_has_no_explicit_inline_flow_edges",
            "required_edge_count": 0,
            "preserved_edge_count": 0,
            "missing_edges": [],
        }

    evidence_to_confirmed = {
        str(item.get("evidence_source_unit_id") or ""): str(
            (item.get("confirmed_source_unit_ids") or [""])[0]
        )
        for item in (content_reconciliation.get("mappings") or [])
        if isinstance(item, dict) and item.get("confirmed_source_unit_ids")
    }
    confirmed_unit_to_node: Dict[str, str] = {}
    for index, node in enumerate(confirmed_document.nodes or [], start=1):
        if not isinstance(node, dict):
            continue
        node_id = str(node.get("node_id") or node.get("state_id") or "")
        source_ids = [str(value) for value in (node.get("source_unit_ids") or [])]
        if not source_ids and confirmed_document.source_format == "step1_markdown":
            source_ids = [f"confirmed_{index:03d}"]
        for source_id in source_ids:
            confirmed_unit_to_node[source_id] = node_id
    confirmed_edges = {
        (
            str(node.get("node_id") or node.get("state_id") or ""),
            str(
                edge.get("target_state_id")
                or edge.get("target_node_id")
                or edge.get("to")
                or ""
            ),
        )
        for node in (confirmed_document.nodes or [])
        if isinstance(node, dict)
        for edge in (node.get("transitions") or [])
        if isinstance(edge, dict)
    }
    missing_edges: List[Dict[str, str]] = []
    preserved = 0
    for edge in explicit_edges:
        source_unit = str(edge.get("from_source_unit_id") or "")
        target_unit = str(edge.get("to_source_unit_id") or "")
        confirmed_source = evidence_to_confirmed.get(source_unit, "")
        confirmed_target = evidence_to_confirmed.get(target_unit, "")
        node_edge = (
            confirmed_unit_to_node.get(confirmed_source, ""),
            confirmed_unit_to_node.get(confirmed_target, ""),
        )
        if all(node_edge) and node_edge in confirmed_edges:
            preserved += 1
        else:
            missing_edges.append(
                {
                    "from_source_unit_id": source_unit,
                    "to_source_unit_id": target_unit,
                }
            )
    return {
        "checked": True,
        "required_edge_count": len(explicit_edges),
        "preserved_edge_count": preserved,
        "missing_edges": missing_edges,
        "passed": not missing_edges,
    }


def build_sop_input_bundle(
    confirmed_text: str,
    evidence_text: str,
    questions: Sequence[Dict[str, Any]] | None = None,
    *,
    confirmed_document: SopDocument | None = None,
    evidence_document: SopDocument | None = None,
) -> Dict[str, Any]:
    """Build the versioned input contract used by API3 shadow validation."""

    confirmed_document = confirmed_document or parse_sop_document(confirmed_text)
    evidence_document = evidence_document or parse_sop_document(evidence_text)
    confirmed_ir = _document_ir(confirmed_document)
    evidence_ir = _document_ir(evidence_document)
    reconciliation = reconcile_sop_sources(
        confirmed_ir["source_units"], evidence_ir["source_units"]
    )
    reconciliation["topology"] = _reconcile_inline_topology(
        confirmed_document,
        evidence_document,
        reconciliation,
    )
    return {
        "schema_version": SOP_INPUT_BUNDLE_VERSION,
        "authority": {
            "confirmed_sop": "generation_authority",
            "evidence_sop": "coverage_and_topology_evidence",
            "clarification_facts": "confirmed_gap_filling_without_explicit_route_override",
        },
        "confirmed_ir": confirmed_ir,
        "evidence_ir": evidence_ir,
        "clarification_facts": build_clarification_facts(questions),
        "reconciliation": reconciliation,
        "shadow_mode": True,
    }
