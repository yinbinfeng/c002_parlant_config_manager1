"""API3 discovery of SOP-grounded scenario variables."""

from __future__ import annotations

from typing import Any, Sequence

from json_repair import repair_json

from .scenario_variable_contract import (
    build_scenario_variable_candidates,
    source_slot_markers,
)
from .sop_document_parser import parse_sop_document


def _source_chunks(text: str, limit: int = 5000) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in (text or "").splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit and current:
            chunks.append(current)
            current = ""
        current += line
    if current:
        chunks.append(current)
    return chunks or ([text] if text else [])


def _prompt(scenario: str, source: str) -> str:
    return (
        "你只负责从以下 SOP 原文识别 Agent 执行时需要的动态业务字段，输出 JSON 对象 "
        '{"variables":[{"name":"english_snake_case","description":"...",'
        '"source_evidence":"SOP 中连续的原文短句","source_marker":"",'
        '"source_span":"","source_literal":"","binding_hint":"原文中使用该值的词组",'
        '"value_source":"pre_call_input|system_lookup",'
        '"used_by":["journey_chat_state|guideline_action|guideline_condition|canned_response_template"],'
        '"required":false}]}。只输出 JSON。没有合适字段时输出 {"variables":[]}。\n'
        "只提取对话开始前由任务、绑定脚本或已建立的呼入会话提供的字段。客户在对话中表达的意图、预算、偏好、选择、留资、同意以及通话中查询/办理结果不建变量。"
        "字段必须有实际用途和原文证据；Journey transition condition 不绑定变量；仅记录问题分类、即时对话分支、重试次数或一般工单内容不建变量。"
        "SOP 对外播报中的明确动态字面值必须提取：{XXX}、XXX公司、机构/公司名、工号、金额、日期、年份、缴费期限、费率、额度、期数等。其余固定知识才不建变量。"
        "多个【XX】必须分别给出只包含一个槽位的 source_span。不要将 JSON 对象或流程字段名当成槽位。"
        "同一对花括号内以斜杠分隔的择一播报值是一个完整槽位；source_marker 必须保留整个花括号，不能拆成两项或写成 {}。"
        f"场景：{scenario}。outbound 是 AI 主动外呼，inbound 是客户主动来电。\n"
        f"SOP 原文：\n{source}"
    )


def candidate_to_public(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("id") or ""),
        "description": str(item.get("description") or ""),
        "sourceEvidence": str(item.get("source_evidence") or ""),
        "sourceNodeId": str(item.get("source_node_id") or ""),
        "sourceMarker": str(item.get("source_marker") or ""),
        "sourceSpan": str(item.get("source_span") or ""),
        "sourceLiteral": str(item.get("source_literal") or ""),
        "bindingHint": str(item.get("binding_hint") or ""),
        "valueSource": str(item.get("value_source") or ""),
        "usedBy": list(item.get("used_by") or []),
        "required": bool(item.get("required", False)),
        "reviewRequired": bool(
            item.get("review_required") or item.get("source_literal") or not item.get("source_marker")
        ),
    }


def candidate_from_public(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id"),
        "name": item.get("id"),
        "description": item.get("description"),
        "source_evidence": item.get("sourceEvidence"),
        "source_node_id": item.get("sourceNodeId"),
        "source_marker": item.get("sourceMarker"),
        "source_span": item.get("sourceSpan"),
        "source_literal": item.get("sourceLiteral"),
        "binding_hint": item.get("bindingHint"),
        "value_source": item.get("valueSource"),
        "used_by": item.get("usedBy") or [],
        "required": bool(item.get("required")),
    }


def _normalize_model_candidate(item: dict[str, Any]) -> dict[str, Any]:
    candidate = dict(item)
    evidence = str(candidate.get("source_evidence") or "")
    markers = source_slot_markers(evidence)
    marker = str(candidate.get("source_marker") or "")
    if marker not in markers:
        marker = markers[0] if len(markers) == 1 else ""
    candidate["source_marker"] = marker
    literal = str(candidate.get("source_literal") or "")
    span = str(candidate.get("source_span") or "")
    hint = str(candidate.get("binding_hint") or "")
    if marker or (literal and (literal == span or literal in hint)):
        candidate["source_literal"] = ""
    if not marker:
        candidate["source_span"] = ""
    return candidate


async def identify_scenario_variable_candidates(
    *, sop_text: str, scenario: str, llm_agent: Any,
    questions: Sequence[Any] = (),
) -> dict[str, Any]:
    document = parse_sop_document(sop_text)
    planned: list[dict[str, Any]] = []
    issues: list[str] = []
    chunks = _source_chunks(document.procedure_text)
    completed = 0
    for index, chunk in enumerate(chunks, start=1):
        if llm_agent is None:
            issues.append(f"variable_preflight_llm_unavailable:chunk_{index}")
            continue
        try:
            raw = await llm_agent.call_llm(
                _prompt(scenario, chunk),
                {"ui_mode": True, "task": "api3_scenario_variable_discovery"},
            )
            parsed = repair_json(str(raw or ""), return_objects=True)
            if not isinstance(parsed, dict) or not isinstance(parsed.get("variables"), list):
                raise ValueError("variable preflight response lacks variables array")
            planned.extend(
                _normalize_model_candidate(item)
                for item in parsed["variables"] if isinstance(item, dict)
            )
            completed += 1
        except Exception as exc:
            issues.append(f"variable_preflight_llm_failed:chunk_{index}:{type(exc).__name__}")
    candidates, validation_issues = build_scenario_variable_candidates(
        sop_text=sop_text,
        scenario=scenario,
        planned_variables=planned,
        nodes=document.nodes,
        questions=questions,
        confirmed_literals=False,
        pre_dialogue_only=True,
    )
    issues.extend(validation_issues)
    if completed == len(chunks) and not validation_issues:
        status = "complete"
    elif completed or candidates:
        status = "partial"
    else:
        status = "failed"
    return {
        "status": status,
        "candidates": [candidate_to_public(item) for item in candidates],
        "issues": list(dict.fromkeys(issues)),
    }
