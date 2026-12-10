"""Procedure 文本的 LLM 主流程骨架规划。

默认仅对**无层级格式**的扁平 Procedure 启用 LLM；
已识别编号/层级格式的 SOP 走确定性格式解析，避免折叠丢细节。
阈值与开关来自 ``system_config.sop_skeleton``。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from json_repair import repair_json

from .context_signal_catalog import render_mining_prompt
from .journey_quality_config import sop_skeleton_settings
from .logger import logger
from .sop_document_parser import (
    SopDocument,
    build_normalized_markdown,
    parse_sop_document,
)


class SopSkeletonQualityError(ValueError):
    """No source-complete SOP skeleton could be produced for confirmation."""

    def __init__(self, quality: Dict[str, Any]):
        self.quality = dict(quality or {})
        super().__init__("sop skeleton quality gate failed")


def should_plan_sop_skeleton_via_llm(doc: SopDocument | None) -> bool:
    """是否启用 LLM 骨架规划。

    - 有格式层级（``hierarchy_detected=True``）→ 不走 LLM，用确定性格式解析
    - 无格式且正文够长 → 走 LLM
    """
    if doc is None:
        return False
    settings = sop_skeleton_settings()
    if doc.source_format in set(settings["skip_source_formats"]):
        return False
    # 有编号/层级格式：一律不走 LLM
    if doc.hierarchy_detected:
        return False
    # A complete numbered Markdown SOP already defines the business stages.
    # Some API3 wrappers strip the heading metadata before this check, so use
    # the raw procedure as a second source of truth. Replanning such a document
    # turns action/script/branch paragraphs into extra runtime states and breaks
    # the source node scopes.
    procedure_for_shape = str(doc.procedure_text or "")
    numbered_sections = re.findall(
        r"(?m)^\s*##\s+\d{1,3}\.\s+\S+", procedure_for_shape
    )
    complete_node_markers = sum(
        1
        for marker in ("执行动作", "固定话术", "处理分支")
        if marker in procedure_for_shape
    )
    if len(numbered_sections) >= 2 and complete_node_markers >= 2:
        return False
    # A source-backed flat sequence already has stable stage boundaries.
    # Replanning it can turn outcome labels into invented runtime stages.
    if bool((doc.parse_diagnostics or {}).get("flat_sequence_eligible")) and not bool(
        (doc.parse_diagnostics or {}).get("replanned_serialized_outcomes")
    ):
        return False
    procedure = str(doc.procedure_text or "").strip()
    if len(procedure) < int(settings["min_procedure_chars"]):
        return False
    return True


def evaluate_flat_skeleton_candidate(
    procedure_text: str,
    nodes: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Decide whether a flat candidate is strong enough to freeze as topology.

    Prefer explicit source-unit links and audited ``source_evidence``.  A flat
    clause may legitimately be split across several Journey states, so the
    semantic fallback also measures the union of all node evidence instead of
    requiring one generated node to reproduce the whole source clause.
    """
    from .sop_document_parser import extract_flat_source_units

    source_doc = parse_sop_document(str(procedure_text or ""))
    source_text = str(source_doc.procedure_text or procedure_text or "")
    items = [node for node in (nodes or []) if isinstance(node, dict)]
    names = [
        re.sub(
            r"[\s，,。；;：:、（）()]+",
            "",
            str(node.get("node_name") or node.get("state_name") or ""),
        ).lower()
        for node in items
    ]
    duplicate_names = sorted({name for name in names if name and names.count(name) > 1})
    units = [
        unit
        for unit in extract_flat_source_units(source_text)
        if str(unit.get("role") or "FLOW_STEP") == "FLOW_STEP"
    ]

    def _chars(value: str) -> str:
        return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(value or "").lower())

    def _bigrams(value: str) -> set[str]:
        compact = _chars(value)
        return {compact[i : i + 2] for i in range(max(0, len(compact) - 1))}

    def _field_text(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, (list, dict)):
            try:
                import json

                return json.dumps(value, ensure_ascii=False)
            except Exception:
                return str(value)
        return str(value or "")

    node_blobs = [
        " ".join(
            _field_text(node.get(key))
            for key in (
                "node_name",
                "state_name",
                "node_key_info",
                "instruction",
                "description",
                "source_body",
                "source_evidence",
            )
        )
        for node in items
    ]
    source_compact = _chars(source_text)
    repeated_source_nodes = [
        str(node.get("node_id") or node.get("node_name") or index)
        for index, (node, blob) in enumerate(zip(items, node_blobs), start=1)
        if len(source_compact) >= 240 and source_compact in _chars(blob)
    ]
    branch_contract_issues: List[Dict[str, Any]] = []
    if len(repeated_source_nodes) < 2 and re.search(
        r"(?:若|如果|如客户|当客户|->|→)", source_text
    ):
        try:
            from .sop_requirement_manifest import (
                build_requirement_manifest,
                validate_journey_contract,
            )

            manifest = build_requirement_manifest(
                source_text,
                source_mode="flat",
                nodes=items,
            )
            contracts = {
                str(item.get("requirement_id") or ""): item
                for item in (manifest.get("requirements") or [])
                if isinstance(item, dict)
                and str(item.get("type") or "") == "branch"
                and str(item.get("enforcement") or "") == "block"
                and str(item.get("extractor") or "").startswith(
                    ("flat_conditional_", "flat_stage_source_")
                )
            }
            audit = validate_journey_contract({"sop_states": items}, manifest)
            blocking_codes = {
                "BRANCH_MISSING",
                "BRANCH_TARGET_MISMATCH",
                "BRANCH_CONDITION_MISMATCH",
                "BRANCH_CONDITION_WEAK_MATCH",
                "TERMINAL_CLASS_MISMATCH",
            }
            for issue in audit.get("blockers") or []:
                if not isinstance(issue, dict):
                    continue
                requirement_id = str(issue.get("requirement_id") or "")
                contract = contracts.get(requirement_id)
                if str(issue.get("code") or "") not in blocking_codes or not contract:
                    continue
                source_ref = contract.get("source_ref") or {}
                branch_contract_issues.append(
                    {
                        "requirement_id": requirement_id,
                        "code": str(issue.get("code") or ""),
                        "condition": str(contract.get("condition") or ""),
                        "target": str(
                            contract.get("expected_target_ref")
                            or contract.get("expected_terminal_class")
                            or ""
                        ),
                        "evidence": str(source_ref.get("quote") or "")[:180],
                    }
                )
        except Exception as exc:
            logger.warning("sop_skeleton: source branch audit unavailable: %s", exc)
    evidence_blobs = [
        _field_text(node.get("source_evidence"))
        for node in items
        if _field_text(node.get("source_evidence")).strip()
    ]
    explicit_source_ids = {
        str(source_id).strip()
        for node in items
        for source_id in (
            node.get("source_unit_ids")
            if isinstance(node.get("source_unit_ids"), list)
            else [node.get("source_unit_ids")]
        )
        if str(source_id or "").strip()
    }
    combined_node_pairs: set[str] = set()
    combined_evidence_pairs: set[str] = set()
    for blob in node_blobs:
        combined_node_pairs.update(_bigrams(blob))
    for blob in evidence_blobs:
        combined_evidence_pairs.update(_bigrams(blob))

    missing_units: List[str] = []
    coverage_modes: Dict[str, str] = {}
    for unit in units:
        source_unit_id = str(
            unit.get("source_unit_id") or unit.get("section_path") or ""
        )
        if source_unit_id and source_unit_id in explicit_source_ids:
            coverage_modes[source_unit_id] = "source_unit_id"
            continue
        body = str(unit.get("body") or "")
        source_chars = _chars(body)
        source_pairs = _bigrams(body)
        covered = False
        for blob in node_blobs:
            blob_chars = _chars(blob)
            if source_chars and blob_chars and (
                source_chars in blob_chars or blob_chars in source_chars
            ):
                covered = True
                break
            blob_pairs = _bigrams(blob)
            source_recall = (
                len(source_pairs & blob_pairs) / len(source_pairs)
                if source_pairs
                else 0.0
            )
            node_recall = (
                len(source_pairs & blob_pairs) / len(blob_pairs)
                if blob_pairs
                else 0.0
            )
            if source_recall >= 0.42 or node_recall >= 0.72:
                covered = True
                break
        if covered:
            coverage_modes[source_unit_id] = "single_node_semantic"
            continue
        evidence_recall = (
            len(source_pairs & combined_evidence_pairs) / len(source_pairs)
            if source_pairs
            else 0.0
        )
        combined_recall = (
            len(source_pairs & combined_node_pairs) / len(source_pairs)
            if source_pairs
            else 0.0
        )
        if evidence_recall >= 0.55:
            covered = True
            coverage_modes[source_unit_id] = "combined_source_evidence"
        elif combined_recall >= 0.68:
            covered = True
            coverage_modes[source_unit_id] = "combined_node_semantic"
        if not covered:
            missing_units.append(source_unit_id)

    source_terminal_classes = {
        label
        for label, pattern in (
            ("end", r"结束(?:通话|对话)|挂断|挂机|礼貌结束|流程结束|end (?:the )?(?:call|conversation)"),
            ("handoff", r"转人工|转接人工|人工客服|人工承接|handoff|human agent"),
        )
        if re.search(pattern, source_text, re.IGNORECASE)
    }
    candidate_text = " ".join(node_blobs)
    candidate_terminal_classes = {
        label
        for label, pattern in (
            ("end", r"结束(?:通话|对话)|挂断|挂机|礼貌结束|流程结束|end (?:the )?(?:call|conversation)"),
            ("handoff", r"转人工|转接人工|人工客服|人工承接|handoff|human agent"),
        )
        if re.search(pattern, candidate_text, re.IGNORECASE)
    }
    missing_terminal_classes = sorted(source_terminal_classes - candidate_terminal_classes)
    coverage = (
        (len(units) - len(missing_units)) / len(units)
        if units
        else (1.0 if items else 0.0)
    )
    passed = bool(
        len(items) >= 2
        and not duplicate_names
        and coverage >= 0.70
        and not missing_terminal_classes
        and len(repeated_source_nodes) < 2
        and not branch_contract_issues
    )
    return {
        "passed": passed,
        "node_count": len(items),
        "source_unit_count": len(units),
        "source_coverage": round(coverage, 4),
        "missing_source_units": missing_units,
        "coverage_modes": coverage_modes,
        "duplicate_names": duplicate_names,
        "repeated_full_source_nodes": repeated_source_nodes,
        "branch_contract_issues": branch_contract_issues,
        "missing_terminal_classes": missing_terminal_classes,
    }


