"""Shared prompt compaction and deadline policy for API3 constrained LLM calls."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from .journey_quality_config import _block


def settings() -> Dict[str, Any]:
    raw = _block("api3_prompt_optimization")
    enabled = bool(raw.get("enabled", False))
    timeout_raw = raw.get("timeout_sec") if isinstance(raw.get("timeout_sec"), dict) else {}
    retry_raw = raw.get("retry") if isinstance(raw.get("retry"), dict) else {}
    scheduling_raw = raw.get("scheduling") if isinstance(raw.get("scheduling"), dict) else {}
    drift_guard_raw = (
        raw.get("semantic_drift_guard")
        if isinstance(raw.get("semantic_drift_guard"), dict)
        else {}
    )
    timeout_keys = (
        "sop_preprocess",
        "global_rules",
        "hierarchy_enrich",
        "graph_repair",
        "semantic_routing",
        "canned_content",
        "journey_guidelines",
    )
    required = {
        "compact_json": raw.get("compact_json"),
        "source_clause_index_enabled": raw.get("source_clause_index_enabled"),
        "delta_output_enabled": raw.get("delta_output_enabled"),
        "defect_closure_enabled": raw.get("defect_closure_enabled"),
        "defect_closure_max_nodes": raw.get("defect_closure_max_nodes"),
        "max_source_evidence_chars": raw.get("max_source_evidence_chars"),
        "max_quality_feedback_chars": raw.get("max_quality_feedback_chars"),
        "max_business_desc_chars": raw.get("max_business_desc_chars"),
        "max_business_scenario_chars": raw.get("max_business_scenario_chars"),
        "max_clarification_chars": raw.get("max_clarification_chars"),
        "min_node_evidence_chars": raw.get("min_node_evidence_chars"),
        "max_node_evidence_chars": raw.get("max_node_evidence_chars"),
        "max_retry_failure_reason_chars": raw.get("max_retry_failure_reason_chars"),
        "reuse_by_input_hash": raw.get("reuse_by_input_hash"),
        "specialized_system_prompt": raw.get("specialized_system_prompt"),
        "specialized_system_prompt_text": raw.get("specialized_system_prompt_text"),
        "semantic_drift_guard.internal_tokens": drift_guard_raw.get("internal_tokens"),
        "semantic_drift_guard.business_allow_tokens": drift_guard_raw.get(
            "business_allow_tokens"
        ),
        "generate_journey_guidelines_after_structural_preflight": scheduling_raw.get(
            "generate_journey_guidelines_after_structural_preflight"
        ),
        "rerun_only_defect_owner": scheduling_raw.get("rerun_only_defect_owner"),
        "skip_semantic_routing_when_complete": scheduling_raw.get(
            "skip_semantic_routing_when_complete"
        ),
        "connect_error_max_attempts": retry_raw.get("connect_error_max_attempts"),
        "read_timeout_max_attempts": retry_raw.get("read_timeout_max_attempts"),
        "identical_prompt_retry": retry_raw.get("identical_prompt_retry"),
        **{f"timeout_sec.{key}": timeout_raw.get(key) for key in timeout_keys},
    }
    missing = [key for key, value in required.items() if value in (None, "")]
    if enabled and missing:
        raise ValueError(
            "api3_prompt_optimization enabled but required settings are missing: "
            + ", ".join(missing)
        )
    return {
        "enabled": enabled,
        "compact_json": bool(raw.get("compact_json")),
        "source_clause_index_enabled": bool(raw.get("source_clause_index_enabled")),
        "delta_output_enabled": bool(raw.get("delta_output_enabled")),
        "defect_closure_enabled": bool(raw.get("defect_closure_enabled")),
        "defect_closure_max_nodes": int(raw.get("defect_closure_max_nodes") or 0),
        "max_source_evidence_chars": int(raw.get("max_source_evidence_chars") or 0),
        "max_quality_feedback_chars": int(raw.get("max_quality_feedback_chars") or 0),
        "max_business_desc_chars": int(raw.get("max_business_desc_chars") or 0),
        "max_business_scenario_chars": int(raw.get("max_business_scenario_chars") or 0),
        "max_clarification_chars": int(raw.get("max_clarification_chars") or 0),
        "min_node_evidence_chars": int(raw.get("min_node_evidence_chars") or 0),
        "max_node_evidence_chars": int(raw.get("max_node_evidence_chars") or 0),
        "max_retry_failure_reason_chars": int(
            raw.get("max_retry_failure_reason_chars") or 0
        ),
        "reuse_by_input_hash": bool(raw.get("reuse_by_input_hash")),
        "specialized_system_prompt": bool(raw.get("specialized_system_prompt")),
        "specialized_system_prompt_text": str(raw.get("specialized_system_prompt_text") or ""),
        "semantic_drift_guard": {
            "internal_tokens": tuple(
                str(item).strip()
                for item in (drift_guard_raw.get("internal_tokens") or [])
                if str(item).strip()
            ),
            "business_allow_tokens": tuple(
                str(item).strip()
                for item in (drift_guard_raw.get("business_allow_tokens") or [])
                if str(item).strip()
            ),
        },
        "timeout_sec": {
            key: float(timeout_raw.get(key) or 0) for key in timeout_keys
        },
        "retry": {
            "connect_error_max_attempts": int(retry_raw.get("connect_error_max_attempts") or 0),
            "read_timeout_max_attempts": int(retry_raw.get("read_timeout_max_attempts") or 0),
            "identical_prompt_retry": bool(retry_raw.get("identical_prompt_retry", False)),
        },
        "scheduling": {
            "generate_journey_guidelines_after_structural_preflight": bool(
                scheduling_raw.get("generate_journey_guidelines_after_structural_preflight")
            ),
            "rerun_only_defect_owner": bool(scheduling_raw.get("rerun_only_defect_owner")),
            "skip_semantic_routing_when_complete": bool(
                scheduling_raw.get("skip_semantic_routing_when_complete")
            ),
        },
    }


def compact_json(value: Any) -> str:
    cfg = settings()
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":") if cfg["enabled"] and cfg["compact_json"] else None,
        indent=None if cfg["enabled"] and cfg["compact_json"] else 2,
    )


def clip_configured(value: Any, max_chars: int) -> str:
    text = str(value or "")
    return text[:max_chars] if max_chars > 0 else text


def prompt_hash(prompt: str) -> str:
    return "sha256:" + hashlib.sha256(str(prompt or "").encode("utf-8")).hexdigest()


def constrained_call_context(
    context: Optional[Dict[str, Any]], *, purpose: str, timeout_key: str
) -> Dict[str, Any]:
    """Apply a purpose deadline and forbid identical retries after read timeout."""
    out = dict(context or {})
    out["call_purpose"] = purpose
    cfg = settings()
    if not cfg["enabled"]:
        return out
    out["llm_timeout_sec"] = cfg["timeout_sec"][timeout_key]
    out["llm_connection_retry_count"] = cfg["retry"]["connect_error_max_attempts"] - 1
    out["llm_read_timeout_max_attempts"] = cfg["retry"]["read_timeout_max_attempts"]
    out["llm_identical_prompt_retry"] = cfg["retry"]["identical_prompt_retry"]
    if cfg["reuse_by_input_hash"]:
        cache = None
        if isinstance(context, dict):
            cache = context.setdefault("_api3_llm_response_cache", {})
        out["llm_response_cache"] = cache if isinstance(cache, dict) else {}
        out["llm_reuse_by_input_hash"] = True
    if cfg["specialized_system_prompt"]:
        out.setdefault("llm_system_prompt_override", cfg["specialized_system_prompt_text"])
    out.setdefault(
        "prompt_compaction_actions",
        ["compact_json", "source_clause_index", "defect_closure"],
    )
    return out


def source_clause_index(source_text: str, *, max_chars: Optional[int] = None) -> List[Dict[str, str]]:
    """Split source into stable, auditable clauses without interpreting the domain."""
    cfg = settings()
    limit = max_chars or settings()["max_source_evidence_chars"]
    text = str(source_text or "").strip()
    parts = re.split(r"(?<=[。！？!?；;])\s*|\n+", text)
    out: List[Dict[str, str]] = []
    used = 0
    for raw in parts:
        clause = re.sub(r"\s+", " ", raw).strip()
        if not clause:
            continue
        remaining = limit - used
        if remaining <= 0:
            break
        clause = clause[:remaining]
        digest = hashlib.sha256(clause.encode("utf-8")).hexdigest()[:12]
        out.append({"clause_id": f"src_{digest}", "text": clause})
        used += len(clause)
    return out


def relevant_source_clauses(
    source_text: str,
    *,
    hints: Iterable[str] = (),
    max_chars: Optional[int] = None,
) -> List[Dict[str, str]]:
    cfg = settings()
    if not cfg["enabled"]:
        text = str(source_text or "")
        return source_clause_index(text, max_chars=len(text))
    limit = max_chars or cfg["max_source_evidence_chars"]
    clauses = source_clause_index(source_text, max_chars=len(str(source_text or "")))
    tokens = {
        token.lower()
        for hint in hints
        for token in re.findall(r"[\w\u4e00-\u9fff]{2,}", str(hint or ""))
    }
    if not tokens:
        return clauses
    ranked = []
    for pos, item in enumerate(clauses):
        blob = item["text"].lower()
        score = sum(1 for token in tokens if token in blob)
        ranked.append((score, -pos, item))
    candidates = [item for score, _, item in sorted(ranked, reverse=True) if score > 0]
    if not candidates:
        candidates = clauses
    selected: List[Dict[str, str]] = []
    used = 0
    for item in candidates:
        if used >= limit:
            break
        text = item["text"][: max(0, limit - used)]
        if text:
            selected.append({**item, "text": text})
            used += len(text)
    return selected


def defect_closure(
    nodes: Sequence[Dict[str, Any]],
    defects: Sequence[Any],
    *,
    seed_node_ids: Iterable[str] = (),
) -> List[Dict[str, Any]]:
    """Return defect nodes plus one-hop neighbours, capped by configured budget."""
    cfg = settings()
    if not cfg["enabled"] or not cfg["defect_closure_enabled"]:
        return [dict(node) for node in nodes if isinstance(node, dict)]
    by_id = {
        str(node.get("node_id") or node.get("state_id") or "").strip(): node
        for node in nodes
        if isinstance(node, dict)
    }
    seeds: Set[str] = {str(item).strip() for item in seed_node_ids if str(item).strip()}
    for defect in defects or []:
        if isinstance(defect, dict):
            for key in ("node_id", "state_id", "from_state_id", "to_state_id", "target_state_id"):
                value = str(defect.get(key) or "").strip()
                if value in by_id:
                    seeds.add(value)
        else:
            blob = str(defect or "")
            seeds.update(node_id for node_id in by_id if node_id and node_id in blob)
    if not seeds:
        seeds.update(list(by_id)[:2])
    elif by_id:
        # The entry state is a legal predecessor candidate for an orphan and is
        # required to make an otherwise isolated defect repairable.
        seeds.add(next(iter(by_id)))
    closure = set(seeds)
    for node_id in list(seeds):
        node = by_id.get(node_id) or {}
        parent = str(node.get("parent_node_id") or "").strip()
        if parent in by_id:
            closure.add(parent)
        for edge in node.get("transitions") or []:
            if isinstance(edge, dict):
                target = str(edge.get("target_state_id") or "").strip()
                if target in by_id:
                    closure.add(target)
        for candidate_id, candidate in by_id.items():
            if str(candidate.get("parent_node_id") or "").strip() == node_id:
                closure.add(candidate_id)
            if any(
                isinstance(edge, dict)
                and str(edge.get("target_state_id") or "").strip() == node_id
                for edge in candidate.get("transitions") or []
            ):
                closure.add(candidate_id)
    ordered = [dict(node) for node in nodes if str(node.get("node_id") or node.get("state_id") or "").strip() in closure]
    return ordered[: cfg["defect_closure_max_nodes"]]
