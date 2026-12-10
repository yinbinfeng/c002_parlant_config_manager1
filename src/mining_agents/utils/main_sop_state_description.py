"""Deterministic context descriptions for main Journey states."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence, Tuple

from .sentence_shape import META_SOURCE_ANNOTATION_RE
from .text_ngram import containment, text_ngrams


_SPACE_RE = re.compile(r"\s+")
_CHUNK_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
_SCRIPT_RE = re.compile(r"(固定话术|统一话术|参考话术|标准话术|逐字|话术\s*[:：]|[“”「」『』])")
_ROUTING_ONLY_RE = re.compile(
    r"^(?:若|如果|当|否则|客户|用户).{0,100}(?:进入|流转至|转入|跳转至|结束流程|转人工)"
)
_GENERATED_PREFIX_RE = re.compile(
    r"^(?:作为主流程起始环节|进入上下文：|As the first state|Entry context:|メインフローの開始状態|流入コンテキスト：)"
)
_GENERATED_DETAIL_RE = re.compile(
    r"(?:补充要点：|Additional context:|補足事項：)(?P<detail>.+)$"
)


def resolve_main_state_description_policy(cfg: Dict[str, Any] | None) -> Dict[str, Any]:
    block = (cfg or {}).get("main_state_description_policy") or {}
    if not isinstance(block, dict):
        block = {}
    return {
        "enabled": bool(block.get("enabled", True)),
        "require_for_new_tasks": bool(block.get("require_for_new_tasks", True)),
        "max_description_chars": max(120, int(block.get("max_description_chars") or 400)),
        "max_entry_conditions": max(1, int(block.get("max_entry_conditions") or 3)),
        "max_detail_fragments": max(0, int(block.get("max_detail_fragments") or 3)),
        "preserve_existing": bool(block.get("preserve_existing", True)),
        "duplicate_threshold": min(
            1.0, max(0.5, float(block.get("duplicate_threshold") or 0.9))
        ),
    }


def _normalize(text: Any) -> str:
    return _SPACE_RE.sub(" ", str(text or "")).strip()


def _compact(text: Any) -> str:
    return re.sub(r"[^一-鿿぀-ヿ0-9A-Za-z]+", "", str(text or "")).lower()


def _chunks(text: Any) -> List[str]:
    value = _normalize(text)
    if not value:
        return []
    return [_normalize(match.group(0)).strip(" ；;") for match in _CHUNK_RE.finditer(value)]


def _overlap(left: str, right: str) -> float:
    left_grams = text_ngrams(left)
    right_grams = text_ngrams(right)
    if not left_grams or not right_grams:
        return 0.0
    return max(containment(left_grams, right_grams), containment(right_grams, left_grams))


def _detail_fragments(
    *,
    existing_description: str,
    node_key_info: str,
    instruction: str,
    max_fragments: int,
) -> List[str]:
    if max_fragments <= 0:
        return []
    candidates: List[str] = []
    for source in (existing_description, node_key_info):
        for chunk in _chunks(source):
            core = chunk.rstrip("。！？!?；;").strip()
            if len(core) < 6:
                continue
            if META_SOURCE_ANNOTATION_RE.search(core) or _SCRIPT_RE.search(core):
                continue
            if _ROUTING_ONLY_RE.search(core):
                continue
            if _compact(core) in _compact(instruction) or _overlap(core, instruction) >= 0.72:
                continue
            if any(_overlap(core, item) >= 0.82 for item in candidates):
                continue
            candidates.append(core)
            if len(candidates) >= max_fragments:
                return candidates
    return candidates


def _existing_detail_source(existing_description: str) -> str:
    if not _GENERATED_PREFIX_RE.search(existing_description):
        return existing_description
    match = _GENERATED_DETAIL_RE.search(existing_description)
    return _normalize(match.group("detail")) if match else ""


def _incoming_edges(states: Sequence[Dict[str, Any]]) -> Dict[str, List[Tuple[str, str]]]:
    by_target: Dict[str, List[Tuple[str, str]]] = {}
    for state in states:
        source_name = _normalize(state.get("state_name") or state.get("state_id"))
        for transition in state.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            target = _normalize(
                transition.get("target_state_id")
                or transition.get("target")
                or transition.get("to")
            )
            condition = _normalize(transition.get("condition"))
            if not target or not condition:
                continue
            edge = (source_name, condition.rstrip("。！？!?；;"))
            if edge not in by_target.setdefault(target, []):
                by_target[target].append(edge)
    return by_target


def _entry_segment(
    *,
    state_name: str,
    incoming: Sequence[Tuple[str, str]],
    is_first: bool,
    language: str,
    max_conditions: int,
    max_chars: int,
) -> str:
    lang = str(language or "zh-CN").lower()
    if is_first or not incoming:
        if lang.startswith("en"):
            return f'As the first state in the main flow, this state is responsible for "{state_name}".'
        if lang.startswith("ja"):
            return f"メインフローの開始状態として、この状態は「{state_name}」を担当します。"
        if lang.startswith("ko"):
            return f'메인 흐름의 시작 상태로서, 이 상태는 "{state_name}"를 담당합니다.'
        return f"作为主流程起始环节，本节点负责「{state_name}」。"

    usable = [edge for edge in incoming if len(edge[1]) <= 140][:max_conditions]
    if not usable:
        if lang.startswith("en"):
            return "Entry context: this state is reached after an observable upstream condition is met."
        if lang.startswith("ja"):
            return "流入コンテキスト：上流の観測可能な条件が成立した後、この状態に入ります。"
        if lang.startswith("ko"):
            return "진입 맥락: 상위 관측 가능 조건이 충족된 후 이 상태로 진입합니다."
        return "进入上下文：上游可观测条件成立后进入本节点。"

    if lang.startswith("en"):
        parts: List[str] = []
        for source, condition in usable:
            part = f'"{condition}" after "{source}"'
            candidate = (
                "Entry context: this state is reached when any of the following is observed: "
                + "; ".join(parts + [part])
                + "."
            )
            if len(candidate) <= max_chars:
                parts.append(part)
        if not parts:
            return "Entry context: this state is reached after an observable upstream condition is met."
        details = "; ".join(parts)
        return f"Entry context: this state is reached when any of the following is observed: {details}."
    if lang.startswith("ja"):
        parts = []
        for source, condition in usable:
            part = f"「{source}」で「{condition}」"
            candidate = (
                "流入コンテキスト：次のいずれかが観測された後、この状態に入ります："
                + "、".join(parts + [part])
                + "。"
            )
            if len(candidate) <= max_chars:
                parts.append(part)
        if not parts:
            return "流入コンテキスト：上流の観測可能な条件が成立した後、この状態に入ります。"
        details = "、".join(parts)
        return f"流入コンテキスト：次のいずれかが観測された後、この状態に入ります：{details}。"
    if lang.startswith("ko"):
        parts = []
        for source, condition in usable:
            part = f'상위 "{source}"에서 "{condition}"'
            candidate = (
                "진입 맥락: 다음 중 하나가 관측되면 이 상태로 진입합니다: "
                + "; ".join(parts + [part])
                + "."
            )
            if len(candidate) <= max_chars:
                parts.append(part)
        if not parts:
            return "진입 맥락: 상위 관측 가능 조건이 충족된 후 이 상태로 진입합니다."
        details = "; ".join(parts)
        return f"진입 맥락: 다음 중 하나가 관측되면 이 상태로 진입합니다: {details}."
    parts = []
    for source, condition in usable:
        part = f"上游「{source}」出现“{condition}”"
        candidate = (
            "进入上下文：满足任一上游条件时进入本节点，包括"
            + "、".join(parts + [part])
            + "。"
        )
        if len(candidate) <= max_chars:
            parts.append(part)
    if not parts:
        return "进入上下文：上游可观测条件成立后进入本节点。"
    details = "、".join(parts)
    return f"进入上下文：满足任一上游条件时进入本节点，包括{details}。"


def _responsibility_segment(state_name: str, instruction: str, language: str) -> str:
    lang = str(language or "zh-CN").lower()
    if lang.startswith("en"):
        return f'Current responsibility: handle "{state_name}" and complete its business objective.'
    if lang.startswith("ja"):
        return f"現在の責務：「{state_name}」を処理し、この状態の業務目標を完了します。"
    if lang.startswith("ko"):
        return f'현재 책임: "{state_name}"를 처리하고 이 상태의 업무 목표를 완료합니다.'
    return f"当前职责：处理「{state_name}」，完成本节点业务目标。"


def _detail_segment(details: Sequence[str], language: str) -> str:
    if not details:
        return ""
    joined = "；".join(detail.rstrip("。！？!?；;") for detail in details if detail)
    if not joined:
        return ""
    lang = str(language or "zh-CN").lower()
    if lang.startswith("en"):
        return f"Additional context: {joined}."
    if lang.startswith("ja"):
        return f"補足事項：{joined}。"
    if lang.startswith("ko"):
        return f"보충 사항: {joined}."
    return f"补充要点：{joined}。"


def _join_with_limit(segments: Sequence[str], max_chars: int) -> str:
    selected: List[str] = []
    for segment in segments:
        value = _normalize(segment)
        if not value:
            continue
        candidate = " ".join(selected + [value]).strip()
        if len(candidate) <= max_chars:
            selected.append(value)
    return " ".join(selected).strip()


def build_main_state_descriptions(
    journey: Dict[str, Any],
    *,
    policy: Dict[str, Any] | None = None,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], List[str]]:
    """Fill state descriptions without changing instructions or inventing business facts."""
    if not isinstance(journey, dict):
        return journey, []
    cfg = policy or resolve_main_state_description_policy({})
    if not cfg.get("enabled", True):
        return journey, []

    out = json.loads(json.dumps(journey, ensure_ascii=False))
    states = [state for state in (out.get("sop_states") or []) if isinstance(state, dict)]
    incoming_by_id = _incoming_edges(states)
    patches: List[str] = []
    max_chars = int(cfg.get("max_description_chars") or 400)

    for index, state in enumerate(states):
        sid = _normalize(state.get("state_id") or f"state_{index:03d}")
        state_name = _normalize(state.get("state_name") or sid)
        instruction = _normalize(state.get("instruction"))
        existing = _normalize(state.get("description"))

        details = _detail_fragments(
            existing_description=(
                _existing_detail_source(existing)
                if existing and cfg.get("preserve_existing", True)
                else ""
            ),
            node_key_info=_normalize(state.get("node_key_info")),
            instruction=instruction,
            max_fragments=int(cfg.get("max_detail_fragments") or 3),
        )
        segments = [
            _entry_segment(
                state_name=state_name,
                incoming=incoming_by_id.get(sid, []),
                is_first=index == 0,
                language=primary_language,
                max_conditions=int(cfg.get("max_entry_conditions") or 3),
                max_chars=max(100, int(max_chars * 0.65)),
            ),
            _responsibility_segment(state_name, instruction, primary_language),
            _detail_segment(details, primary_language),
        ]
        description = _join_with_limit(segments, max_chars)
        if not description:
            description = _join_with_limit(
                [_responsibility_segment(state_name, instruction, primary_language)], max_chars
            )
        if description != existing:
            state["description"] = description
            patches.append(f"{sid}:description {len(existing)}->{len(description)}")

    out["sop_states"] = states
    return out, patches


def validate_main_state_descriptions(
    journey: Dict[str, Any],
    *,
    required: bool,
    duplicate_threshold: float = 0.9,
) -> List[str]:
    issues: List[str] = []
    for state in journey.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        sid = _normalize(state.get("state_id")) or "unknown"
        instruction = _normalize(state.get("instruction"))
        description = _normalize(state.get("description"))
        if not description:
            if required:
                issues.append(f"[STATE_DESCRIPTION_MISSING] state_id={sid}")
            continue
        if not instruction:
            continue
        instruction_grams = text_ngrams(instruction)
        description_grams = text_ngrams(description)
        if not instruction_grams or not description_grams:
            continue
        instruction_in_description = containment(instruction_grams, description_grams)
        description_in_instruction = containment(description_grams, instruction_grams)
        length_ratio = len(_compact(description)) / max(1, len(_compact(instruction)))
        if (
            _compact(description) == _compact(instruction)
            or (
                instruction_in_description >= duplicate_threshold
                and description_in_instruction >= 0.7
                and length_ratio <= 1.5
            )
        ):
            issues.append(
                f"[STATE_DESCRIPTION_DUPLICATES_INSTRUCTION] state_id={sid} "
                f"overlap={instruction_in_description:.2f}/{description_in_instruction:.2f}"
            )
    return issues