def _build_skeleton_prompt(
    procedure_text: str,
    reference_text: str = "",
    *,
    business_desc: str = "",
    business_scenario: str = "",
    fold_hierarchy: bool = False,
    flat_stage_hint: str = "",
) -> str:
    settings = sop_skeleton_settings()
    min_stages = int(settings["min_stages"])
    max_stages = int(settings["max_stages"])
    ref_block = ""
    if (reference_text or "").strip() and str(reference_text).strip() not in ("无。", "无", "none", "N/A"):
        ref_block = (
            f"【Referance file（参考约束，不单独成阶段节点；要点可写入 body）】\n"
            f"{str(reference_text).strip()[:1200]}\n\n"
        )
    biz = ""
    if (business_desc or "").strip() or (business_scenario or "").strip():
        biz = (
            f"【业务描述】\n{str(business_desc or '')[:400]}\n\n"
            f"【业务场景】\n{str(business_scenario or '')[:400]}\n\n"
        )
    name = (
        "journey/flat_skeleton_fold_prompt.txt"
        if fold_hierarchy
        else "journey/flat_skeleton_prompt.txt"
    )
    return render_mining_prompt(
        name,
        min_stages=min_stages,
        max_stages=max_stages,
        biz=biz,
        ref_block=ref_block,
        flat_stage_hint=flat_stage_hint or "",
        procedure_text=str(procedure_text or "").strip(),
    )


