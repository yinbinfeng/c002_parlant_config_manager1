"""Describe the assembled main Journey without changing activation or execution."""

from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any, Mapping

from json_repair import repair_json

from .sop_requirement_manifest import validate_candidate_grounding


_NUMBERING_RE = re.compile(r"^(?:\[?节点\s*\d+\]?|\d+(?:\.\d+)*[.、．]?)[：:\s]*")
_PARENS_RE = re.compile(r"[（(][^）)]*[）)]")
_INPUT_LABEL_RE = re.compile(r"^(?:Procedure|SOP|流程)\s*[\\/:：-]*\s*", re.IGNORECASE)
_INTERNAL_RE = re.compile(
    r"\bStep\s*\d+\b|主\s*SOP|语义骨架|业务确认续跑|API\s*注入|"
    r"Procedure|node_id|target_state_id|section_path|\[节点|节点\s*\d|跳转|→|->",
    re.IGNORECASE,
)
_SOURCE_TITLE_RE = re.compile(r"^\s*#?\s*(.{2,50}?)\s*(?:SOP|主流程)(?:\b|始于|：|:|$)", re.IGNORECASE)
_CUSTOMER_QUOTE_RE = re.compile(r"[”\"]\s*[；;]\s*[“\"]")
_SECTION_NUMBER_RE = re.compile(r"(?:^|[，。；;\s])\d+(?:\.\d+)+[.、．]?")


def _state_label(state: Mapping[str, Any]) -> str:
    label = str(state.get("state_name") or state.get("name") or "").strip()
    return _PARENS_RE.sub("", _NUMBERING_RE.sub("", label)).strip(" ：:，,。.;；")


def _safe_topic(value: str, *, excluded: set[str] | None = None) -> str:
    for part in re.split(r"[。；;\n]", str(value or "").strip()):
        text = _INPUT_LABEL_RE.sub("", part).strip("# ：:，,。.;；")
        text = re.sub(r"(?:主流程|处理流程|SOP)$", "", text, flags=re.IGNORECASE).strip()
        if text and text not in (excluded or set()) and len(text) <= 35 and not _INTERNAL_RE.search(text) and not re.match(r"^\d+(?:\.\d+)*[.、．\s]", text):
            return text
    return ""


def _source_topic(source_text: str) -> str:
    for line in source_text.splitlines()[:8]:
        match = _SOURCE_TITLE_RE.match(line)
        if match:
            topic = _safe_topic(match.group(1))
            if topic:
                return topic
    return ""


def _source_business_request(source_text: str) -> str:
    for match in re.finditer(r"(?:办理|处理)([^，。；;\n]{2,30}?)业务", source_text):
        subject = match.group(1).strip(" ：:、，,的")
        if subject and not _INTERNAL_RE.search(subject) and not re.search(r"流程|节点|话术|Agent", subject, re.IGNORECASE):
            return subject
    return ""


def _representative_states(journey: Mapping[str, Any]) -> list[dict[str, Any]]:
    states = [state for state in journey.get("sop_states") or [] if isinstance(state, Mapping)]
    if not states:
        return []
    levels = [int(state.get("level")) for state in states if str(state.get("level") or "").isdigit()]
    top_level = min(levels) if levels else None
    selected: list[Mapping[str, Any]] = []
    for state in states:
        level = state.get("level")
        if state.get("is_end_state") is True or top_level is None or str(level) == str(top_level):
            selected.append(state)
    rows = []
    for state in selected[:35]:
        label = _state_label(state)
        if label:
            rows.append({
                "id": str(state.get("state_id") or ""),
                "name": label,
                "level": state.get("level"),
                "terminal": state.get("is_end_state") is True,
            })
    return rows


def _fallback_description(
    journey: Mapping[str, Any], *, source_text: str, business_context: str,
    business_label: str, primary_language: str,
) -> str:
    states = _representative_states(journey)
    if not states:
        return ""
    all_states = [state for state in journey.get("sop_states") or [] if isinstance(state, Mapping)]
    levels = [int(state["level"]) for state in all_states if str(state.get("level") or "").isdigit()]
    top_level = min(levels) if levels else None
    branch_names = {
        _state_label(state) for state in all_states
        if top_level is not None and str(state.get("level") or "").isdigit()
        and int(state["level"]) > top_level
    }
    topic = (
        _safe_topic(business_context, excluded=branch_names) or _source_topic(source_text)
        or _source_business_request(source_text) or _safe_topic(business_label, excluded=branch_names)
    )
    stages = []
    for state in states:
        label = state["name"]
        if state["terminal"] or not label or _INTERNAL_RE.search(label) or re.match(r"^(?:非|未|否认|只有|要求)", label) or re.search(r"结束|收尾|终止", label):
            continue
        if label not in stages:
            stages.append(label)
    stages = stages[:4]
    if not stages:
        return ""
    if primary_language.lower().startswith("en"):
        return f"This journey handles {topic or 'the stated business request'} through {', '.join(stages)} and closes according to the result."
    if topic:
        return f"本流程处理{topic}相关业务，涵盖{'、'.join(stages)}，并根据处理结果完成后续安排。"
    return f"本流程涵盖{'、'.join(stages)}，并根据处理结果完成后续安排。"


