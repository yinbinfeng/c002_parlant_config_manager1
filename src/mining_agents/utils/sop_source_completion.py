"""Detect missing SOP stage definitions and compile confirmed answers into source nodes."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence, Tuple

from .parlant_resume_seed import build_main_sop_backbone_from_markdown
from .sop_document_parser import classify_sop_structure, parse_sop_document
from .sop_requirement_manifest import (
    build_requirement_manifest,
    validate_journey_contract,
)


SOURCE_COMPLETION_PREFIX = "【需要补充流程】"

_ANSWER_LABELS = (
    "流程名称",
    "进入条件",
    "操作步骤",
    "异常处理",
    "完成标准",
    "后续处理",
)
_INTERNAL_TERM_RE = re.compile(
    r"(?:接口\s*[23]|Step\s*[38]|node[_\s-]*id|Journey|Guideline|Canned|Delta)",
    re.I,
)
_REFERENCE_RE = re.compile(
    r"(?:进入|转入|回到|返回|跳转到|继续(?:后续)?|则进入)\s*"
    r"(?P<label>节点\s*\d+(?:\.\d+){0,4}(?:\s*[：:]\s*[^，,；;。\n]{2,80})?)"
)
_REFERENCE_NUMBER_RE = re.compile(r"节点\s*(?P<number>\d+(?:\.\d+){0,4})")
_ROUTED_NUMBER_RE = re.compile(
    r"(?:进入|转入|回到|返回|跳转到|则进入|->|→)\s*"
    r"(?:节点\s*)?(?P<number>\d+(?:\.\d+){0,4})"
)
_ROUTED_NAMED_RE = re.compile(
    r"(?:进入|转入|回到|返回|跳转到|跳转)\s*"
    r"(?P<name>[^，,；;。\n→]{2,60}?(?:流程|阶段|环节))"
)
_EXPLICIT_END_RE = re.compile(
    r"(?:结束(?:本次|当前|该)?(?:流程|服务|通话|对话)?|终止(?:流程|服务|通话)?|"
    r"完成(?:本次|当前|该)?(?:流程|服务)|挂机|转交|转由|移交|人工处理)"
)
_CONTEXTUAL_ROUTE_SUFFIX_RE = re.compile(r"^\s*(?:后|中|时|期间|过程(?:中)?)")
_GENERIC_STAGE_WORD_RE = re.compile(
    r"^(?:主|整体|完整|当前|原|业务)?(?:办理|办单|处理|操作)?(?:流程|阶段|环节)$"
)
_STAGE_NOISE_RE = re.compile(
    r"(?:流程|阶段|环节|步骤|节点|操作|办理|处理|话术|S\d+(?:\.\d+)*)",
    re.I,
)


def _stringify_source_completion_answer(answer: Any) -> str:
    if not isinstance(answer, dict):
        return str(answer or "").strip()
    aliases = {
        "流程名称": ("流程名称", "stage_name"),
        "进入条件": ("进入条件", "entry_condition"),
        "操作步骤": ("操作步骤", "steps"),
        "异常处理": ("异常处理", "exception_handling"),
        "完成标准": ("完成标准", "completion_criteria"),
        "后续处理": ("后续处理", "next_stage"),
    }
    values: Dict[str, Any] = {}
    for label, keys in aliases.items():
        values[label] = next(
            (answer.get(key) for key in keys if answer.get(key) not in (None, "")),
            "",
        )
    lines: List[str] = []
    for label in _ANSWER_LABELS:
        value = values.get(label)
        if label == "操作步骤":
            steps = value if isinstance(value, list) else [value] if value else []
            lines.append(f"{label}：")
            for index, step in enumerate(steps, start=1):
                if not str(step).strip():
                    continue
                cleaned = re.sub(r"^\s*\d+[.)、]\s*", "", str(step)).strip()
                lines.append(f"{index}. {cleaned}")
        else:
            lines.append(f"{label}：{str(value or '').strip()}")
    return "\n".join(lines).strip()


def is_source_completion_question(question: Any) -> bool:
    return str(question or "").strip().startswith(SOURCE_COMPLETION_PREFIX)


def _clean_reference(evidence: str) -> str:
    text = str(evidence or "").strip()
    match = _REFERENCE_RE.search(text)
    if match:
        return match.group("label").strip()
    number = _REFERENCE_NUMBER_RE.search(text)
    if number:
        return number.group(0).strip()
    routed = _ROUTED_NUMBER_RE.search(text)
    if routed:
        return f"节点{routed.group('number')}"
    named = _ROUTED_NAMED_RE.search(text)
    return named.group("name").strip() if named else text[:120]


def _stage_name(reference: str) -> str:
    value = str(reference or "").strip()
    if "：" in value or ":" in value:
        value = re.split(r"[：:]", value, maxsplit=1)[1].strip()
    return re.sub(
        r"^(?:->|→)?\s*(?:进入|转入|回到|返回|跳转到|跳转|继续)\s*",
        "",
        value,
    ).strip()


def _compact_stage_name(value: Any) -> str:
    return re.sub(r"[\s：:，,。；;（）()“”‘’'\"]", "", str(value or "")).lower()


def _is_contextual_named_reference(evidence: str) -> bool:
    """Return true for narrative context such as 'after entering the flow'."""

    text = str(evidence or "")
    match = _ROUTED_NAMED_RE.search(text)
    return bool(match and _CONTEXTUAL_ROUTE_SUFFIX_RE.match(text[match.end() :]))


def _dedupe_named_reference_scopes(
    references: Sequence[Dict[str, str]],
) -> List[Dict[str, str]]:
    """Prefer a concrete named reference over its generic umbrella suffix."""

    items = [dict(item) for item in references if isinstance(item, dict)]
    named = [
        (_compact_stage_name(item.get("stage_name") or item.get("reference")), item)
        for item in items
        if not _REFERENCE_NUMBER_RE.search(str(item.get("reference") or ""))
    ]
    output: List[Dict[str, str]] = []
    for item in items:
        name = _compact_stage_name(item.get("stage_name") or item.get("reference"))
        is_generic_suffix = bool(
            name
            and (
                _GENERIC_STAGE_WORD_RE.fullmatch(name)
                or (
                    len(name) <= 6
                    and name.endswith(("流程", "阶段", "环节"))
                )
            )
        )
        if is_generic_suffix and any(
            other_name != name
            and len(other_name) > len(name)
            and other_name.endswith(name)
            for other_name, _other in named
        ):
            continue
        output.append(item)
    return output


def _source_manifest(sop_text: str) -> Dict[str, Any]:
    document = parse_sop_document(str(sop_text or ""))
    mode = classify_sop_structure(document.nodes)
    backbone = build_main_sop_backbone_from_markdown(document.normalized_markdown)
    return build_requirement_manifest(
        document.procedure_text or str(sop_text or ""),
        source_mode=mode,
        nodes=backbone.get("main_sop_nodes") or document.nodes,
        parse_diagnostics=document.parse_diagnostics,
    )


def missing_stage_references(sop_text: str) -> List[Dict[str, str]]:
    """Return unique source references whose target stage has no definition."""
    document = parse_sop_document(str(sop_text or ""))
    declared_sections = {
        str(node.get("section_path") or "").strip()
        for node in document.nodes
        if isinstance(node, dict) and str(node.get("section_path") or "").strip()
    }
    procedure = document.procedure_text or str(sop_text or "")
    # Direct route scanning is only for the original free-form SOP. Once the
    # document is normalized, node_key_info contains explanatory prose such as
    # "进入本流程" which must not be reinterpreted as a new missing reference.
    direct_scan_text = "" if document.source_format == "step1_markdown" else procedure
    declared_names = {
        re.sub(r"[\s：:，,。；;（）()]", "", match.group("name"))
        for line in procedure.splitlines()
        for match in [
            re.match(
                r"^\s*节点\s*\d+(?:\.\d+)*(?:\s*[:：]\s*|\s+)"
                r"(?P<name>[^，,；;。\n]{2,60})",
                line,
            )
        ]
        if match
    }
    if document.source_format == "step1_markdown":
        declared_names.update(
            re.sub(
                r"[\s：:，,。；;（）()]",
                "",
                re.sub(
                    r"^节点\s*\d+(?:\.\d+)*\s*[：:]?\s*",
                    "",
                    str(node.get("node_name") or ""),
                ),
            )
            for node in document.nodes
            if isinstance(node, dict) and str(node.get("node_name") or "").strip()
        )
    manifest = _source_manifest(sop_text)
    output: List[Dict[str, str]] = []
    seen: set[str] = set()
    for match in _ROUTED_NUMBER_RE.finditer(direct_scan_text):
        number = match.group("number")
        key = f"node:{number}"
        if number in declared_sections or key in seen:
            continue
        seen.add(key)
        reference = f"节点{number}"
        output.append(
            {
                "reference": reference,
                "stage_name": reference,
                "source_node_id": "",
                "evidence": match.group(0),
            }
        )
    for match in _ROUTED_NAMED_RE.finditer(direct_scan_text):
        name = str(match.group("name") or "").strip()
        if _REFERENCE_NUMBER_RE.search(name):
            continue
        compact_name = re.sub(r"[\s：:，,。；;（）()]", "", name)
        if _CONTEXTUAL_ROUTE_SUFFIX_RE.match(direct_scan_text[match.end() :]):
            continue
        if compact_name in {
            "下一流程",
            "后续流程",
            "对应流程",
            "相应流程",
            "本流程",
            "当前流程",
            "原业务流程",
        }:
            continue
        if any(
            compact_name == declared
            or compact_name in declared
            or declared in compact_name
            for declared in declared_names
            if len(declared) >= 4
        ):
            continue
        key = f"named:{compact_name.lower()}"
        if not compact_name or key in seen:
            continue
        seen.add(key)
        output.append(
            {
                "reference": name,
                "stage_name": name,
                "source_node_id": "",
                "evidence": match.group(0),
            }
        )
    for item in manifest.get("semantic_diagnostics") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("code") or "").upper() not in {
            "UNRESOLVED_STAGE_REFERENCE",
            "MISSING_REFERENCED_STAGE",
        }:
            continue
        evidence = str(item.get("evidence") or "").strip()
        if _is_contextual_named_reference(evidence):
            continue
        reference = _clean_reference(evidence)
        number_match = _REFERENCE_NUMBER_RE.search(reference)
        if not number_match:
            number_match = _ROUTED_NUMBER_RE.search(reference)
        # Numbered references are authoritative. Display-name drift such as
        # "operation flow" versus "handling flow" must not create a fake gap.
        if number_match and number_match.group("number") in declared_sections:
            continue
        key = (
            f"node:{number_match.group('number')}"
            if number_match
            else re.sub(r"\s+", "", reference).lower()
        )
        if not number_match:
            compact_reference = re.sub(r"[\s：:，,。；;（）()]", "", reference).lower()
            if any(
                existing.startswith("named:")
                and (
                    existing.removeprefix("named:") in compact_reference
                    or compact_reference in existing.removeprefix("named:")
                )
                for existing in seen
            ):
                continue
        if not reference or key in seen:
            continue
        seen.add(key)
        output.append(
            {
                "reference": reference,
                "stage_name": _stage_name(reference),
                "source_node_id": str(item.get("node_id") or ""),
                "evidence": evidence,
            }
        )
    return _dedupe_named_reference_scopes(output)


def source_completion_question(reference: Dict[str, str]) -> Dict[str, str]:
    stage_name = str(reference.get("stage_name") or reference.get("reference") or "该流程")
    return {
        "question": (
            f"{SOURCE_COMPLETION_PREFIX}{stage_name}的进入条件、执行动作和处理去向是什么？"
        ),
        "answer": "",
    }


def build_source_completion_questions(sop_text: str) -> List[Dict[str, str]]:
    return [source_completion_question(item) for item in missing_stage_references(sop_text)]


def build_unmaterialized_terminal_branch_questions(
    source_sop: str,
    normalized_sop: str,
) -> List[Dict[str, str]]:
    """Expose explicit source terminal branches that are missing from Step2 edges.

    This check is limited to structurally parsed SOPs. It uses the existing
    source contract manifest and only emits a clarification pair when an
    evidence-backed handoff/end/appointment outcome has no matching route in
    the normalized document.
    """
    source_document = parse_sop_document(str(source_sop or ""))
    if classify_sop_structure(source_document.nodes) != "hierarchy":
        return []

    planned_document = parse_sop_document(str(normalized_sop or ""))
    if not source_document.nodes or not planned_document.nodes:
        return []

    try:
        manifest = build_requirement_manifest(
            source_document.procedure_text,
            source_mode="hierarchy",
            nodes=source_document.nodes,
            parse_diagnostics=source_document.parse_diagnostics,
        )
        audit = validate_journey_contract(
            {"sop_states": planned_document.nodes},
            manifest,
        )
    except Exception:
        return []

    requirements = {
        str(item.get("requirement_id") or ""): item
        for item in (manifest.get("requirements") or [])
        if isinstance(item, dict)
        and str(item.get("type") or "") == "branch"
        and str(item.get("expected_terminal_class") or "")
        in {"handoff", "appointment", "reject", "end"}
    }
    source_nodes = {
        str(node.get("node_id") or ""): node
        for node in source_document.nodes
        if isinstance(node, dict) and str(node.get("node_id") or "")
    }
    planned_nodes = {
        str(node.get("node_id") or ""): node
        for node in planned_document.nodes
        if isinstance(node, dict) and str(node.get("node_id") or "")
    }
    action_by_class = {
        "handoff": "转人工处理",
        "appointment": "进入预约办理",
        "reject": "结束当前流程",
        "end": "结束当前流程",
    }
    questions: List[Dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for issue in audit.get("blockers") or []:
        if not isinstance(issue, dict):
            continue
        if str(issue.get("code") or "") not in {
            "BRANCH_MISSING",
            "TERMINAL_CLASS_MISMATCH",
        }:
            continue
        requirement_id = str(issue.get("requirement_id") or "")
        requirement = requirements.get(requirement_id)
        if not requirement:
            continue
        condition = str(requirement.get("condition") or issue.get("expected_condition") or "").strip()
        terminal_class = str(requirement.get("expected_terminal_class") or "").strip()
        if not condition or terminal_class not in action_by_class:
            continue
        planned_source = planned_nodes.get(str(requirement.get("from_node_id") or "")) or {}
        if any(
            str(edge.get("source") or "") == "sop_explicit_terminal_branch"
            and str(
                (planned_nodes.get(str(edge.get("target_state_id") or "")) or {}).get(
                    "semantic_terminal_class"
                )
                or (planned_nodes.get(str(edge.get("target_state_id") or "")) or {}).get(
                    "control_type"
                )
                or ""
            ) == terminal_class
            for edge in (planned_source.get("transitions") or [])
            if isinstance(edge, dict)
        ):
            continue
        source_node = source_nodes.get(str(requirement.get("from_node_id") or "")) or {}
        node_name = str(
            requirement.get("from_ref")
            or source_node.get("node_name")
            or "当前节点"
        ).strip()
        key = (node_name, condition)
        if key in seen:
            continue
        seen.add(key)
        action = action_by_class[terminal_class]
        questions.append(
            {
                "question": (
                    f"【需要确认分支】在「{node_name}」中，{condition}时，"
                    f"是否应{action}？"
                ),
                "answer": f"按原文，{condition}时{action}。",
            }
        )
    return questions


def fallback_source_completion_answer(question: str) -> str:
    stage_name = str(question or "").replace(SOURCE_COMPLETION_PREFIX, "", 1)
    stage_name = re.split(
        r"的(?:完整处理流程是什么|进入条件、执行动作和处理去向是什么)",
        stage_name,
        maxsplit=1,
    )[0].strip()
    return (
        f"流程名称：{stage_name or '待补充流程'}\n"
        "进入条件：满足原流程所列进入条件。\n"
        "操作步骤：\n"
        "1. 确认当前状态并执行该流程的必要动作。\n"
        "异常处理：无法继续时转交人工。\n"
        "完成标准：用户确认或系统显示完成。\n"
        "后续处理：完成上述操作并确认结果后，结束本流程。"
    )


def _has_explicit_next_stage(parsed: Dict[str, Any]) -> bool:
    value = str(parsed.get("next_stage") or "").strip()
    return bool(_REFERENCE_NUMBER_RE.search(value) or _EXPLICIT_END_RE.search(value))


def _resolve_next_stage_target(
    next_stage: str,
    nodes: Sequence[Dict[str, Any]],
    *,
    self_section: str,
) -> Dict[str, str]:
    match = _REFERENCE_NUMBER_RE.search(str(next_stage or ""))
    if not match:
        return {}
    target_number = match.group("number")
    for node in nodes:
        if not isinstance(node, dict):
            continue
        section = str(node.get("section_path") or "").strip()
        label_blob = " ".join(
            str(node.get(key) or "") for key in ("node_name", "title")
        )
        label_match = _REFERENCE_NUMBER_RE.search(label_blob)
        if target_number == self_section:
            continue
        if section == target_number or (
            label_match and label_match.group("number") == target_number
        ):
            return {
                "node_id": str(node.get("node_id") or "").strip(),
                "section_path": section,
            }
    return {}


def _next_stage_routes(
    next_stage: str,
    nodes: Sequence[Dict[str, Any]],
    *,
    self_section: str,
) -> List[Dict[str, str]]:
    """Resolve conditional next-stage prose to existing source nodes."""
    clauses = [
        clause.strip()
        for clause in re.split(r"[；;。\n]+", str(next_stage or ""))
        if clause.strip()
    ]
    routes: Dict[str, Dict[str, str]] = {}
    for clause in clauses:
        matched_targets: List[Dict[str, str]] = []
        numeric_target = _resolve_next_stage_target(
            clause,
            nodes,
            self_section=self_section,
        )
        if numeric_target:
            matched_targets.append(numeric_target)
        compact_clause = re.sub(r"[\s“”‘’'\"]+", "", clause)
        for node in nodes:
            if not isinstance(node, dict):
                continue
            section = str(node.get("section_path") or "").strip()
            if section == self_section:
                continue
            name = str(node.get("node_name") or node.get("title") or "").strip()
            name = re.sub(r"^节点\s*\d+(?:\.\d+)*\s*[：:]?\s*", "", name)
            compact_name = re.sub(r"[\s“”‘’'\"]+", "", name)
            node_id = str(node.get("node_id") or "").strip()
            if node_id and len(compact_name) >= 4 and compact_name in compact_clause:
                matched_targets.append({"node_id": node_id, "section_path": section})
        for target in matched_targets:
            target_id = target.get("node_id") or ""
            if not target_id:
                continue
            condition = re.split(
                r"(?:，|,)?\s*(?:进入|转入|回到|返回)",
                clause,
                maxsplit=1,
            )[0]
            condition = re.sub(r"^(?:如果|若|当)\s*", "", condition).strip(" ，,")
            if not condition:
                condition = "当前流程完成且满足后续处理条件"
            existing = routes.get(target_id)
            if existing:
                existing["condition"] = (
                    f"{existing['condition']}；或{condition}"
                    if condition not in existing["condition"]
                    else existing["condition"]
                )
            else:
                routes[target_id] = {
                    **target,
                    "condition": condition,
                }
    return list(routes.values())


def _stage_name_anchors(value: Any) -> List[str]:
    """Extract stable lexical anchors from a source node display name."""

    text = re.sub(r"^节点\s*\d+(?:\.\d+)*\s*[：:]?\s*", "", str(value or ""))
    text = re.sub(r"^S\d+(?:\.\d+)*\s*", "", text, flags=re.I)
    compact = _compact_stage_name(text)
    cleaned = _STAGE_NOISE_RE.sub("", compact)
    anchors = [cleaned] if len(cleaned) >= 2 else []
    reduced = re.sub(r"(?:入口|页面|状态|结果|服务|功能)$", "", cleaned)
    if len(reduced) >= 2:
        anchors.append(reduced)
    for part in re.split(r"(?:或者|或|以及|和|并)", text):
        part_clean = _STAGE_NOISE_RE.sub("", _compact_stage_name(part))
        if len(part_clean) >= 2:
            anchors.append(part_clean)
        reduced_part = re.sub(r"(?:入口|页面|状态|结果|服务|功能)$", "", part_clean)
        if len(reduced_part) >= 2:
            anchors.append(reduced_part)
    return list(dict.fromkeys(anchor for anchor in anchors if anchor))


def _conditional_step_routes(
    steps: Sequence[Any],
    nodes: Sequence[Dict[str, Any]],
    *,
    self_section: str,
) -> List[Dict[str, str]]:
    """Compile observable status clauses in a completion answer into routes."""

    candidates: List[Tuple[int, Dict[str, Any], List[str]]] = []
    for order, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        section = str(node.get("section_path") or "").strip()
        node_id = str(node.get("node_id") or "").strip()
        if not node_id or section == self_section:
            continue
        anchors = _stage_name_anchors(node.get("node_name") or node.get("title"))
        if anchors:
            candidates.append((order, node, anchors))

    routes: Dict[str, Dict[str, str]] = {}
    for raw_step in steps:
        step = str(raw_step or "").strip()
        match = re.match(r"^(?:如果|若|当)\s*(?P<condition>[^，,；;。]{3,160})", step)
        if not match:
            continue
        condition = match.group("condition").strip()
        compact_condition = _compact_stage_name(condition)
        matches: List[Tuple[int, int, Dict[str, Any], str]] = []
        for order, node, anchors in candidates:
            hit = [anchor for anchor in anchors if anchor in compact_condition]
            if not hit:
                continue
            best_anchor = max(hit, key=len)
            matches.append((len(best_anchor), order, node, best_anchor))
        if not matches:
            continue
        best_score = max(score for score, _order, _node, _anchor in matches)
        selected = [item for item in matches if item[0] == best_score]
        # A condition may explicitly enumerate several mutually exclusive page
        # states. Keep every equally specific match; otherwise choose the first
        # source node to avoid fanning out on generic words.
        if len(selected) > 1 and not re.search(r"(?:或|分别|以下|包括)", condition):
            selected = [min(selected, key=lambda item: item[1])]
        for _score, _order, node, anchor in selected:
            target_id = str(node.get("node_id") or "").strip()
            if not target_id:
                continue
            node_name = re.sub(
                r"^节点\s*\d+(?:\.\d+)*\s*[：:]?\s*|^S\d+(?:\.\d+)*\s*",
                "",
                str(node.get("node_name") or node.get("title") or ""),
                flags=re.I,
            ).strip()
            route_condition = condition
            if len(selected) > 1:
                route_condition = f"用户明确表示当前页面或业务状态为「{node_name}」"
            routes.setdefault(
                target_id,
                {
                    "node_id": target_id,
                    "section_path": str(node.get("section_path") or ""),
                    "condition": route_condition,
                    "source": "source_completion_step_route",
                },
            )
    return list(routes.values())


def _completion_routes(
    parsed: Dict[str, Any],
    nodes: Sequence[Dict[str, Any]],
    *,
    self_section: str,
) -> List[Dict[str, str]]:
    routes = _next_stage_routes(
        str(parsed.get("next_stage") or ""),
        nodes,
        self_section=self_section,
    )
    by_target = {str(item.get("node_id") or ""): dict(item) for item in routes}
    for item in _conditional_step_routes(
        parsed.get("steps") or [],
        nodes,
        self_section=self_section,
    ):
        by_target.setdefault(str(item.get("node_id") or ""), item)
    return [item for key, item in by_target.items() if key]


async def fill_source_completion_answers(
    agent: Any,
    questions: Sequence[Dict[str, str]],
    *,
    procedure_text: str,
    reference_text: str,
    business_desc: str,
    business_scenario: str,
) -> List[Dict[str, str]]:
    items = [dict(item) for item in questions if isinstance(item, dict)]
    if not items:
        return []
    prompt = (
        "你是业务流程补全助手。请为每个缺失流程生成简短、可供用户修改的推荐答案。\n"
        "用户可见内容只能使用业务语言，不得出现接口编号、内部步骤名称、节点ID或英文实现术语。\n"
        "答案必须严格使用以下六段标签，每段都非空：流程名称、进入条件、操作步骤、异常处理、完成标准、后续处理。\n"
        "答案只保留进入条件、具体动作、客户反馈或系统结果对应的去向；六段文字均应简短，不复述原流程。\n"
        "操作步骤必须编号，通常一到两步，每步写明具体动作和可观察的完成信号。\n"
        "完成信号应是坐席或系统已完成的动作；原文未要求时，不要把客户沉默、无新增问题、无异议或无反对意见作为完成前提。\n"
        "若原业务流程明确该阶段终止，不要新增终止之后的回跳、追问或其他客户反馈分支。\n"
        "后续处理必须明确写出进入业务流程中已存在的哪个节点，或明确写出结束、挂机、转交人工等终止方式；禁止写“进入后续环节”等模糊表述。\n"
        "优先使用业务流程和参考资料中的事实；不得编造价格、政策、具体系统名称、按钮名称或时限。\n"
        "只输出JSON数组，元素只包含question和answer，question必须与输入完全一致。\n\n"
        f"业务描述：{business_desc}\n业务场景：{business_scenario}\n\n"
        f"业务流程：\n{str(procedure_text or '')[:9000]}\n\n"
        f"参考资料：\n{str(reference_text or '')[:4000] or '无'}\n\n"
        f"问题：\n{json.dumps(items, ensure_ascii=False, indent=2)}"
    )
    answers: Dict[str, str] = {}
    if agent is not None and getattr(agent, "call_llm", None):
        try:
            raw = await agent.call_llm(prompt, {"ui_mode": True})
            text = str(raw or "").strip()
            start, end = text.find("["), text.rfind("]")
            parsed = json.loads(text[start : end + 1]) if 0 <= start < end else []
            for row in parsed if isinstance(parsed, list) else []:
                if isinstance(row, dict):
                    answers[str(row.get("question") or "").strip()] = (
                        _stringify_source_completion_answer(row.get("answer"))
                    )
        except Exception:
            answers = {}
    output: List[Dict[str, str]] = []
    for item in items:
        question = str(item.get("question") or "").strip()
        answer = answers.get(question) or fallback_source_completion_answer(question)
        parsed_answer = parse_source_completion_answer(answer)
        if (
            parsed_answer.get("missing_fields")
            or not _has_explicit_next_stage(parsed_answer)
            or _INTERNAL_TERM_RE.search(answer)
        ):
            answer = fallback_source_completion_answer(question)
        output.append({"question": question, "answer": answer})

    # Validate the recommended answers with the same compiler API3 uses.  This
    # keeps the public question/answer shape unchanged while preventing Step2
    # from returning an answer that cannot actually close its source gap.
    augmented, audit = apply_source_completion_answers(procedure_text, output)
    remaining = missing_stage_references(augmented)
    if audit.get("applied") != len(items) or remaining:
        remaining_names = {
            str(item.get("stage_name") or item.get("reference") or "").strip()
            for item in remaining
            if isinstance(item, dict)
        }
        repaired: List[Dict[str, str]] = []
        for item in output:
            question = str(item.get("question") or "").strip()
            should_fallback = not remaining_names or any(
                name and name in question for name in remaining_names
            )
            repaired.append(
                {
                    "question": question,
                    "answer": (
                        fallback_source_completion_answer(question)
                        if should_fallback
                        else str(item.get("answer") or "")
                    ),
                }
            )
        retry_augmented, retry_audit = apply_source_completion_answers(
            procedure_text,
            repaired,
        )
        if (
            retry_audit.get("applied") == len(items)
            and not missing_stage_references(retry_augmented)
        ):
            output = repaired
    return output


def parse_source_completion_answer(answer: Any) -> Dict[str, Any]:
    text = _stringify_source_completion_answer(answer)
    result: Dict[str, Any] = {"steps": []}
    for index, label in enumerate(_ANSWER_LABELS):
        following = _ANSWER_LABELS[index + 1 :]
        if following:
            boundary = "|".join(
                re.escape(item) + r"\s*[：:]" for item in following
            )
            expression = (
                re.escape(label)
                + r"\s*[：:]\s*(.*?)(?=(?:"
                + boundary
                + r")|\Z)"
            )
        else:
            expression = re.escape(label) + r"\s*[：:]\s*(.*)\Z"
        pattern = re.compile(expression, re.S)
        match = pattern.search(text)
        value = match.group(1).strip() if match else ""
        if label == "操作步骤":
            result["steps"] = [
                re.sub(r"^\s*\d+[.)、]\s*", "", line).strip()
                for line in value.splitlines()
                if re.match(r"^\s*\d+[.)、]", line) and line.strip()
            ]
        else:
            key = {
                "流程名称": "stage_name",
                "进入条件": "entry_condition",
                "异常处理": "exception_handling",
                "完成标准": "completion_criteria",
                "后续处理": "next_stage",
            }[label]
            result[key] = value
    missing = [
        key
        for key in (
            "stage_name",
            "entry_condition",
            "steps",
            "exception_handling",
            "completion_criteria",
            "next_stage",
        )
        if not result.get(key)
    ]
    result["missing_fields"] = missing
    return result


def apply_source_completion_answers(
    sop_text: str,
    questions: Sequence[Dict[str, Any]],
) -> Tuple[str, Dict[str, Any]]:
    """Append confirmed source-completion answers as structured SOP definitions."""
    rows = [
        item
        for item in questions or []
        if isinstance(item, dict) and is_source_completion_question(item.get("question"))
    ]
    if not rows:
        return str(sop_text or ""), {"applied": 0, "issues": []}
    unresolved = missing_stage_references(sop_text)
    if not unresolved:
        return str(sop_text or ""), {"applied": 0, "issues": []}
    document = parse_sop_document(str(sop_text or ""))
    base = document.normalized_markdown or str(sop_text or "")
    existing_ids = {
        str(node.get("node_id") or "") for node in document.nodes if isinstance(node, dict)
    }
    blocks: List[str] = []
    issues: List[Dict[str, Any]] = []
    plans: List[Dict[str, Any]] = []
    next_identifier = 1
    for index, row in enumerate(rows, start=1):
        parsed = parse_source_completion_answer(row.get("answer"))
        if parsed["missing_fields"]:
            auto_completed_fields = list(parsed["missing_fields"])
            fallback = parse_source_completion_answer(
                fallback_source_completion_answer(str(row.get("question") or ""))
            )
            for field in auto_completed_fields:
                parsed[field] = fallback.get(field)
            parsed["missing_fields"] = [
                field for field in auto_completed_fields if not parsed.get(field)
            ]
            issues.append(
                {
                    "question": str(row.get("question") or ""),
                    "auto_completed_fields": auto_completed_fields,
                }
            )
            if parsed["missing_fields"]:
                continue
        if not _has_explicit_next_stage(parsed):
            parsed["next_stage"] = "完成上述操作并确认结果后，结束本流程。"
            issues.append(
                {
                    "question": str(row.get("question") or ""),
                    "auto_completed_fields": ["next_stage"],
                }
            )
        question = str(row.get("question") or "")
        matching_reference = next(
            (
                item
                for item in unresolved
                if str(item.get("stage_name") or "") in question
                or str(item.get("stage_name") or "")
                in str(parsed.get("stage_name") or "")
            ),
            None,
        )
        if matching_reference is None:
            issues.append(
                {
                    "question": question,
                    "missing_fields": ["matching_missing_stage"],
                }
            )
            continue
        number_match = _REFERENCE_NUMBER_RE.search(
            matching_reference.get("reference") or ""
        )
        reference_number = number_match.group("number") if number_match else ""
        node_id = f"node_source_completion_{next_identifier:03d}"
        while node_id in existing_ids:
            next_identifier += 1
            node_id = f"node_source_completion_{next_identifier:03d}"
        existing_ids.add(node_id)
        next_identifier += 1
        section = reference_number or f"90.{index}"
        canonical_stage_name = str(
            matching_reference.get("stage_name")
            or parsed.get("stage_name")
            or "待补充流程"
        ).strip()
        node_name = (
            f"节点{reference_number}：{canonical_stage_name}"
            if reference_number
            else canonical_stage_name
        )
        plans.append(
            {
                "parsed": parsed,
                "section": section,
                "node_id": node_id,
                "node_name": node_name,
            }
        )

    route_nodes = [
        *document.nodes,
        *[
            {
                "node_id": plan["node_id"],
                "node_name": plan["node_name"],
                "title": plan["node_name"],
                "section_path": plan["section"],
            }
            for plan in plans
        ],
    ]
    for plan in plans:
        parsed = plan["parsed"]
        section = str(plan["section"])
        node_id = str(plan["node_id"])
        node_name = str(plan["node_name"])
        next_routes = _completion_routes(
            parsed,
            route_nodes,
            self_section=section,
        )
        terminal_next_stage = bool(
            _EXPLICIT_END_RE.search(str(parsed.get("next_stage") or ""))
        ) and not next_routes
        details = "；".join(
            [
                f"流程名称：{parsed['stage_name']}",
                f"进入条件：{parsed['entry_condition']}",
                "操作步骤：" + "；".join(
                    f"{step_index}. {step}"
                    for step_index, step in enumerate(parsed["steps"], start=1)
                ),
                f"异常处理：{parsed['exception_handling']}",
                f"完成标准：{parsed['completion_criteria']}",
                f"后续处理：{parsed['next_stage']}",
            ]
        )
        blocks.append(
            "\n".join(
                [
                    f"## {section}. {node_name}",
                    f"- node_name: {node_name}",
                    f"- node_id: `{node_id}`",
                    f"- section_path: `{section}`",
                    "- level: 1",
                    "- hierarchy_kind: `source_completion`",
                    *(
                        [
                            "- transitions_json: "
                            + json.dumps(
                                [
                                    {
                                        "target_state_id": route["node_id"],
                                        "condition": route["condition"],
                                        "source": str(
                                            route.get("source")
                                            or "source_completion_explicit_next"
                                        ),
                                    }
                                    for route in next_routes
                                ],
                                ensure_ascii=False,
                                separators=(",", ":"),
                            )
                        ]
                        if next_routes
                        else []
                    ),
                    *(["- is_end_state: true"] if terminal_next_stage else []),
                    f"- node_key_info: {details}",
                ]
            )
        )
    if not blocks:
        return str(sop_text or ""), {"applied": 0, "issues": issues}
    augmented = base.rstrip() + "\n\n" + "\n\n".join(blocks) + "\n"
    return augmented, {"applied": len(blocks), "issues": issues}


__all__ = [
    "SOURCE_COMPLETION_PREFIX",
    "apply_source_completion_answers",
    "build_source_completion_questions",
    "fill_source_completion_answers",
    "is_source_completion_question",
    "missing_stage_references",
    "parse_source_completion_answer",
]