def _stages_to_nodes(stages: List[dict]) -> List[Dict[str, Any]]:
    from .business_text_utils import apply_short_node_names_preserving_semantics
    from .sop_hierarchy_semantics import extract_fixed_scripts

    def local_instruction(stage: Dict[str, Any], body: str) -> str:
        explicit = str(stage.get("instruction") or "").strip()
        if explicit:
            return explicit
        route_start = re.search(
            r"[。；;]\s*(?:若|如果|当|否则|分流|"
            r"客户|用户|商家|接听人|系统|页面).{0,120}"
            r"(?:进入|转入|转人工|结束|挂机|分流)",
            body,
        )
        action = body[: route_start.start() + 1].strip() if route_start else body
        for script in extract_fixed_scripts(body):
            if script not in action:
                action = f"{action}；固定话术：“{script}”".strip("；")
        return action or body

    max_stages = int(sop_skeleton_settings()["max_stages"])
    if len(stages or []) > max_stages:
        logger.warning(
            "sop_llm_skeleton: 有效阶段数=%d 超过建议上限=%d；为避免丢失业务出口，完整保留并交由后续 Gate 审计",
            len(stages or []),
            max_stages,
        )
    nodes: List[Dict[str, Any]] = []
    for idx, st in enumerate(stages or [], start=1):
        if not isinstance(st, dict):
            continue
        name = str(st.get("node_name") or "").strip()
        body = str(st.get("body") or st.get("instruction") or name).strip()
        if not name and not body:
            continue
        if not name:
            name = body[:20]
        name = re.sub(r"^\d+(?:\.\d+)*\s*", "", name).strip() or name
        level = int(st.get("level") or 1)
        level = max(1, min(level, 4))
        section_path = str(st.get("section_path") or str(idx)).strip()
        node_id = f"node_{idx:03d}"
        nodes.append(
            {
                "node_id": node_id,
                "node_name": name,
                "title": name[:36] + ("…" if len(name) > 36 else ""),
                "section_path": section_path,
                "level": level,
                "hierarchy_kind": "llm_skeleton",
                "node_key_info": body,
                "instruction": local_instruction(st, body),
                "source_unit_ids": [
                    str(value).strip()
                    for value in (st.get("source_unit_ids") or [])
                    if str(value).strip()
                ],
                "source_transitions": [
                    dict(value)
                    for value in (st.get("transitions") or [])
                    if isinstance(value, dict)
                ],
                "runtime_action": str(st.get("runtime_action") or "").strip(),
                "runtime_directive": str(st.get("runtime_directive") or "").strip(),
                "business_outcome": str(st.get("business_outcome") or "").strip(),
                "control_type": str(st.get("control_type") or "").strip(),
                "semantic_terminal_class": str(
                    st.get("semantic_terminal_class") or ""
                ).strip(),
                "is_end_state": st.get("is_end_state") is True,
            }
        )
    if not nodes:
        return []
    stack: List[tuple[int, str]] = []
    for node in nodes:
        level = int(node.get("level") or 1)
        while stack and stack[-1][0] >= level:
            stack.pop()
        if stack:
            node["parent_node_id"] = stack[-1][1]
        stack.append((level, str(node.get("node_id") or "")))
    shortened = apply_short_node_names_preserving_semantics(
        nodes, keep_section_path_prefix=False
    )
    from .sop_clause_roles import filter_constraint_nodes

    if any(node.get("source_unit_ids") for node in shortened):
        filtered, excluded = shortened, []
    else:
        filtered, excluded = filter_constraint_nodes(shortened)
    if excluded:
        logger.info(
            "sop_llm_skeleton: excluded rule-only stages=%s",
            [item.get("node_name") or item.get("node_id") for item in excluded],
        )
    # Reassign generated ids after filtering so parent references and source
    # order stay coherent. Source markdown ids are handled by the parser path.
    old_to_new: Dict[str, str] = {}
    for index, node in enumerate(filtered, start=1):
        old_id = str(node.get("node_id") or "")
        new_id = f"node_{index:03d}"
        old_to_new[old_id] = new_id
        node["node_id"] = new_id
    for node in filtered:
        parent_id = str(node.get("parent_node_id") or "")
        if parent_id:
            if parent_id in old_to_new:
                node["parent_node_id"] = old_to_new[parent_id]
            else:
                node.pop("parent_node_id", None)
                node["level"] = 1
    source_to_node: Dict[str, str] = {}
    for node in filtered:
        for source_unit_id in node.get("source_unit_ids") or []:
            source_to_node[str(source_unit_id)] = str(node.get("node_id") or "")
    for node in filtered:
        transitions: List[Dict[str, str]] = []
        self_id = str(node.get("node_id") or "")
        for transition in node.pop("source_transitions", []) or []:
            target_source = str(
                transition.get("target_source_unit_id")
                or transition.get("target_source_id")
                or ""
            ).strip()
            target_id = source_to_node.get(target_source, "")
            condition = str(transition.get("condition") or "").strip()
            if target_id and target_id != self_id and condition:
                transitions.append(
                    {
                        "target_state_id": target_id,
                        "condition": condition,
                        "source": "inline_flow_planner",
                    }
                )
        if transitions:
            node["transitions"] = transitions
        if node.get("is_end_state") is not True:
            node.pop("is_end_state", None)
        for field in (
            "runtime_action",
            "runtime_directive",
            "business_outcome",
            "control_type",
            "semantic_terminal_class",
            "source_unit_ids",
        ):
            if node.get(field) in (None, "", []):
                node.pop(field, None)
    return filtered