def _valid_description(
    description: str, *, journey: Mapping[str, Any], source_text: str,
    business_context: str, business_label: str,
) -> bool:
    text = str(description or "").strip()
    if not 25 <= len(text) <= 400 or _INTERNAL_RE.search(text) or _CUSTOMER_QUOTE_RE.search(text) or _SECTION_NUMBER_RE.search(text):
        return False
    if re.search(r"流转至(?:否认|非|未|只有)|涵盖(?:非|未|否认)", text):
        return False
    grounded = validate_candidate_grounding(
        [("journey.description", text)],
        source_text=source_text,
        approved_grounding_text="\n".join([
            business_context, business_label,
            *(state["name"] for state in _representative_states(journey)),
        ]),
    )
    return not grounded["blockers"]


async def generate_main_journey_description(
    journey: Mapping[str, Any], *, source_text: str = "", business_context: str = "",
    business_label: str = "", primary_language: str = "zh-CN", llm_agent: Any = None,
    diagnostics: dict[str, str] | None = None,
) -> str:
    """Ask for a business summary, then reject ungrounded or structural leakage."""
    fallback = _fallback_description(
        journey, source_text=source_text, business_context=business_context,
        business_label=business_label, primary_language=primary_language,
    )
    if diagnostics is not None:
        diagnostics["method"] = "fallback"
        diagnostics["reason"] = "model_unavailable" if llm_agent is None else "source_missing"
    if llm_agent is None or not source_text.strip():
        return fallback
    prompt = (
        "请只返回 JSON：{\"description\":\"...\"}。根据原始 SOP、业务信息和已定稿 Journey 图，"
        "写一段精炼的 Journey 总体业务描述，说明服务目的、主要处理阶段和可能的处理结果，尽量控制在 180 字左右。"
        "不要逐项罗列节点，不要复制客户原话、内部标题、编号或路由箭头；"
        "不要增加 SOP 未说明的事实。分支条件不是总体业务主题，中间分支终点不是总体结果。"
        "只生成 description，不改图、触发条件或变量。"
        f"\n输出语言：{primary_language}"
        f"\n业务信息：{business_context[:300]}\n行业信息：{business_label[:200]}"
        f"\n定稿图摘要：{json.dumps(_representative_states(journey), ensure_ascii=False)}"
        f"\n原始 SOP：{source_text[:12000]}"
    )
    try:
        response = await llm_agent.call_llm(
            prompt, context={
                "task": "main_journey_business_description",
                "primary_language": primary_language,
                "llm_system_prompt_override": "你只负责根据提供的业务证据撰写 Journey 总体描述。只输出指定 JSON，不添加其他字段。",
                "llm_timeout_sec": 120,
                "llm_connection_retry_count": 0,
            }
        )
        parsed = repair_json(str(response or "").strip(), return_objects=True)
        candidate = str(parsed.get("description") or "").strip() if isinstance(parsed, dict) else ""
        if _valid_description(
            candidate, journey=journey, source_text=source_text,
            business_context=business_context, business_label=business_label,
        ):
            if diagnostics is not None:
                diagnostics["method"] = "model"
                diagnostics["reason"] = "accepted"
            return candidate
        if diagnostics is not None:
            diagnostics["reason"] = "model_description_rejected"
    except Exception as exc:
        if diagnostics is not None:
            diagnostics["reason"] = f"model_error:{type(exc).__name__}"
    return fallback


def apply_main_journey_description(journey: Mapping[str, Any], *, description: str) -> dict[str, Any]:
    """Return a copy with only the two synchronized description fields changed."""
    result = deepcopy(dict(journey))
    if not description.strip():
        return result
    result["sop_description"] = description.strip()
    if isinstance(result.get("parlant_journey"), dict):
        result["parlant_journey"]["description"] = description.strip()
    old, new = deepcopy(dict(journey)), deepcopy(result)
    for item in (old, new):
        item.pop("sop_description", None)
        if isinstance(item.get("parlant_journey"), dict):
            item["parlant_journey"].pop("description", None)
    if old != new:
        raise ValueError("main Journey description update changed unrelated fields")
    return result
