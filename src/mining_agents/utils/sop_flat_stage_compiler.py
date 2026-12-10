"""Source-driven stage draft compiler for unformatted (flat) Procedure prose.

Only ``not hierarchy_detected`` callers may use this module.  Numbered SOPs keep
their deterministic hierarchy parser and are deliberately isolated from these
flat-prose heuristics.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

from .business_text_utils import is_confirm_gate_name
from .journey_quality_config import graph_completion_settings, hierarchy_semantic_pattern
from .logger import logger


_POSITIVE_OUTCOME_RE = re.compile(
    r"(?:成功|通过|已完成|完成|同意|接受|已解决|解决后|验证通过|支付成功)"
)
_NEGATIVE_OUTCOME_RE = re.compile(
    r"(?:失败|未通过|未完成|拒绝|不同意|未解决|超时|异常|支付失败)"
)


def has_serialized_outcome_transition(nodes: Sequence[Dict[str, Any]] | None) -> bool:
    """Detect mutually exclusive outcomes incorrectly connected in sequence.

    A positive result followed directly by a negative result (or the reverse)
    must normally be represented as sibling branches of their decision state.
    This detector is deliberately conservative: it only reports an explicit
    transition between two nodes whose source-backed text has opposite outcome
    polarity.
    """

    items = [node for node in (nodes or []) if isinstance(node, dict)]
    by_id = {
        str(node.get("node_id") or node.get("state_id") or "").strip(): node
        for node in items
    }

    def _polarity(node: Dict[str, Any]) -> str:
        text = " ".join(
            str(node.get(key) or "")
            for key in ("node_name", "title", "node_key_info", "instruction")
        )
        positive = bool(_POSITIVE_OUTCOME_RE.search(text))
        negative = bool(_NEGATIVE_OUTCOME_RE.search(text))
        if positive == negative:
            return ""
        return "positive" if positive else "negative"

    for source in items:
        source_polarity = _polarity(source)
        if not source_polarity:
            continue
        for transition in source.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            target_id = str(
                transition.get("target_state_id")
                or transition.get("target_node_id")
                or transition.get("to")
                or ""
            ).strip()
            target = by_id.get(target_id)
            if target and _polarity(target) not in {"", source_polarity}:
                return True
    return False

_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_COMMA_SPLIT_RE = re.compile(r"[，,]")
_CLASSIFY_RE = re.compile(
    r"(定位.{0,12}(?:问题|诉求|业务).{0,8}类型|问题分类|区分.{0,12}类型|"
    r"确认属于|进入对应.{0,8}(?:分支|路径|流程))"
)
_HANDOFF_RE = re.compile(r"(转人工|人工客服|创建.{0,4}工单|人工升级|升级.{0,6}人工|专家专席)")
_CLOSE_RE = re.compile(r"(已解决|解决后|礼貌收尾|结束对话|再见|挂机|无其他问题)")
# 只有原文同时具备「自助失败升级」和「已解决收尾」时，才允许排障模板阶段名。
_TRIAGE_HANDOFF_RE = re.compile(
    r"(创建.{0,4}工单|人工升级|自助排查.{0,12}(?:无效|未解决)|未解决.{0,8}转人工)"
)
_TRIAGE_CLOSE_RE = re.compile(r"(已解决|解决后|礼貌收尾)")
_GLOBAL_RULE_RE = re.compile(r"^(?:全局|全过程|所有对外|统一要求|通用要求).{0,10}(?:需|必须|应当|确保)")
_SUMMARY_RE = re.compile(r"(本(?:分支)?流程用于|触发条件为|流程始于)")
_STAGE_LABEL_RE = re.compile(
    r"(?P<label>[^，,:：；;。]{2,48}?(?:排障流程|排查|处理|核验|确认|收集|办理|咨询|登记|升级与收尾|升级|收尾))"
    r"(?=(?:需|应|按|为|始于|[，,:：]|$))"
)
_BRANCH_SEGMENT_RE = re.compile(
    r"^(?P<condition>[^，,。；;：:]{2,52}?(?:未收到|未到|未领取|未解决|无效|"
    r"不符|错误|报错|已注册过|已使用|已解决|解决后|拒绝|失败|异常|超期))"
    r"(?:时|后)?(?:则)?\s*(?P<action>引导|提示|说明|记录|参照|告知|确认|联系|"
    r"申请|使用|创建|输出|转|可|必须|应当|需).*$"
)
_EXPLICIT_CONDITION_RE = re.compile(
    r"^(?:若|如果|如|当|对于)\s*(?P<condition>[^，,。；;：:]{2,70})"
    r"(?:时|后)?(?:则|[，,:：])"
)
_LEADING_NOISE_RE = re.compile(r"^(?:最后|然后|随后|其中|并且|同时|对于|针对)\s*")
_NAMED_STAGE_LINE_RE = re.compile(
    r"^(?P<name>[^：:#\n]{2,48})[：:]\s*(?P<body>.+)$"
)
_SEMICOLON_LOCK_MAX_COMPACT = 96
_MIXED_EXIT_NAME_RE = re.compile(
    r"(?:升级|转人工|转接).{0,8}收尾|收尾.{0,8}(?:升级|转人工|转接)"
)
_REJECT_EXIT_RE = re.compile(r"(拒绝(?:信号|时|后)?|婉拒|硬拒绝)")
_COMPLETE_EXIT_RE = re.compile(r"(流程完成(?:状态)?|已完成|完成状态|转化完成|已解决)")
_EXPLICIT_ENTER_RE = re.compile(r"(进入|转接|转到|直接)")
_TERMINAL_NAME_RE = re.compile(
    r"(结束通话|结束对话|挂断|挂机|礼貌结束|服务闭环|再见|结果确认与审计|审计留痕)"
)
_HANDOFF_NAME_RE = re.compile(r"(转接人工|人工转接|转人工|人工客服|人工承接|人工升级)")
_FLOW_STAGE_ANCHOR_RE = re.compile(
    r"(?:进入|转到|转至|转接|直接进入)"
    r"(?P<enter>「[^」]{2,24}」|[^，,。；;、「」]{2,20}(?:节点|环节|阶段))"
    r"|"
    r"始于(?:[^。；;]{0,20}的)?(?P<start>[^，,。；;、「」]{2,20}(?:节点|环节|阶段))"
    r"|"
    r"(?P<bare>[^，,。；;、「」\s]{2,16}(?:节点|环节|阶段))(?=会|：|:)"
)
_GENERIC_STAGE_NAME_RE = re.compile(
    r"^(?:下一|对应|该|本|此|上述|以下|相关|目标|当前|指定|任一|某个|其他|其余|后续|前置|各|每)"
)
FLAT_TOPOLOGY_LOCK_KINDS = frozenset(
    {
        "named_flat_lock",
        "flat_compiler_lock",
        "flat_source_lock",
    }
)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def has_flat_topology_lock(nodes: Sequence[Dict[str, Any]] | None) -> bool:
    """True when unformatted/named-flat nodes are already frozen."""
    return any(
        str(node.get("hierarchy_kind") or "").strip().lower() in FLAT_TOPOLOGY_LOCK_KINDS
        for node in (nodes or [])
        if isinstance(node, dict)
    )


def _clean_label(text: str, *, fallback: str = "业务处理") -> str:
    label = _LEADING_NOISE_RE.sub("", str(text or "").strip(" ，,、：:。；;"))
    label = re.sub(r"^(?:若|如果|如|当)\s*", "", label)
    label = re.sub(r"(?:时|后)$", "", label)
    if not label:
        label = fallback
    if not re.search(r"(流程|排查|处理|核验|确认|收集|办理|登记|升级|收尾|定位|工单)$", label):
        label = f"{label}处理"
    return label[:30]


def _split_clauses(procedure_text: str) -> List[str]:
    text = str(procedure_text or "").strip()
    if not text:
        return []
    parts = [p.strip(" ，,、") for p in _CLAUSE_SPLIT_RE.split(text) if p and p.strip(" ，,、")]
    return [p for p in parts if len(_compact(p)) >= 6]


def _source_stage_label(clause: str) -> Optional[str]:
    """Return an explicit stage phrase from the source, never a domain dictionary."""
    matches = list(_STAGE_LABEL_RE.finditer(clause))
    if not matches:
        return None
    for match in matches:
        label = match.group("label").strip()
        if not _SUMMARY_RE.search(label):
            return _clean_label(label)
    return _clean_label(matches[-1].group("label"))


def _condition_name(condition: str) -> str:
    value = str(condition or "").strip(" ，,、：:。；;‘’“”\"'")
    value = re.sub(r"[‘’“”\"']", "", value)
    value = re.sub(r"^(?:客户|用户)(?:反馈|表示|提到|遇到)?", "", value)
    value = re.sub(r"(?:时|后)$", "", value)
    return _clean_label(value, fallback="分支处理")


def _branch_segments(clause: str) -> List[Dict[str, str]]:
    branches: List[Dict[str, str]] = []
    for segment in _COMMA_SPLIT_RE.split(clause):
        text = segment.strip(" ，,、：:。；;")
        if len(_compact(text)) < 5:
            continue
        explicit = _EXPLICIT_CONDITION_RE.match(text)
        narrative = _BRANCH_SEGMENT_RE.match(text)
        match = explicit or narrative
        if not match:
            continue
        condition = match.group("condition").strip()
        if len(condition) > 52:
            continue
        branches.append(
            {
                "condition": condition,
                "node_name": _condition_name(condition),
                "body": text,
            }
        )
    return branches


def _append_stage(
    stages: List[Dict[str, Any]],
    *,
    name: str,
    body: str,
    role: str,
    condition: str = "",
    parent_name: str = "",
    level: int = 1,
    terminal_class: str = "",
) -> None:
    clean_name = _clean_label(name)
    compact_body = _compact(body)
    if not compact_body:
        return
    for existing in stages:
        if existing.get("node_name") == clean_name:
            old_body = str(existing.get("body") or "")
            if compact_body not in _compact(old_body):
                existing["body"] = f"{old_body}；{body}".strip("；")
            if condition and not existing.get("entry_condition"):
                existing["entry_condition"] = condition
            return
    stages.append(
        {
            "node_name": clean_name,
            "body": body,
            "level": level,
            "semantic_role": role,
            "entry_condition": condition,
            "parent_name": parent_name,
            "terminal_class": terminal_class,
            "hierarchy_kind": "flat_stage_compiler",
        }
    )


def extract_explicit_flat_stages(procedure_text: str) -> List[Dict[str, Any]]:
    """Lock named flat stages from `Name：body` lines or semicolon clauses.

    Used when the Procedure already enumerates stages (e.g. 身份核验节点：... /
    温暖问候并确认身份;探询需求;...). Never invents 问题类型定位 or 安全收尾.
    """
    text = str(procedure_text or "").strip()
    if not text:
        return []
    lines: List[str] = []
    for raw in text.splitlines():
        line = str(raw or "").strip()
        if not line:
            continue
        if line.startswith("#"):
            continue
        if re.match(r"^(?:procedure|referance|reference)\b", line, re.IGNORECASE):
            continue
        if line in {"无。", "无", "none", "N/A"}:
            continue
        lines.append(line)
    named: List[Dict[str, Any]] = []
    for line in lines:
        match = _NAMED_STAGE_LINE_RE.match(line)
        if not match:
            continue
        name = match.group("name").strip(" ，,、")
        body = match.group("body").strip()
        if len(name) < 2 or len(_compact(body)) < 4:
            continue
        named.append(_explicit_stage(name, body, len(named) + 1))
    if len(named) >= 3:
        return named
    mentioned = extract_enter_mentioned_stages(text)
    if len(mentioned) >= 3:
        return mentioned
    # Newlines alone are prose boundaries, not an explicit stage-list syntax.
    if not re.search(r"[；;]", text):
        return []
    blob = "；".join(lines)
    clauses = [part.strip(" ，,、") for part in re.split(r"[；;]", blob) if part.strip()]
    clauses = [part for part in clauses if len(_compact(part)) >= 6]
    if not (3 <= len(clauses) <= 12):
        return []
    # Long nested narrative is unformatted prose, not Name：body lock.
    if any(len(_compact(part)) > _SEMICOLON_LOCK_MAX_COMPACT for part in clauses):
        return []
    if any(len(_branch_segments(part)) >= 2 for part in clauses):
        return []
    if (
        any(_POSITIVE_OUTCOME_RE.search(part) for part in clauses)
        and any(_NEGATIVE_OUTCOME_RE.search(part) for part in clauses)
        and not any(_mixed_reject_complete_stages(part, 1) for part in clauses)
    ):
        return []
    stages: List[Dict[str, Any]] = []
    for index, clause in enumerate(clauses, start=1):
        mixed = _mixed_reject_complete_stages(clause, len(stages) + 1)
        if mixed:
            stages.extend(mixed)
            continue
        name = re.split(r"[，,。]", clause, maxsplit=1)[0].strip()[:36] or f"阶段{index}"
        stages.append(_explicit_stage(name, clause, len(stages) + 1))
    return stages


def _normalize_flow_stage_name(raw: str) -> str:
    name = str(raw or "").strip().strip("「」")
    name = re.sub(r"^(?:进入|转到|转至|转接|直接进入)", "", name).strip()
    if not name or name in {"节点", "环节", "阶段"}:
        return ""
    if _GENERIC_STAGE_NAME_RE.search(name):
        return ""
    if len(name) < 2:
        return ""
    return name


def extract_enter_mentioned_stages(procedure_text: str) -> List[Dict[str, Any]]:
    """Lock stages named in source as flow anchors (进入X节点 / 始于X节点 / X节点会).

    Structural harvest only: never invent names, never use sample brand lists.
    """
    text = str(procedure_text or "").strip()
    if not text:
        return []
    ordered: List[str] = []
    seen_cores: set[str] = set()
    for match in _FLOW_STAGE_ANCHOR_RE.finditer(text):
        raw = match.group("enter") or match.group("start") or match.group("bare") or ""
        name = _normalize_flow_stage_name(raw)
        if not name:
            continue
        core = _stage_core(name)
        if not core or core in seen_cores:
            continue
        seen_cores.add(core)
        ordered.append(name)
    if len(ordered) < 3:
        return []

    def _is_term_name(name: str) -> bool:
        return bool(_TERMINAL_NAME_RE.search(name)) or bool(
            _HANDOFF_NAME_RE.search(name) and not is_confirm_gate_name(name)
        )

    ordered = [name for name in ordered if not _is_term_name(name)] + [
        name for name in ordered if _is_term_name(name)
    ]
    clauses = _split_clauses(text)
    stages: List[Dict[str, Any]] = []
    for index, name in enumerate(ordered, start=1):
        core = _stage_core(name)
        body_parts = [
            clause
            for clause in clauses
            if core and (core in clause or name in clause)
        ]
        body = "；".join(body_parts) if body_parts else name
        stages.append(_explicit_stage(name, body, index))
    return stages


def _looks_like_clause_node_name(name: str) -> bool:
    """True when a confirmed node title is a sentence, not a short stage label."""
    text = str(name or "").strip()
    compact = _compact(text)
    if len(compact) > 36:
        return True
    if text.startswith(("若", "如果", "如客户", "当客户")):
        return True
    return any(token in text for token in ("则进入", "；", "。"))


def _preferred_lock_stage_label(text: str) -> str:
    """First source-named 进入/始于/X节点会 label in *text*; never invent."""
    blob = str(text or "").strip()
    if not blob:
        return ""
    for match in _FLOW_STAGE_ANCHOR_RE.finditer(blob):
        raw = match.group("enter") or match.group("start") or match.group("bare") or ""
        name = _normalize_flow_stage_name(raw)
        if name:
            return name
    return ""


def _park_long_lock_label(node: Dict[str, Any], long_name: str) -> None:
    existing = node.get("node_key_info")
    if isinstance(existing, list):
        blob = "；".join(str(item).strip() for item in existing if str(item).strip())
        if long_name and long_name not in blob:
            node["node_key_info"] = [long_name, *existing]
    else:
        blob = str(existing or "").strip()
        if not blob:
            node["node_key_info"] = long_name
        elif long_name and long_name not in blob:
            node["node_key_info"] = f"{long_name}；{blob}"
    if not str(node.get("instruction") or "").strip() and long_name:
        node["instruction"] = long_name


def apply_short_lock_titles(
    nodes: Sequence[Dict[str, Any]] | None,
) -> List[Dict[str, Any]]:
    """Rewrite long confirmed ``##`` titles to source-named short stages.

    Prefer 进入/始于 X节点 buried in the title. Park the original sentence in
    ``node_key_info``. Do not invent names that are not in the node text.
    """
    from .business_text_utils import (
        NODE_DISPLAY_NAME_MAX_LEN,
        apply_short_node_names_preserving_semantics,
    )

    prepared: List[Dict[str, Any]] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        item = dict(node)
        name = str(item.get("node_name") or item.get("title") or "").strip()
        key_info = item.get("node_key_info")
        if isinstance(key_info, list):
            body = "；".join(str(part).strip() for part in key_info if str(part).strip())
        else:
            body = str(key_info or item.get("instruction") or "").strip()
        title_label = _preferred_lock_stage_label(name)
        buried = bool(
            title_label
            and title_label != name
            and (
                title_label in name
                or _stage_core(title_label) in _compact(name)
            )
        )
        clause_like = _looks_like_clause_node_name(name) or (
            len(_compact(name)) > NODE_DISPLAY_NAME_MAX_LEN
        )
        short = ""
        if buried:
            short = title_label
        elif clause_like:
            short = title_label or _preferred_lock_stage_label(body)
        if short and short != name:
            _park_long_lock_label(item, name)
            item["node_name"] = short
            item["title"] = short
        prepared.append(item)
    return apply_short_node_names_preserving_semantics(prepared)


def confirmed_node_names_look_like_clause_split(
    nodes: Sequence[Dict[str, Any]] | None,
) -> bool:
    names = [
        str(node.get("node_name") or "").strip()
        for node in (nodes or [])
        if isinstance(node, dict) and str(node.get("node_name") or "").strip()
    ]
    if len(names) < 2:
        return False
    clause_like = sum(1 for name in names if _looks_like_clause_node_name(name))
    return clause_like >= max(2, (len(names) + 1) // 2)


def _title_covers_enter_stage(node_name: str, stage_name: str) -> bool:
    core = _compact(_stage_core(stage_name))
    title_core = _compact(_stage_core(node_name))
    if not core or len(core) < 2:
        return False
    if title_core == core:
        return True
    if _looks_like_clause_node_name(node_name):
        return False
    if len(_compact(node_name)) > 24:
        return False
    return core in title_core or title_core in core


def mark_nodes_flat_source_lock(nodes: Sequence[Dict[str, Any]] | None) -> List[Dict[str, Any]]:
    locked: List[Dict[str, Any]] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        item = dict(node)
        kind = str(item.get("hierarchy_kind") or "").strip().lower()
        if kind not in FLAT_TOPOLOGY_LOCK_KINDS:
            item["hierarchy_kind"] = "flat_source_lock"
        locked.append(item)
    return locked


def attach_global_no_response_interrupt(
    nodes: Sequence[Dict[str, Any]], evidence_sop: str
) -> List[Dict[str, Any]]:
    """Route a source-declared all-process no-response handler from live stages."""
    out = [dict(node) for node in nodes if isinstance(node, dict)]
    if "全程无回应" not in evidence_sop:
        return out
    targets = [
        node for node in out
        if "全程无回应处理" in str(node.get("node_name") or "")
        and str(node.get("node_id") or "")
    ]
    if len(targets) != 1 or targets[0].get("is_end_state") is True:
        return out
    target_id = str(targets[0]["node_id"])
    for node in out:
        if node is targets[0] or node.get("is_end_state") is True:
            continue
        edges = [dict(edge) for edge in node.get("transitions") or [] if isinstance(edge, dict)]
        if not any(str(edge.get("target_state_id") or "") == target_id for edge in edges):
            edges.append({
                "target_state_id": target_id,
                "condition": "客户在当前节点无实质回应",
                "source": "source_global_no_response",
            })
        node["transitions"] = edges
    return out


def _stage_to_lock_node(stage: Dict[str, Any], node_id: str) -> Dict[str, Any]:
    name = str(stage.get("node_name") or "").strip() or node_id
    body = str(stage.get("body") or name).strip()
    return {
        "node_id": node_id,
        "node_name": name,
        "title": name[:36] + ("…" if len(name) > 36 else ""),
        "section_path": str(stage.get("section_path") or ""),
        "level": 1,
        "hierarchy_kind": "named_flat_lock",
        "node_key_info": body,
        "instruction": body,
        "source_unit_ids": [],
        "runtime_action": "",
        "control_type": str(stage.get("terminal_class") or ""),
        "semantic_terminal_class": str(stage.get("terminal_class") or ""),
        "is_end_state": stage.get("is_end_state") is True,
    }


def _insert_index_for_missing_stage(
    merged: List[Dict[str, Any]],
    stage_name: str,
    mentioned_names: Sequence[str],
) -> int:
    names = [str(name or "").strip() for name in mentioned_names if str(name or "").strip()]
    try:
        stage_idx = next(
            index
            for index, name in enumerate(names)
            if _title_covers_enter_stage(name, stage_name) or name == stage_name
        )
    except StopIteration:
        stage_idx = -1
    if stage_idx >= 0:
        for prev in reversed(names[:stage_idx]):
            for index, node in enumerate(merged):
                if _title_covers_enter_stage(str(node.get("node_name") or ""), prev):
                    return index + 1
        for nxt in names[stage_idx + 1 :]:
            for index, node in enumerate(merged):
                if _title_covers_enter_stage(str(node.get("node_name") or ""), nxt):
                    return index
    for index, node in enumerate(merged):
        if node.get("is_end_state") is True:
            return index
    return len(merged)


def merge_confirmed_nodes_with_enter_anchors(
    confirmed_nodes: Sequence[Dict[str, Any]] | None,
    evidence_sop: str,
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Lock a confirmed ``##`` + ``node_id`` graph; fill missing 进入X节点 stages.

    Structural only: never invent stage names. Long clause titles that bury
    source-named anchors are replaced by those anchors; short titles are kept
    and only uncovered enter-mentioned stages are inserted.
    """
    confirmed = [
        dict(node)
        for node in (confirmed_nodes or [])
        if isinstance(node, dict) and str(node.get("node_id") or "").strip()
    ]
    mentioned = extract_enter_mentioned_stages(evidence_sop)
    mentioned_names = [str(stage.get("node_name") or "").strip() for stage in mentioned]

    def _diag(reason: str, nodes: List[Dict[str, Any]], **extra: Any) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "reason": reason,
            "stages": len(nodes),
            "names": [str(node.get("node_name") or "") for node in nodes],
        }
        payload.update(extra)
        return payload

    if not confirmed:
        if len(mentioned) >= 3:
            locked = apply_short_lock_titles(explicit_stages_to_nodes(mentioned))
            return locked, _diag("enter_mentioned_only", locked)
        return [], {}

    if len(confirmed) >= 3 and not any(node.get("transitions") for node in confirmed):
        source_stages = extract_explicit_flat_stages(evidence_sop)
        if (
            len(source_stages) == len(confirmed) + 1
            and _REJECT_EXIT_RE.search(str(confirmed[-1].get("node_name") or ""))
            and _COMPLETE_EXIT_RE.search(str(confirmed[-1].get("node_name") or ""))
            and all(
                _compact(str(node.get("node_name") or ""))
                == _compact(str(stage.get("node_name") or ""))
                for node, stage in zip(confirmed[:-1], source_stages[:-2])
            )
            and {stage.get("node_name") for stage in source_stages[-2:]}
            == {"拒绝结束对话", "完成结束对话"}
        ):
            existing_ids = {str(node.get("node_id") or "") for node in confirmed}
            next_index = len(confirmed) + 1
            while f"node_{next_index:03d}" in existing_ids:
                next_index += 1
            split_nodes = [dict(node) for node in confirmed[:-1]] + [
                _stage_to_lock_node(source_stages[-2], str(confirmed[-1]["node_id"])),
                _stage_to_lock_node(source_stages[-1], f"node_{next_index:03d}"),
            ]
            split_nodes = wire_named_flat_transitions(split_nodes)
            success_body = str(source_stages[-3].get("body") or "")
            success_match = re.search(
                r"引导(?P<action>[^，,。；;]{2,50})(?:，|,)?完成转化",
                success_body,
            )
            if success_match:
                success_id = str(split_nodes[-1].get("node_id") or "")
                for edge in split_nodes[-3].get("transitions") or []:
                    if str(edge.get("target_state_id") or "") == success_id:
                        edge["condition"] = success_match.group("action") + "，完成转化"
            locked = apply_short_lock_titles(split_nodes)
            return locked, _diag("confirmed_mixed_exit_split", locked)

    if len(mentioned) < 3:
        locked = apply_short_lock_titles(mark_nodes_flat_source_lock(confirmed))
        return locked, _diag("confirmed_markdown_lock", locked)

    titled = sum(
        1
        for stage in mentioned
        if any(
            _title_covers_enter_stage(str(node.get("node_name") or ""), str(stage.get("node_name") or ""))
            for node in confirmed
        )
    )
    clause_split = confirmed_node_names_look_like_clause_split(confirmed)
    if clause_split and titled < max(2, (len(mentioned) + 1) // 2):
        locked = apply_short_lock_titles(explicit_stages_to_nodes(mentioned))
        return locked, _diag(
            "enter_mentioned_replaces_clause_split",
            locked,
            confirmed_nodes=len(confirmed),
            titled_anchors=titled,
        )

    missing = [
        stage
        for stage in mentioned
        if not any(
            _title_covers_enter_stage(str(node.get("node_name") or ""), str(stage.get("node_name") or ""))
            for node in confirmed
        )
    ]
    if not missing:
        locked = apply_short_lock_titles(mark_nodes_flat_source_lock(confirmed))
        return locked, _diag("confirmed_covers_enter_anchors", locked)

    merged = mark_nodes_flat_source_lock(confirmed)
    existing_ids = {
        str(node.get("node_id") or "")
        for node in merged
        if str(node.get("node_id") or "")
    }
    next_index = len(merged) + 1
    added: List[str] = []
    for stage in missing:
        while f"node_{next_index:03d}" in existing_ids:
            next_index += 1
        node_id = f"node_{next_index:03d}"
        existing_ids.add(node_id)
        next_index += 1
        extra = _stage_to_lock_node(stage, node_id)
        insert_at = _insert_index_for_missing_stage(
            merged,
            str(stage.get("node_name") or ""),
            mentioned_names,
        )
        merged.insert(insert_at, extra)
        added.append(str(extra.get("node_name") or ""))
    for index, node in enumerate(merged, start=1):
        node["section_path"] = str(index)
    merged = apply_short_lock_titles(wire_named_flat_transitions(merged))
    return merged, _diag("confirmed_plus_enter_anchors", merged, added=added)


def _mixed_reject_complete_stages(clause: str, start_index: int) -> List[Dict[str, Any]]:
    """Split a semicolon clause that names both reject and complete exits."""
    text = str(clause or "").strip()
    if not text:
        return []
    if not (_REJECT_EXIT_RE.search(text) and _COMPLETE_EXIT_RE.search(text)):
        return []
    parts = re.split(r"[，,。]", text, maxsplit=1)
    head = parts[0].strip()
    action = parts[1].strip() if len(parts) > 1 else text
    alts = [
        part.strip(" ，,、根据")
        for part in re.split(r"(?:或|或者)", head)
        if part.strip(" ，,、根据")
    ]
    if len(alts) < 2:
        alts = ["用户拒绝", "流程完成"]
    stages: List[Dict[str, Any]] = []
    seen_roles: set[str] = set()
    for alt in alts:
        if _REJECT_EXIT_RE.search(alt):
            role = "reject"
            name = "拒绝结束对话"
        elif _COMPLETE_EXIT_RE.search(alt):
            role = "complete"
            name = "完成结束对话"
        else:
            continue
        if role in seen_roles:
            continue
        seen_roles.add(role)
        body = f"{alt}，{action}" if action and alt not in action else (action or text)
        stages.append(_explicit_stage(name, body, start_index + len(stages)))
    if "reject" not in seen_roles or "complete" not in seen_roles:
        return []
    return stages


def _explicit_stage(name: str, body: str, index: int) -> Dict[str, Any]:
    mixed = bool(_MIXED_EXIT_NAME_RE.search(name))
    terminal = bool(_TERMINAL_NAME_RE.search(name)) and not mixed
    handoff = (
        bool(_HANDOFF_NAME_RE.search(name) and not is_confirm_gate_name(name))
        and not mixed
    )
    return {
        "node_name": name,
        "body": body,
        "level": 1,
        "section_path": str(index),
        "semantic_role": "terminal" if (terminal or handoff) else "business_branch",
        "entry_condition": "",
        "parent_name": "",
        "terminal_class": "handoff" if handoff else ("end" if terminal else ""),
        "hierarchy_kind": "named_flat_lock",
        "is_end_state": bool(terminal or handoff),
    }


def explicit_stages_to_nodes(stages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    nodes: List[Dict[str, Any]] = []
    for index, stage in enumerate(stages or [], start=1):
        if not isinstance(stage, dict):
            continue
        name = str(stage.get("node_name") or "").strip() or f"阶段{index}"
        body = str(stage.get("body") or name).strip()
        node_id = f"node_{index:03d}"
        nodes.append(
            {
                "node_id": node_id,
                "node_name": name,
                "title": name[:36] + ("…" if len(name) > 36 else ""),
                "section_path": str(stage.get("section_path") or index),
                "level": 1,
                "hierarchy_kind": "named_flat_lock",
                "node_key_info": body,
                "instruction": body,
                "source_unit_ids": [],
                "runtime_action": "",
                "control_type": str(stage.get("terminal_class") or ""),
                "semantic_terminal_class": str(stage.get("terminal_class") or ""),
                "is_end_state": stage.get("is_end_state") is True,
            }
        )
    return wire_named_flat_transitions(nodes)


def wire_named_flat_transitions(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sequential continue + explicit 进入/转接 references. No invented nodes."""
    if not nodes:
        return nodes
    by_name = [
        (str(node.get("node_name") or "").strip(), str(node.get("node_id") or "").strip())
        for node in nodes
        if str(node.get("node_id") or "").strip()
    ]
    id_set = {node_id for _, node_id in by_name}

    def _upsert(node: Dict[str, Any], target: str, condition: str) -> None:
        if not target or target not in id_set or target == str(node.get("node_id") or ""):
            return
        edges = [
            dict(item)
            for item in (node.get("transitions") or [])
            if isinstance(item, dict)
        ]
        if any(str(item.get("target_state_id") or "") == target for item in edges):
            node["transitions"] = edges
            return
        edges.append(
            {
                "target_state_id": target,
                "condition": condition,
                "source": "named_flat_lock",
            }
        )
        node["transitions"] = edges

    for index, node in enumerate(nodes):
        if node.get("is_end_state") is True:
            node["transitions"] = []
            continue
        _attach_explicit_enter_from_body(node, by_name, _upsert)
        remaining = [item for item in nodes[index + 1 :] if isinstance(item, dict)]
        terminal_suffix = bool(remaining) and all(
            item.get("is_end_state") is True for item in remaining
        )
        if terminal_suffix and len(remaining) >= 2:
            for nxt in remaining:
                nxt_id = str(nxt.get("node_id") or "")
                nxt_name = str(nxt.get("node_name") or nxt_id)
                body = str(nxt.get("instruction") or nxt.get("node_key_info") or nxt_name)
                cond = re.split(r"[，,。]", body, maxsplit=1)[0].strip()[:40] or f"进入「{nxt_name}」"
                _upsert(node, nxt_id, cond)
            continue
        if index + 1 < len(nodes):
            nxt = nodes[index + 1]
            nxt_id = str(nxt.get("node_id") or "")
            nxt_name = str(nxt.get("node_name") or nxt_id)
            _upsert(node, nxt_id, f"进入「{nxt_name}」")
    attach_named_flat_negative_exits(nodes)
    if nodes and not any(node.get("is_end_state") is True for node in nodes):
        nodes[-1]["is_end_state"] = True
        nodes[-1]["transitions"] = []
    return nodes


def compiled_stages_should_lock(stages: List[Dict[str, Any]]) -> bool:
    """Lock compiler topology when source already has exclusive children or dual exits."""
    items = [stage for stage in (stages or []) if isinstance(stage, dict)]
    if len(items) < 3:
        return False
    has_child = any(int(stage.get("level") or 1) >= 2 for stage in items)
    classes = {
        str(stage.get("terminal_class") or "").strip()
        for stage in items
        if str(stage.get("terminal_class") or "").strip()
    }
    return has_child or ({"end", "handoff"} <= classes)


def compiled_stages_to_locked_nodes(stages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Materialize compile_flat stages as a locked graph. Names come from source clauses."""
    nodes: List[Dict[str, Any]] = []
    for index, stage in enumerate(stages or [], start=1):
        if not isinstance(stage, dict):
            continue
        name = str(stage.get("node_name") or "").strip() or f"阶段{index}"
        body = str(stage.get("body") or name).strip()
        terminal_class = str(stage.get("terminal_class") or "").strip()
        node_id = f"node_{index:03d}"
        nodes.append(
            {
                "node_id": node_id,
                "node_name": name,
                "title": name[:36] + ("…" if len(name) > 36 else ""),
                "section_path": str(stage.get("section_path") or index),
                "level": int(stage.get("level") or 1),
                "hierarchy_kind": "flat_compiler_lock",
                "node_key_info": body,
                "instruction": body,
                "source_unit_ids": [],
                "runtime_action": "",
                "control_type": terminal_class,
                "semantic_terminal_class": terminal_class,
                "semantic_role": str(stage.get("semantic_role") or ""),
                "entry_condition": str(stage.get("entry_condition") or ""),
                "parent_name": str(stage.get("parent_name") or ""),
                "is_end_state": terminal_class in {"end", "handoff", "reject"},
            }
        )
    return wire_compiled_flat_transitions(nodes)


def wire_compiled_flat_transitions(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Classification fanout + exclusive children + dual terminals. No sequential sibling chain."""
    if not nodes:
        return nodes
    by_name = {
        str(node.get("node_name") or "").strip(): node
        for node in nodes
        if str(node.get("node_name") or "").strip()
    }
    id_set = {str(node.get("node_id") or "") for node in nodes if str(node.get("node_id") or "")}

    def _upsert(node: Dict[str, Any], target: str, condition: str) -> None:
        if not target or target not in id_set or target == str(node.get("node_id") or ""):
            return
        edges = [
            dict(item)
            for item in (node.get("transitions") or [])
            if isinstance(item, dict)
        ]
        if any(str(item.get("target_state_id") or "") == target for item in edges):
            node["transitions"] = edges
            return
        edges.append(
            {
                "target_state_id": target,
                "condition": condition[:80],
                "source": "flat_compiler_lock",
            }
        )
        node["transitions"] = edges

    for node in nodes:
        parent_name = str(node.get("parent_name") or "").strip()
        parent = by_name.get(parent_name)
        if parent:
            node["parent_node_id"] = str(parent.get("node_id") or "")

    terminals = [
        node
        for node in nodes
        if str(node.get("semantic_terminal_class") or "") in {"end", "handoff", "reject"}
        or node.get("is_end_state") is True
    ]
    for term in terminals:
        term["is_end_state"] = True
        term["transitions"] = []

    classifiers = [
        node
        for node in nodes
        if str(node.get("semantic_role") or "") == "classification"
        and node.get("is_end_state") is not True
    ]
    business = [
        node
        for node in nodes
        if int(node.get("level") or 1) == 1
        and str(node.get("semantic_role") or "") == "business_branch"
        and node.get("is_end_state") is not True
    ]
    children_by_parent: Dict[str, List[Dict[str, Any]]] = {}
    for node in nodes:
        if int(node.get("level") or 1) < 2:
            continue
        pid = str(node.get("parent_node_id") or "")
        if pid:
            children_by_parent.setdefault(pid, []).append(node)

    root = classifiers[0] if classifiers else (business[0] if business else None)
    if root:
        for branch in business:
            if branch is root:
                continue
            cond = str(branch.get("entry_condition") or branch.get("node_name") or "进入对应分支")
            _upsert(root, str(branch.get("node_id") or ""), cond)

    for parent in business:
        kids = children_by_parent.get(str(parent.get("node_id") or ""), [])
        for child in kids:
            cond = str(child.get("entry_condition") or child.get("node_name") or "进入对应子类")
            _upsert(parent, str(child.get("node_id") or ""), cond)
        leaves = kids or [parent]
        for leaf in leaves:
            if leaf.get("is_end_state") is True:
                continue
            for term in terminals:
                cls = str(term.get("semantic_terminal_class") or "")
                cond = str(term.get("entry_condition") or "")
                if not cond:
                    cond = "自助排查无效" if cls == "handoff" else "已解决"
                _upsert(leaf, str(term.get("node_id") or ""), cond)

    attach_named_flat_negative_exits(nodes)
    return nodes


def _stage_core(name: str) -> str:
    return re.sub(r"(?:节点|环节|阶段)$", "", str(name or "")).strip()


def merge_llm_skeleton_with_compiler_evidence(
    llm_nodes: List[Dict[str, Any]],
    compiled_nodes: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Keep LLM-added stages; restore compiler stages the LLM dropped."""
    planned = [dict(node) for node in (llm_nodes or []) if isinstance(node, dict)]
    compiled = [node for node in (compiled_nodes or []) if isinstance(node, dict)]
    if not compiled:
        return planned
    if not planned:
        return [dict(node) for node in compiled]
    llm_blob = _compact(
        " ".join(str(node.get("node_name") or "") for node in planned)
    )
    llm_semantic_blob = _compact(
        " ".join(
            str(node.get(field) or "")
            for node in planned
            for field in ("node_name", "instruction", "node_key_info", "source_body")
        )
    )

    def _bigrams(value: str) -> set[str]:
        compact = _compact(value)
        return {
            compact[index : index + 2]
            for index in range(max(0, len(compact) - 1))
        }

    def _covered(name: str, body: str = "") -> bool:
        core = _compact(_stage_core(name))
        if len(core) < 4:
            return True
        if core in llm_blob:
            return True
        evidence_pairs = _bigrams(body or name)
        planned_pairs = _bigrams(llm_semantic_blob)
        return bool(evidence_pairs) and (
            len(evidence_pairs & planned_pairs) / len(evidence_pairs) >= 0.72
        )

    extra = [
        dict(node)
        for node in compiled
        if not _covered(
            str(node.get("node_name") or ""),
            str(node.get("body") or node.get("instruction") or ""),
        )
    ]
    if not extra:
        return planned
    existing_ids = {
        str(node.get("node_id") or "")
        for node in planned
        if str(node.get("node_id") or "")
    }
    next_index = len(planned) + 1
    by_name = {
        str(node.get("node_name") or "").strip(): node
        for node in planned
        if str(node.get("node_name") or "").strip()
    }
    for node in extra:
        new_id = f"node_{next_index:03d}"
        while new_id in existing_ids:
            next_index += 1
            new_id = f"node_{next_index:03d}"
        node["node_id"] = new_id
        node["hierarchy_kind"] = "flat_source_lock"
        existing_ids.add(new_id)
        next_index += 1
        parent_name = str(node.get("parent_name") or "").strip()
        parent = by_name.get(parent_name)
        if parent:
            node["parent_node_id"] = str(parent.get("node_id") or "")
            cond = str(node.get("entry_condition") or node.get("node_name") or "进入对应子类")
            edges = [
                dict(item)
                for item in (parent.get("transitions") or [])
                if isinstance(item, dict)
            ]
            if not any(str(item.get("target_state_id") or "") == new_id for item in edges):
                edges.append(
                    {
                        "target_state_id": new_id,
                        "condition": cond[:80],
                        "source": "flat_compiler_evidence",
                    }
                )
                parent["transitions"] = edges
        planned.append(node)
        by_name[str(node.get("node_name") or "").strip()] = node
    return planned


def _negative_clause_for_name(
    core: str,
    term_body: str,
    negative_re: re.Pattern[str],
) -> str:
    """Match a node-name token (or its suffix) inside a failure/reject clause."""
    if len(core) < 2:
        return ""
    clauses = [part.strip() for part in re.split(r"[。；;，,、/]", term_body) if part.strip()]
    tokens = [core[i:] for i in range(len(core)) if len(core[i:]) >= 2]
    for token in tokens:
        for clause in clauses:
            if token in clause and negative_re.search(clause):
                return clause
    return ""


def _negative_exit_re() -> re.Pattern[str]:
    rejection = hierarchy_semantic_pattern(
        "rejection_pattern",
        r"(拒绝|婉拒|不接受|不同意|暂不办理)",
    )
    extra = str(graph_completion_settings().get("negative_exit_pattern") or "")
    parts = [part for part in (rejection, extra) if part]
    try:
        return re.compile("|".join(f"(?:{part})" for part in parts))
    except re.error:
        return re.compile(r"(失败|拒绝|未通过|升级)")


def _attach_explicit_enter_from_body(
    node: Dict[str, Any],
    by_name: List[tuple],
    upsert,
) -> None:
    """Use the source clause as condition when the body says 若A则进入B."""
    body = str(node.get("instruction") or node.get("node_key_info") or "")
    if not body or not _EXPLICIT_ENTER_RE.search(body):
        return
    clauses = [part.strip() for part in re.split(r"[。；;]", body) if part.strip()]
    for other_name, other_id in by_name:
        if other_id == str(node.get("node_id") or ""):
            continue
        core = _stage_core(other_name)
        if len(core) < 2:
            continue
        for clause in clauses:
            if core not in clause or not _EXPLICIT_ENTER_RE.search(clause):
                continue
            upsert(node, other_id, clause[:80])
            break


def attach_named_flat_negative_exits(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Wire fail/reject clauses onto existing terminal nodes. Never invent a close node."""
    if not nodes:
        return nodes
    negative_re = _negative_exit_re()
    terminals = [
        node
        for node in nodes
        if isinstance(node, dict) and node.get("is_end_state") is True
    ]
    if not terminals:
        return nodes
    id_set = {str(node.get("node_id") or "") for node in nodes if str(node.get("node_id") or "")}

    def _upsert(node: Dict[str, Any], target: str, condition: str) -> None:
        if not target or target not in id_set or target == str(node.get("node_id") or ""):
            return
        edges = [
            dict(item)
            for item in (node.get("transitions") or [])
            if isinstance(item, dict)
        ]
        if any(str(item.get("target_state_id") or "") == target for item in edges):
            node["transitions"] = edges
            return
        edges.append(
            {
                "target_state_id": target,
                "condition": condition[:80],
                "source": "named_flat_negative_exit",
            }
        )
        node["transitions"] = edges

    for terminal in terminals:
        term_id = str(terminal.get("node_id") or "")
        term_body = str(terminal.get("instruction") or terminal.get("node_key_info") or "")
        if not term_id or not negative_re.search(term_body):
            continue
        matched = False
        for node in nodes:
            if node is terminal or node.get("is_end_state") is True:
                continue
            core = _stage_core(str(node.get("node_name") or ""))
            hit = _negative_clause_for_name(core, term_body, negative_re)
            if not hit:
                continue
            _upsert(node, term_id, hit[:80])
            matched = True
        if matched:
            continue
        # No name-token hit: only the sequential predecessor gets the reject exit.
        idx = next(
            (i for i, node in enumerate(nodes) if str(node.get("node_id") or "") == term_id),
            -1,
        )
        if idx <= 0:
            continue
        prev = nodes[idx - 1]
        if prev.get("is_end_state") is True:
            continue
        clause = next(
            (
                part.strip()
                for part in re.split(r"[。；;，,]", term_body)
                if negative_re.search(part)
            ),
            "客户拒绝或流程终止，进入收口",
        )
        _upsert(prev, term_id, clause[:80])
    return nodes


def compile_flat_procedure_stages(
    procedure_text: str,
    *,
    max_stages: int = 16,
) -> List[Dict[str, Any]]:
    """Compile flat prose into source-backed stages, branches and terminal paths."""
    clauses = _split_clauses(procedure_text)
    if len(clauses) < 2:
        return []

    stages: List[Dict[str, Any]] = []
    overview: List[str] = []
    global_rules: List[str] = []

    for clause in clauses:
        if _GLOBAL_RULE_RE.search(clause):
            global_rules.append(clause)
            continue
        label = _source_stage_label(clause)
        if _SUMMARY_RE.search(clause) or (_CLASSIFY_RE.search(clause) and not label):
            overview.append(clause)
            continue

        has_handoff = bool(_HANDOFF_RE.search(clause))
        has_close = bool(_CLOSE_RE.search(clause))
        has_triage_handoff = bool(_TRIAGE_HANDOFF_RE.search(clause))
        has_triage_close = bool(_TRIAGE_CLOSE_RE.search(clause))
        is_triage_dual_exit = has_triage_handoff and has_triage_close

        explicit = _EXPLICIT_CONDITION_RE.match(clause)
        if explicit and not label and not is_triage_dual_exit:
            # 问题分类型 SOP 才把裸「若」升成顶层阶段；普通长叙述只保留为边证据。
            if _CLASSIFY_RE.search(procedure_text):
                condition = explicit.group("condition").strip()
                _append_stage(
                    stages,
                    name=_condition_name(condition),
                    body=clause,
                    role="business_branch",
                    condition=condition,
                )
            else:
                overview.append(clause)
            continue

        if label and not is_triage_dual_exit:
            parent_name = label
            condition = re.sub(r"(?:排查|处理|流程)$", "", label)
            _append_stage(
                stages,
                name=label,
                body=clause,
                role="business_branch",
                condition=condition,
            )
            for branch in _branch_segments(clause):
                if _compact(branch["condition"]) in _compact(label):
                    continue
                _append_stage(
                    stages,
                    name=branch["node_name"],
                    body=branch["body"],
                    role="branch_outcome",
                    condition=branch["condition"],
                    parent_name=parent_name,
                    level=2,
                )
            continue

        # 同一句里同时写「自助失败升级」和「已解决收尾」才拆两个排障终态。
        if is_triage_dual_exit:
            handoff_condition = "自助排查未解决"
            match = re.search(r"([^，,。；;]{2,36}?(?:无效|未解决|失败))时?", clause)
            if match:
                handoff_condition = match.group(1)
            _append_stage(
                stages,
                name="人工升级与工单",
                body=clause,
                role="terminal",
                condition=handoff_condition,
                terminal_class="handoff",
            )
            close_condition = "问题已解决"
            match = re.search(r"([^，,。；;]{2,24}?(?:已解决|解决后))", clause)
            if match:
                close_condition = match.group(1)
            _append_stage(
                stages,
                name="已解决礼貌收尾",
                body=clause,
                role="terminal",
                condition=close_condition,
                terminal_class="end",
            )
        elif not label and not has_handoff and not has_close:
            overview.append(clause)

    business_stage_count = sum(1 for stage in stages if stage.get("semantic_role") == "business_branch")
    asks_classify = bool(_CLASSIFY_RE.search(procedure_text))
    if asks_classify and (business_stage_count >= 2 or overview):
        classify_body = "；".join(overview) or "先根据原文确认问题类型，再进入对应处理分支。"
        stages.insert(
            0,
            {
                "node_name": "问题类型定位",
                "body": classify_body,
                "level": 1,
                "semantic_role": "classification",
                "entry_condition": "",
                "parent_name": "",
                "terminal_class": "",
                "hierarchy_kind": "flat_stage_compiler",
            },
        )

    if global_rules:
        rule_text = "；".join(global_rules)
        for stage in stages:
            if stage.get("semantic_role") in {"business_branch", "terminal"}:
                stage["body"] = f"{stage.get('body') or ''}；全局约束：{rule_text}"

    # Preserve every source-backed branch. max_stages is advisory, not a truncation limit.
    if len(stages) > max_stages:
        logger.warning(
            "sop_flat_stage_compiler: stages=%s exceeds advisory max=%s; preserve all source branches",
            len(stages),
            max_stages,
        )
    parent_positions: Dict[str, int] = {}
    top_index = 0
    child_counts: Dict[int, int] = {}
    for stage in stages:
        if int(stage.get("level") or 1) == 1:
            top_index += 1
            parent_positions[str(stage.get("node_name") or "")] = top_index
            stage["section_path"] = str(top_index)
        else:
            parent_index = parent_positions.get(str(stage.get("parent_name") or ""), max(1, top_index))
            child_counts[parent_index] = child_counts.get(parent_index, 0) + 1
            stage["section_path"] = f"{parent_index}.{child_counts[parent_index]}"

    if len(stages) < 3:
        return []
    return stages


def stages_to_skeleton_hint(stages: List[Dict[str, Any]]) -> str:
    """Render source-backed planning constraints for the flat-only LLM prompt."""
    if not stages:
        return ""
    lines = ["【Flat 来源阶段与分支草案（不得遗漏；不得改写成串行分支）】"]
    for stage in stages:
        condition = str(stage.get("entry_condition") or "").strip()
        parent = str(stage.get("parent_name") or "").strip()
        meta = []
        if condition:
            meta.append(f"入口条件={condition}")
        if parent:
            meta.append(f"父阶段={parent}")
        if stage.get("terminal_class"):
            meta.append(f"终态={stage.get('terminal_class')}")
        suffix = f"（{'；'.join(meta)}）" if meta else ""
        lines.append(f"- {stage.get('node_name')}{suffix}: {str(stage.get('body') or '')[:260]}")
    return "\n".join(lines) + "\n"


def flat_block_branch_contracts(manifest: Dict[str, Any] | None) -> List[Dict[str, Any]]:
    """Return flat block-enforced branch contracts (for Gate enforce gating)."""
    if not isinstance(manifest, dict):
        return []
    if str(manifest.get("source_mode") or "").strip().lower() == "hierarchy":
        return []
    return [
        req
        for req in (manifest.get("requirements") or [])
        if isinstance(req, dict)
        and req.get("type") == "branch"
        and str(req.get("enforcement") or "") == "block"
    ]