def parse_skeleton_llm_response(raw: str) -> List[Dict[str, Any]]:
    """解析 LLM 返回 → nodes 列表。"""
    text = str(raw or "").strip()
    if not text:
        return []
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    try:
        obj = repair_json(text, return_objects=True)
    except Exception:
        return []
    if isinstance(obj, list):
        stages = obj
    elif isinstance(obj, dict):
        stages = obj.get("stages") or obj.get("nodes") or obj.get("main_sop_nodes") or []
    else:
        return []
    if not isinstance(stages, list):
        return []
    return _stages_to_nodes([s for s in stages if isinstance(s, dict)])


async def plan_sop_skeleton_via_llm(
    procedure_text: str,
    reference_text: str = "",
    *,
    agent: Any,
    title: str = "# Step1 主SOP（LLM 语义骨架）",
    business_desc: str = "",
    business_scenario: str = "",
    context: Optional[Dict[str, Any]] = None,
    fold_hierarchy: bool = False,
    flat_stage_hint: str = "",
) -> Optional[tuple[str, List[Dict[str, Any]]]]:
    """调用 LLM 规划骨架，成功返回 (标准节点 markdown, nodes)；失败返回 None。"""
    procedure = str(procedure_text or "").strip()
    if not procedure or agent is None:
        return None
    prompt = _build_skeleton_prompt(
        procedure,
        reference_text,
        business_desc=business_desc,
        business_scenario=business_scenario,
        fold_hierarchy=fold_hierarchy,
        flat_stage_hint=flat_stage_hint,
    )
    try:
        raw = await agent.call_llm(prompt, context=context or {})
    except Exception as e:
        logger.warning(f"sop_llm_skeleton: LLM 调用失败，回退确定性解析: {e}")
        return None
    nodes = parse_skeleton_llm_response(str(raw or ""))
    min_stages = int(sop_skeleton_settings()["min_stages"])
    if len(nodes) < min_stages:
        logger.warning(
            f"sop_llm_skeleton: 有效阶段不足（got={len(nodes)}），回退确定性解析"
        )
        return None
    md = build_normalized_markdown(
        nodes,
        reference_text=str(reference_text or "").strip(),
        title=title,
    )
    if not md:
        return None
    logger.info(
        f"sop_llm_skeleton: LLM 骨架规划成功，fold_hierarchy={fold_hierarchy}, "
        f"stages={len(nodes)}，markdown_chars={len(md)}"
    )
    return md, nodes


async def maybe_plan_flat_sop_markdown(
    raw_sop: str,
    *,
    agent: Any,
    title: str = "# Step1 主SOP（API 注入文本解析）",
    business_desc: str = "",
    business_scenario: str = "",
    context: Optional[Dict[str, Any]] = None,
    mock_mode: bool = False,
    lock_text: str = "",
) -> tuple[str, SopDocument, bool]:
    """解析 SOP；默认仅扁平无格式时尝试 LLM 阶段化。

    有层级格式时返回确定性解析结果（``used_llm=False``）。
    已确认的 ``##`` + ``node_id`` 扁平图不再 LLM 重切；可用 ``lock_text``
    （原始 sop 证据）补「进入 X 节点」漏掉的阶段。

    Returns:
        (markdown, doc, used_llm)
    """
    doc = parse_sop_document(raw_sop, title=title)
    md = doc.normalized_markdown or ""
    confirmed_nodes = [
        node for node in (doc.nodes or []) if isinstance(node, dict) and node.get("node_id")
    ]
    if (
        doc.source_format == "step1_markdown"
        and not doc.hierarchy_detected
        and doc.parse_mode != "inline_flow"
        and len(confirmed_nodes) >= 2
    ):
        from .sop_flat_stage_compiler import (
            attach_global_no_response_interrupt,
            has_serialized_outcome_transition,
            merge_confirmed_nodes_with_enter_anchors,
        )

        if has_serialized_outcome_transition(confirmed_nodes):
            evidence = (lock_text or "").strip() or str(doc.procedure_text or "")
            reparsed = parse_sop_document(evidence, title=title)
            doc = reparsed
            md = reparsed.normalized_markdown or md
            doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
            doc.parse_diagnostics["replanned_serialized_outcomes"] = {
                "reason": "mutually_exclusive_outcomes_were_serialized",
                "confirmed_node_count": len(confirmed_nodes),
            }
        else:
            evidence = (lock_text or "").strip() or str(doc.procedure_text or "")
            merged, merge_diag = merge_confirmed_nodes_with_enter_anchors(
                confirmed_nodes, evidence
            )
            merged = attach_global_no_response_interrupt(merged, evidence)
            if merged:
                doc.nodes = merged
                locked_md = build_normalized_markdown(
                    merged,
                    reference_text=str(doc.reference_text or "").strip(),
                    title=title.replace("API 注入文本解析", "Confirmed Flat 锁定").replace(
                        "业务确认续跑", "Confirmed Flat 锁定"
                    ),
                )
                if locked_md:
                    doc.normalized_markdown = locked_md
                doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                reason = str((merge_diag or {}).get("reason") or "")
                if reason in {
                    "enter_mentioned_only",
                    "enter_mentioned_replaces_clause_split",
                    "confirmed_plus_enter_anchors",
                }:
                    doc.parse_diagnostics["named_flat_lock"] = merge_diag
                doc.parse_diagnostics["flat_source_lock"] = merge_diag
                logger.info(
                    "confirmed_markdown_lock: skip LLM skeleton reason=%s stages=%s",
                    reason or "confirmed_markdown_lock",
                    len(merged),
                )
                return doc.normalized_markdown or md, doc, False
    if mock_mode or not should_plan_sop_skeleton_via_llm(doc):
        return md, doc, False
    if doc.parse_mode == "inline_flow":
        from .sop_inline_flow import plan_inline_flow_topology_via_llm

        flow_ir = (doc.parse_diagnostics or {}).get("inline_flow_ir") or {}
        planned_nodes, topology_meta = await plan_inline_flow_topology_via_llm(
            flow_ir,
            agent=agent,
            business_desc=business_desc,
            business_scenario=business_scenario,
            context=context,
        )
        doc.parse_diagnostics["inline_flow_topology_planner"] = topology_meta
        if topology_meta.get("applied"):
            doc.nodes = planned_nodes
            doc.normalized_markdown = build_normalized_markdown(
                planned_nodes,
                reference_text=doc.reference_text,
                title=title.replace("API 注入文本解析", "Inline Flow 结构化").replace(
                    "业务确认续跑", "Inline Flow 结构化"
                ),
            )
            logger.info(
                "sop_inline_flow: topology planning succeeded units=%s edges=%s",
                len(planned_nodes),
                topology_meta.get("accepted_edges"),
            )
            return doc.normalized_markdown, doc, True
        logger.warning(
            "sop_inline_flow: topology planning unavailable reason=%s; keep lossless source units",
            topology_meta.get("reason"),
        )
        return md, doc, False
    inline_flow_ir = (
        (doc.parse_diagnostics or {}).get("inline_flow_ir")
        if doc.parse_mode == "inline_flow"
        else None
    )
    # Flat-only: lock explicit named stages (Name：body / 分号短散文) and skip LLM.
    flat_stage_hint = ""
    compiled_nodes: List[Dict[str, Any]] = []
    if not doc.hierarchy_detected and not inline_flow_ir:
        try:
            from .sop_flat_stage_compiler import (
                apply_short_lock_titles,
                compiled_stages_should_lock,
                compiled_stages_to_locked_nodes,
                compile_flat_procedure_stages,
                explicit_stages_to_nodes,
                extract_explicit_flat_stages,
            )

            explicit_stages = extract_explicit_flat_stages(doc.procedure_text)
            if len(explicit_stages) >= 3:
                locked_nodes = apply_short_lock_titles(
                    explicit_stages_to_nodes(explicit_stages)
                )
                locked_md = build_normalized_markdown(
                    locked_nodes,
                    reference_text=str(doc.reference_text or "").strip(),
                    title=title.replace("API 注入文本解析", "Named Flat 锁定").replace(
                        "Procedure 文本解析", "Named Flat 锁定"
                    ).replace("业务确认续跑", "Named Flat 锁定"),
                )
                lock_quality = evaluate_flat_skeleton_candidate(
                    doc.procedure_text, locked_nodes
                )
                if locked_md and locked_nodes and lock_quality.get("passed"):
                    doc.nodes = locked_nodes
                    doc.normalized_markdown = locked_md
                    doc.hierarchy_detected = False
                    doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                    doc.parse_diagnostics["named_flat_lock"] = {
                        "stages": len(locked_nodes),
                        "names": [str(n.get("node_name") or "") for n in locked_nodes],
                        "quality": lock_quality,
                    }
                    logger.info(
                        "named_flat_lock: skip LLM skeleton stages=%s",
                        len(locked_nodes),
                    )
                    return locked_md, doc, False
                doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                doc.parse_diagnostics["flat_lock_rejected"] = lock_quality
            compiled_lock_stages = compile_flat_procedure_stages(doc.procedure_text)
            if compiled_lock_stages and compiled_stages_should_lock(compiled_lock_stages):
                locked_nodes = apply_short_lock_titles(
                    compiled_stages_to_locked_nodes(compiled_lock_stages)
                )
                locked_md = build_normalized_markdown(
                    locked_nodes,
                    reference_text=str(doc.reference_text or "").strip(),
                    title=title.replace("API 注入文本解析", "Flat Compiler 锁定").replace(
                        "Procedure 文本解析", "Flat Compiler 锁定"
                    ).replace("业务确认续跑", "Flat Compiler 锁定"),
                )
                lock_quality = evaluate_flat_skeleton_candidate(
                    doc.procedure_text, locked_nodes
                )
                if locked_md and locked_nodes and lock_quality.get("passed"):
                    doc.nodes = locked_nodes
                    doc.normalized_markdown = locked_md
                    doc.hierarchy_detected = False
                    doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                    doc.parse_diagnostics["flat_compiler_lock"] = {
                        "stages": len(locked_nodes),
                        "names": [str(n.get("node_name") or "") for n in locked_nodes],
                        "quality": lock_quality,
                    }
                    logger.info(
                        "flat_compiler_lock: skip LLM skeleton stages=%s",
                        len(locked_nodes),
                    )
                    return locked_md, doc, False
                doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                doc.parse_diagnostics["flat_lock_rejected"] = lock_quality
        except Exception as exc:
            logger.warning("named_flat_lock failed, continue LLM skeleton: %s", exc)
        try:
            from .sop_flat_stage_compiler import (
                compile_flat_procedure_stages,
                stages_to_skeleton_hint,
            )

            compiled_stages = compile_flat_procedure_stages(doc.procedure_text)
            if compiled_stages:
                flat_stage_hint = stages_to_skeleton_hint(compiled_stages)
                compiled_nodes = _stages_to_nodes(compiled_stages)
                for node in compiled_nodes:
                    node["hierarchy_kind"] = "flat_stage_compiler"
        except Exception as exc:
            logger.warning("sop_flat_stage_compiler failed, continue LLM-only: %s", exc)
    if isinstance(inline_flow_ir, dict):
        from .sop_inline_flow import inline_flow_planner_hint

        flat_stage_hint = inline_flow_planner_hint(inline_flow_ir)
    fold_hierarchy = bool(doc.hierarchy_detected)
    planned = await plan_sop_skeleton_via_llm(
        doc.procedure_text,
        doc.reference_text,
        agent=agent,
        title=title.replace("API 注入文本解析", "LLM 语义骨架").replace(
            "Procedure 文本解析", "LLM 语义骨架"
        ).replace("业务确认续跑", "LLM 语义骨架"),
        business_desc=business_desc,
        business_scenario=business_scenario,
        context=context,
        fold_hierarchy=fold_hierarchy,
        flat_stage_hint=flat_stage_hint,
    )
    repaired_after_planner_failure = False
    if not planned and not fold_hierarchy and not inline_flow_ir:
        repair_hint = (
            f"{flat_stage_hint}\n\n"
            "上一轮规划未形成可确认骨架。请覆盖每个原文 source unit，"
            "每个阶段返回 source_unit_ids，禁止遗漏、合并丢失或新增业务事实。"
        ).strip()
        planned = await plan_sop_skeleton_via_llm(
            doc.procedure_text,
            doc.reference_text,
            agent=agent,
            title=title.replace("API 注入文本解析", "LLM 语义骨架修复").replace(
                "Procedure 文本解析", "LLM 语义骨架修复"
            ).replace("业务确认续跑", "LLM 语义骨架修复"),
            business_desc=business_desc,
            business_scenario=business_scenario,
            context={**(context or {}), "task": "sop_skeleton_quality_repair"},
            fold_hierarchy=False,
            flat_stage_hint=repair_hint,
        )
        repaired_after_planner_failure = bool(planned)
    if not planned:
        # LLM 失败时：用 flat stage compiler 结果作 seed（仍保持 flat，不伪装 hierarchy）。
        if compiled_nodes:
            compiled_md = build_normalized_markdown(
                compiled_nodes,
                reference_text=str(doc.reference_text or "").strip(),
                title=title.replace("API 注入文本解析", "Flat 阶段草案").replace(
                    "Procedure 文本解析", "Flat 阶段草案"
                ).replace("业务确认续跑", "Flat 阶段草案"),
            )
            if compiled_md:
                doc.normalized_markdown = compiled_md
                doc.nodes = compiled_nodes
                doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                lock_quality = evaluate_flat_skeleton_candidate(
                    doc.procedure_text, compiled_nodes
                )
                if lock_quality.get("passed"):
                    for node in compiled_nodes:
                        if isinstance(node, dict):
                            node["hierarchy_kind"] = "flat_source_lock"
                    doc.parse_diagnostics["flat_source_lock"] = {
                        "stages": len(compiled_nodes),
                        "reason": "compiler_fallback",
                        "names": [str(n.get("node_name") or "") for n in compiled_nodes],
                        "quality": lock_quality,
                    }
                    logger.info(
                        "sop_flat_stage_compiler: LLM 骨架失败，锁定确定性阶段草案 stages=%s",
                        len(compiled_nodes),
                    )
                    return compiled_md, doc, False
                doc.parse_diagnostics["flat_lock_rejected"] = lock_quality
                logger.warning(
                    "sop_flat_stage_compiler: candidate remains unlocked quality=%s",
                    lock_quality,
                )
                return compiled_md, doc, False
        return md, doc, False
    planned_md, planned_nodes = planned
    if not fold_hierarchy and not inline_flow_ir:
        initial_quality = evaluate_flat_skeleton_candidate(
            doc.procedure_text, planned_nodes
        )
        repeated_source_nodes = initial_quality.get("repeated_full_source_nodes") or []
        branch_contract_issues = initial_quality.get("branch_contract_issues") or []
        if len(repeated_source_nodes) >= 2 or branch_contract_issues:
            branch_hint = ""
            if branch_contract_issues:
                branch_lines = [
                    "- 条件：{condition}；目标：{target}{evidence}".format(
                        condition=item.get("condition") or "",
                        target=item.get("target") or "原文目标未解析",
                        evidence=(
                            f"；原文依据：{item.get('evidence')}"
                            if item.get("evidence")
                            else ""
                        ),
                    )
                    for item in branch_contract_issues
                ]
                branch_hint = (
                    "\n【原文分支校验未通过】请只修正以下来源明确的条件与目标，"
                    "不得把多个条件指向不相干节点，也不得新增业务事实：\n"
                    + "\n".join(branch_lines)
                )
            repair_hint = (
                f"{flat_stage_hint}\n\n"
                + (
                    "上一版质量检查发现多个节点重复包含了完整 SOP。请重新拆分："
                    "每个节点只保留与本节点直接相关的原文动作、固定话术和约束；"
                    "原文的客户/系统反馈条件与去向应写入 transitions；"
                    "不要把全局流程摘要复制到多个节点。不得新增来源中没有的业务事实。"
                    if len(repeated_source_nodes) >= 2
                    else ""
                )
                + branch_hint
            ).strip()
            repaired_plan = await plan_sop_skeleton_via_llm(
                doc.procedure_text,
                doc.reference_text,
                agent=agent,
                title=title.replace(
                    "API 注入文本解析", "LLM 节点局部性修复"
                ).replace("Procedure 文本解析", "LLM 节点局部性修复").replace(
                    "业务确认续跑", "LLM 节点局部性修复"
                ),
                business_desc=business_desc,
                business_scenario=business_scenario,
                context={**(context or {}), "task": "sop_skeleton_locality_repair"},
                fold_hierarchy=False,
                flat_stage_hint=repair_hint,
            )
            if repaired_plan:
                repaired_md, repaired_nodes = repaired_plan
                repaired_quality = evaluate_flat_skeleton_candidate(
                    doc.procedure_text, repaired_nodes
                )
                repaired_repeated = repaired_quality.get("repeated_full_source_nodes") or []
                repaired_branches = repaired_quality.get("branch_contract_issues") or []
                repetition_improved = len(repaired_repeated) < len(repeated_source_nodes)
                branches_improved = len(repaired_branches) < len(branch_contract_issues)
                if (
                    len(repaired_repeated) <= len(repeated_source_nodes)
                    and len(repaired_branches) <= len(branch_contract_issues)
                    and (repetition_improved or branches_improved)
                ):
                    planned_md, planned_nodes = repaired_md, repaired_nodes
                    repaired_after_planner_failure = True
                    doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                    doc.parse_diagnostics["flat_node_locality_repair"] = {
                        "applied": True,
                        "before_repeated_nodes": repeated_source_nodes,
                        "after_repeated_nodes": repaired_repeated,
                        "before_branch_issues": branch_contract_issues,
                        "after_branch_issues": repaired_branches,
                    }
                else:
                    doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                    doc.parse_diagnostics["flat_node_locality_repair"] = {
                        "applied": False,
                        "reason": "quality_defects_not_reduced_without_regression",
                        "repeated_nodes": repaired_repeated,
                        "branch_issues": repaired_branches,
                    }
            else:
                doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
                doc.parse_diagnostics["flat_node_locality_repair"] = {
                    "applied": False,
                    "reason": "planner_returned_no_candidate",
                    "repeated_nodes": repeated_source_nodes,
                }
    if isinstance(inline_flow_ir, dict):
        from .sop_inline_flow import source_unit_coverage

        coverage = source_unit_coverage(planned_nodes, inline_flow_ir)
        doc.parse_diagnostics["inline_flow_planner_coverage"] = coverage
        if not coverage.get("passed"):
            logger.warning(
                "sop_inline_flow: reject incomplete LLM plan coverage=%s missing=%s duplicates=%s",
                coverage.get("coverage"),
                coverage.get("missing"),
                coverage.get("duplicates"),
            )
            return md, doc, False
    doc.normalized_markdown = planned_md
    # LLM levels are semantic grouping, not source hierarchy evidence.
    doc.hierarchy_detected = False
    if planned_nodes:
        if (
            compiled_nodes
            and not repaired_after_planner_failure
            and not fold_hierarchy
            and not inline_flow_ir
        ):
            from .sop_flat_stage_compiler import merge_llm_skeleton_with_compiler_evidence

            planned_nodes = merge_llm_skeleton_with_compiler_evidence(
                planned_nodes, compiled_nodes
            )
        if not fold_hierarchy and not inline_flow_ir:
            doc.parse_diagnostics = dict(doc.parse_diagnostics or {})
            lock_quality = evaluate_flat_skeleton_candidate(
                doc.procedure_text, planned_nodes
            )
            if lock_quality.get("passed"):
                for node in planned_nodes:
                    if isinstance(node, dict):
                        node["hierarchy_kind"] = "flat_source_lock"
                doc.parse_diagnostics["flat_source_lock"] = {
                    "stages": len(planned_nodes),
                    "reason": (
                        "quality_repair_after_planner_failure"
                        if repaired_after_planner_failure
                        else "llm_then_lock"
                    ),
                    "names": [str(n.get("node_name") or "") for n in planned_nodes],
                    "quality": lock_quality,
                }
                logger.info(
                    "flat_source_lock: freeze accepted unformatted skeleton stages=%s",
                    len(planned_nodes),
                )
            else:
                for node in planned_nodes:
                    if isinstance(node, dict) and str(node.get("hierarchy_kind") or "") == "flat_source_lock":
                        node["hierarchy_kind"] = "llm_skeleton"
                doc.parse_diagnostics["flat_lock_rejected"] = lock_quality
                logger.warning(
                    "flat_source_lock: keep candidate unlocked quality=%s",
                    lock_quality,
                )
            planned_md = build_normalized_markdown(
                planned_nodes,
                reference_text=str(doc.reference_text or "").strip(),
                title=title.replace("API 注入文本解析", "LLM 语义骨架").replace(
                    "Procedure 文本解析", "LLM 语义骨架"
                ).replace("业务确认续跑", "LLM 语义骨架"),
            ) or planned_md
            doc.normalized_markdown = planned_md
        doc.nodes = planned_nodes
    return planned_md, doc, True
