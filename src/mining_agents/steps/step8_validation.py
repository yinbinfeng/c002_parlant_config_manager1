#!/usr/bin/env python3
"""
step8_validation.py
文件格式: Python 源码

Step 9（v2）: 最终校验与输出
- 对最终配置包执行 JSON 解析校验（json_repair）
- 校验关键目录/文件存在性
- 生成验证报告与合规证书
- 产出 final_parlant_config
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple
import shutil
import json
import traceback
import re
from collections import defaultdict, deque

from json_repair import repair_json
from jsonschema import validate as jsonschema_validate

from ..utils.file_utils import write_json, write_markdown
from ..utils.logger import logger
from ..utils.guideline_quality import is_vague_condition
from ..utils.language_utils import (
    contains_cjk_text,
    natural_language_blob_wrong_language,
)
from ..utils.parlant_element_policy import generate_sop_observations_enabled
from ..utils.main_sop_quality_gate import sanitize_main_sop_state_fields, validate_main_sop_quality
from ..utils.main_journey_mutator_audit import (
    journey_content_hash,
    validate_mutator_execution_records,
)
from ..utils.main_sop_state_description import (
    resolve_main_state_description_policy,
    validate_main_state_descriptions,
)
from ..utils.child_sop_transition_semantics import validate_branch_intent_fork_targets
from ..utils.guideline_semantic_dedupe import guideline_similarity
from ..utils.pipeline_steps import is_step_enabled
from ..utils.runtime_variable_filter import (
    count_limited_runtime_variables,
    validate_agent_variable_usage,
)
from ..utils.journey_quality_config import variable_extract_settings
from ..utils.text_ngram import text_ngrams, containment
from ..utils.fidelity_corpus import clarification_answers_text
from ..utils.sop_document_parser import parse_sop_document
from ..utils.step3_graph_completion import redundant_same_target_sequence_defects
from ..utils.sop_requirement_manifest import (
    build_requirement_manifest,
    collect_package_candidate_fields,
    contract_result_to_quality_defects,
    format_contract_issue,
    load_requirement_manifest,
    validate_candidate_grounding,
    validate_journey_contract,
    validate_manifest_integrity,
    validate_repair_audit,
)
from ..pipeline.package_preprocessor import preprocess_json_files
from ..pipeline.rework_planner import select_validation_rework_restart_step
from ..utils.sentence_shape import (
    looks_truncated_sentence,
    META_ZOMBIE_INSTRUCTION_RE as _META_ZOMBIE_INSTRUCTION_RE,
    META_SOURCE_ANNOTATION_RE as _META_SOURCE_ANNOTATION_RE,
    MID_FRAGMENT_RE as _MID_FRAGMENT_RE,
    has_dangling_quote,
)


def _collect_json_files(root: Path) -> List[Path]:
    return [p for p in root.rglob("*.json") if p.is_file()]


def _graph_review_rework_records(
    context: Dict[str, Any], *, main_states: List[Dict[str, Any]] | None = None
) -> List[Dict[str, Any]]:
    """Normalize unresolved Step7/Step3 graph-review defects for Step3 rework."""
    records: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str, str]] = set()
    states_by_id = {
        str(state.get("state_id") or "").strip(): state
        for state in (main_states or []) if isinstance(state, dict)
    }
    step7_review = context.get("step7_graph_review")
    step7_authoritatively_clean = bool(
        isinstance(step7_review, dict)
        and step7_review.get("reason") == "deterministic_checks_passed"
        and not (step7_review.get("unresolved_defects") or [])
        and bool((step7_review.get("graph_health") or {}).get("passed", False))
    )
    # The assembled graph is newer than Step3's pre-assembly critic. Once its
    # deterministic checks pass, old Step3 findings are closed evidence and
    # must not reopen a no-op repair round.
    reviews = [step7_review]
    if not step7_authoritatively_clean:
        reviews.append(context.get("step3_graph_completion"))
    for review in reviews:
        if not isinstance(review, dict):
            continue
        raw = review.get("unresolved_defects")
        if raw is None and not (review.get("ops") or review.get("g3_applied")):
            raw = review.get("defects")
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "GRAPH_SEMANTIC_DEFECT").strip().upper()
            if code == "MISSING_SOURCE_UNIT":
                continue
            source_id = str(
                item.get("source_node_id")
                or item.get("from_state_id")
                or item.get("node_id")
                or ""
            ).strip()
            target_id = str(
                item.get("expected_target_id")
                or item.get("to_state_id")
                or item.get("target_node_id")
                or ""
            ).strip()
            message = str(
                item.get("message")
                or item.get("problem")
                or item.get("description")
                or item.get("detail")
                or code
            ).strip()
            if code == "POLARITY_MISMATCH":
                state = states_by_id.get(source_id) or {}
                source_branch = re.search(
                    r"原文规定[“\"](?P<condition>[^”\"]+)[”\"]时进入节点\s*(?P<target>\d+)",
                    message,
                )
                if source_branch and any(
                    str(edge.get("target_state_id") or "")
                    == f"node_{int(source_branch.group('target')):03d}"
                    and source_branch.group("condition") in str(edge.get("condition") or "")
                    for edge in state.get("transitions") or [] if isinstance(edge, dict)
                ):
                    continue
            if code == "TERMINAL_HAS_OUTBOUND":
                state = states_by_id.get(source_id) or {}
                source_text = str(state.get("node_key_info") or "")
                if (
                    state.get("is_end_state") is False
                    and state.get("transitions")
                    and re.search(r"[→➜]\s*结束", source_text)
                    and re.search(r"[→➜]\s*节点\s*\d+", source_text)
                ):
                    # The source has a conditional close and a separate
                    # continuation. The mixed state itself is not terminal.
                    continue
            if code == "MISSING_NEGATIVE_EXIT" and "拒绝" in message:
                state = states_by_id.get(source_id) or {}
                if any(
                    re.search(r"拒绝|不愿|不想|不需要", str(edge.get("condition") or ""))
                    and (states_by_id.get(str(edge.get("target_state_id") or "")) or {}).get("is_end_state") is True
                    for edge in state.get("transitions") or [] if isinstance(edge, dict)
                ):
                    continue
            if code == "MIXED_EXIT_COLLAPSED" and (states_by_id.get(source_id) or {}).get("is_end_state") is True:
                incoming_by_source: Dict[str, List[str]] = {}
                for state_id, state in states_by_id.items():
                    for edge in state.get("transitions") or []:
                        if isinstance(edge, dict) and str(edge.get("target_state_id") or "") == source_id:
                            incoming_by_source.setdefault(state_id, []).append(str(edge.get("condition") or ""))
                if any(
                    len(conditions) >= 2
                    and any(re.search(r"拒绝|不愿|不想|不需要", condition) for condition in conditions)
                    and any(re.search(r"已留下|完成|同意|确认", condition) and not re.search(r"拒绝|不愿|不想|不需要", condition) for condition in conditions)
                    for conditions in incoming_by_source.values()
                ):
                    continue
            if code == "MISSING_NEGATIVE_EXIT" and "留在本节点" in message:
                state = states_by_id.get(source_id) or {}
                state_text = " ".join(
                    str(state.get(key) or "")
                    for key in ("instruction", "chat_state", "node_key_info", "description")
                )
                quoted = re.search(r"[“\"]([^”\"]+)[”\"]", message)
                condition = quoted.group(1).split("→", 1)[0].strip() if quoted else ""
                if not condition:
                    unquoted = re.search(
                        r"原文(?:要求|规定)(.{2,80}?)(?:时|则|后)?留在本节点", message
                    )
                    condition = unquoted.group(1).strip().rstrip("时则后") if unquoted else ""
                state_clauses = re.split(r"[。；;\n]", state_text)
                if condition and any(
                    condition in clause and "留在本节点" in clause
                    for clause in state_clauses
                ):
                    continue
            key = (code, source_id, target_id)
            if not source_id or not message or key in seen:
                continue
            seen.add(key)
            affected_ids = list(
                dict.fromkeys([value for value in (source_id, target_id) if value])
            )
            records.append(
                {
                    "issue_id": str(
                        item.get("issue_id") or f"graph_review_{len(records) + 1:03d}"
                    ),
                    "code": code,
                    "owner": "generation",
                    "repair_owner": "step3_rework",
                    "category": "structural",
                    "severity": "error",
                    "message": message,
                    "problem": message,
                    "source_node_id": source_id,
                    "expected_target_id": target_id,
                    "affected_ids": affected_ids,
                    "allowed_ids": affected_ids,
                    "allowed_operations": [
                        "set_condition",
                        "add_edge",
                        "drop_edge",
                        "mark_terminal",
                        "unmark_terminal",
                    ],
                    "acceptance_check": str(
                        item.get("acceptance_check")
                        or "缺陷节点的分支语义复检通过，且图健康指标不回退。"
                    ),
                }
            )
    return records


def _norm_text(text: str) -> str:
    """规范化文本用于重复检测。"""
    t = (text or "").strip().lower()
    t = " ".join(t.split())
    return t


def _detect_guideline_duplicates(guidelines: List[dict], file_path: Path) -> List[str]:
    """检测 guideline 重复（按 ID 与 condition+action 签名）。"""
    issues: List[str] = []
    seen_ids: Dict[str, int] = {}
    seen_signatures: Dict[str, str] = {}
    for idx, g in enumerate(guidelines):
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id") or g.get("id") or "").strip()
        if gid:
            if gid in seen_ids:
                issues.append(
                    f"{file_path}: duplicate guideline_id `{gid}` (index {seen_ids[gid]} and {idx})"
                )
            else:
                seen_ids[gid] = idx

        cond = _norm_text(str(g.get("condition", "")))
        action = _norm_text(str(g.get("action", "")))
        if cond and action:
            signature = f"{cond}||{action}"
            marker = gid or f"index_{idx}"
            if signature in seen_signatures:
                issues.append(
                    f"{file_path}: duplicate condition+action `{marker}` ~= `{seen_signatures[signature]}`"
                )
            else:
                seen_signatures[signature] = marker
    return issues


def _detect_vague_guideline_conditions(
    guidelines: List[dict],
    file_path: Path,
    policy: Dict[str, Any] | None = None,
) -> List[str]:
    """检测 guideline 中 condition 是否模糊不可判定。"""
    issues: List[str] = []
    for idx, g in enumerate(guidelines):
        if not isinstance(g, dict):
            continue
        condition = str(g.get("condition", "") or "")
        if is_vague_condition(condition, policy=policy):
            gid = str(g.get("guideline_id") or g.get("id") or f"index_{idx}")
            issues.append(f"{file_path}: vague condition in `{gid}` -> `{condition}`")
    return issues


def _detect_cycle_in_graph(edges: Dict[str, List[str]]) -> bool:
    """检测有向图是否存在环（Kahn 拓扑排序）。"""
    indegree: Dict[str, int] = defaultdict(int)
    nodes = set(edges.keys())
    for src, dsts in edges.items():
        nodes.add(src)
        for d in dsts:
            nodes.add(d)
            indegree[d] += 1
    for n in nodes:
        indegree.setdefault(n, 0)

    q = deque([n for n in nodes if indegree[n] == 0])
    visited = 0
    while q:
        n = q.popleft()
        visited += 1
        for d in edges.get(n, []):
            indegree[d] -= 1
            if indegree[d] == 0:
                q.append(d)
    return visited != len(nodes)


# 对齐器强注的通用兜底转移条件（出现即说明上游 LLM 未规划该状态出边）
_GENERIC_FALLBACK_TRANSITION_CONDITIONS = (
    "已满足当前节点完成条件，并可进入下一主节点",
    "当前节点所需信息已收集完整，可进入下一业务校验或处理节点",
    "当前校验或处理已完成，可进入下一执行节点",
    "当前节点目标已完成，可进入下一主流程节点",
    "已完成本节点目标，或用户决定结束并完成必要收尾",
    "已满足下一主节点进入条件",
    "已满足后续推进条件",
    "满足后续推进条件，可跳转到更后置主节点",
    "若前置条件已满足且无需额外校验，可进入后续执行节点",
    "Completion criteria for this state are met; proceed to the next main state",
    "Required information for this state is complete; proceed to the next validation step",
    "Current validation or processing is complete; proceed to the next execution state",
    "This state's goal is complete; proceed to the next main workflow state",
    "Current state goals are met, or the customer chooses to end with necessary wrap-up",
    "Prerequisites are already satisfied without extra validation; proceed to the later execution state",
)

_END_LIKE_STATE_NAME_RE = re.compile(r"(结束|终止|挂机|收尾|closing|wrap[\s_-]?up|end[\s_-]?call)", re.IGNORECASE)
_EXPLICIT_REENTRY_CONDITION_RE = re.compile(
    r"(再次|重新|再(?:次)?办理|继续办理|另(?:一|外)(?:笔|个)?|新增(?:一笔)?|重办|"
    r"restart|start\s+again|again|another|new\s+request)",
    re.IGNORECASE,
)
_EXPLICIT_HANDOFF_CONDITION_RE = re.compile(
    r"(转(?:接)?人工|人工(?:客服|处理|服务)|人工接管|human\s+(?:agent|support|handoff)|escalat)",
    re.IGNORECASE,
)
_HANDOFF_STATE_NAME_RE = re.compile(
    r"(转(?:接)?人工|人工(?:客服|处理|服务)|人工接管|human\s+(?:agent|support|handoff)|escalat)",
    re.IGNORECASE,
)
_GENERIC_EXIT_CONDITION_RE = re.compile(
    r"(?:用户已明确确认本步处理完成.*(?:满足|进入).*下一|"
    r"完成当前节点目标并满足进入下一节点的条件|"
    r"complete\s+(?:the\s+)?current\s+(?:state|step).*(?:next|proceed))",
    re.IGNORECASE,
)


def _check_journey_state_machine(journey_data: Dict[str, Any]) -> List[str]:
    """状态机检查：死胡同、不可达状态、无结束态。"""
    issues: List[str] = []
    states = journey_data.get("sop_states", []) or []
    if not states:
        return ["journey has no sop_states"]

    state_ids = [s.get("state_id") for s in states if isinstance(s, dict) and s.get("state_id")]
    if not state_ids:
        return ["journey has no valid state_id"]
    state_set = set(state_ids)
    for defect in redundant_same_target_sequence_defects(journey_data):
        issues.append(
            "state has redundant same-target source_sequence_contract transition: "
            f"{defect['node_id']} -> {defect['target_state_id']}"
        )

    # 构图
    edges: Dict[str, List[str]] = defaultdict(list)
    end_states = set()
    for s in states:
        if not isinstance(s, dict):
            continue
        sid = s.get("state_id")
        if not sid:
            continue
        state_type = str(s.get("state_type") or "chat").strip().lower()
        transitions = [t for t in (s.get("transitions", []) or []) if isinstance(t, dict)]
        if s.get("is_end_state") is True and s.get("child_journeys"):
            issues.append(f"end state has child_journeys: {sid}")
        conditions = [str(t.get("condition") or "").strip() for t in transitions]
        has_direct = any(not c or c == "正常流程推进" for c in conditions)
        has_conditional = any(c and c != "正常流程推进" for c in conditions)
        if has_direct and has_conditional:
            issues.append(f"state mixes direct and conditional transitions: {sid}")
        normalized_conditions = [re.sub(r"\s+", "", c.lower()) for c in conditions if c and c != "正常流程推进"]
        if len(normalized_conditions) != len(set(normalized_conditions)):
            issues.append(f"state has duplicate transition conditions: {sid}")
        if state_type == "tool":
            if not transitions:
                issues.append(f"tool state must transition to chat state: {sid}")
            for t in transitions:
                target = str(t.get("target_state_id") or "").strip()
                target_state = next((x for x in states if isinstance(x, dict) and str(x.get("state_id") or "") == target), {})
                if str(target_state.get("state_type") or "chat").strip().lower() != "chat":
                    issues.append(f"tool state must be followed by chat state: {sid} -> {target}")
        if s.get("is_end_state") is True:
            end_states.add(sid)
        for t in transitions:
            if isinstance(t, dict):
                tid = t.get("target_state_id")
                if tid:
                    edges[sid].append(tid)
                    if tid not in state_set:
                        issues.append(f"transition target not found: {sid} -> {tid}")

    # 无结束态
    if not end_states:
        issues.append("journey has no end state")

    # 不可达状态（以第一个状态为起点）
    start = state_ids[0]
    reachable = set()
    dq = deque([start])
    while dq:
        cur = dq.popleft()
        if cur in reachable:
            continue
        reachable.add(cur)
        for nxt in edges.get(cur, []):
            if nxt in state_set and nxt not in reachable:
                dq.append(nxt)
    unreachable = sorted(list(state_set - reachable))
    if unreachable:
        issues.append(f"unreachable states: {unreachable}")

    # 死胡同状态（非结束态且无出边）
    for sid in state_set:
        if sid not in end_states and len(edges.get(sid, [])) == 0:
            issues.append(f"dead-end state: {sid}")

    # 语义质量检查：抓形式校验掩盖的三类典型劣化
    # 1) state_name 过长——原始 SOP 长句直接当节点名，说明节点拆分不足
    # 2) 通用兜底转移条件——LLM 未规划该状态出边，由对齐器强注的顺序/跳边
    # 3) 结束类状态存在指向业务状态的出边（如"身份核实失败→来意介绍"）
    name_by_id = {
        str(s.get("state_id") or ""): str(s.get("state_name") or "")
        for s in states
        if isinstance(s, dict)
    }
    end_state_flag = {
        str(s.get("state_id") or ""): (s.get("is_end_state") is True)
        for s in states
        if isinstance(s, dict)
    }
    normalized_names: Dict[str, List[str]] = defaultdict(list)
    for sid, name in name_by_id.items():
        normalized = re.sub(r"[\s，,。；;：:（）()\[\]{}]+", "", name).lower()
        if normalized:
            normalized_names[normalized].append(sid)
    for duplicate_ids in normalized_names.values():
        if len(duplicate_ids) > 1:
            issues.append(f"duplicate state_name: {duplicate_ids}")

    for s in states:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("state_id") or "")
        name = str(s.get("state_name") or "")
        if len(name) > 80:
            issues.append(
                f"state_name too long (raw SOP sentence as node name, segmentation insufficient): {sid} (len={len(name)})"
            )
        exit_condition = str(s.get("exit_condition") or "").strip()
        if exit_condition and _GENERIC_EXIT_CONDITION_RE.search(exit_condition):
            issues.append(f"generic exit_condition (not observable): {sid}")
        transitions = [t for t in (s.get("transitions", []) or []) if isinstance(t, dict)]
        # Names such as "确认理解并收尾" describe a routing decision, not an
        # end state, when they carry multiple business outcomes (close/handoff).
        semantic_routing_state = len(transitions) >= 2 and not end_state_flag.get(sid, False)
        for t in transitions:
            cond = str(t.get("condition") or "").strip()
            tid = str(t.get("target_state_id") or "")
            if any(g in cond for g in _GENERIC_FALLBACK_TRANSITION_CONDITIONS):
                issues.append(
                    f"generic fallback transition condition (upstream planning missing): {sid} -> {tid}"
                )
            if (
                tid
                and tid != sid
                and _END_LIKE_STATE_NAME_RE.search(name)
                and not end_state_flag.get(sid, False)
                and not semantic_routing_state
                and not _EXPLICIT_REENTRY_CONDITION_RE.search(cond)
            ):
                tname = name_by_id.get(tid, "")
                explicit_handoff = bool(
                    _EXPLICIT_HANDOFF_CONDITION_RE.search(cond)
                    and _HANDOFF_STATE_NAME_RE.search(tname)
                )
                if (
                    not _END_LIKE_STATE_NAME_RE.search(tname)
                    and not end_state_flag.get(tid, False)
                    and not explicit_handoff
                ):
                    issues.append(
                        f"end-like state has outgoing edge to business state: {sid} -> {tid}"
                    )

    return issues


# ---------------- SOP 忠实度校验（fidelity gate） ----------------
# 设计：不依赖 LLM 的确定性检查，抓"业务路线失真"三类典型问题：
#   B1 终结语义被篡改（SOP 未描述的培育类终点 / 硬拒绝边流入培育态）
#   B2 边极性颠倒（同意/确认类 condition 指向拒绝/结束/挽留类节点）
#   B4 节点语义无 SOP 出处（疑似虚构）/ instruction 截断
# 注：字面子句覆盖度指标经 4 绿灯+1 失真样例校准后弃用——啰嗦复述得分高于
#     精炼正确改写，信号方向错误（详见 doc/step3_implementation_plan.md 第 16 章）。

_NURTURE_STATE_NAME_RE = re.compile(r"(培育|线索|孵化|养成|nurtur|lead[\s_-]?pool)", re.IGNORECASE)
_HARD_REJECT_CONDITION_RE = re.compile(
    r"(硬拒绝|别打|不要再打|请勿打扰|停呼|挂断|明确拒绝|拒绝接听|终止联系|do\s*not\s*call|stop\s*calling|hang\s*up)",
    re.IGNORECASE,
)
_POSITIVE_CONDITION_RE = re.compile(
    r"(同意|接受|确认|愿意|认可|赞成|可以|agree|accept|confirm|willing|okay)", re.IGNORECASE
)
_NEGATIVE_CONDITION_TOKEN_RE = re.compile(
    r"(不|未|无|拒绝|反悔|否认|犹豫|结束|终止|挂机|停呼|可跳过|异常|争议|"
    r"cancel|reject|declin|refus|end\b|not\b|no\b)",
    re.IGNORECASE,
)
_NEGATIVE_STATE_NAME_RE = re.compile(
    r"(拒绝|结束|终止|挂机|收尾|冷却|挽留|流失|reject|end|closing|wrap[\s_-]?up|lost)", re.IGNORECASE
)
# 动作/承接类节点名：混合语义的工作节点（如"直接响应承接与拒绝识别"）不应被 B2 当作负向/终止节点
_ACTION_STATE_NAME_RE = re.compile(
    r"(承接|响应|处理|解答|介绍|确认|核实|办理|服务|跟进|说明|登记|记录|handling|process|confirm)", re.IGNORECASE
)
# 纯负向（非终止）节点名：B2 只对这类目标开火。positive→结束/终止 是 SOP 常态（成功路径终点即结束），
# "跳过声明环节直达终点"属结构覆盖问题，不由边极性检查负责。
_PURE_NEGATIVE_STATE_NAME_RE = re.compile(
    r"(拒绝|挂机|冷却|挽留|流失|reject|lost|hang[\s_-]?up)", re.IGNORECASE
)
def _has_ungrounded_nurture_semantics(text: str, grounded: str) -> bool:
    """Only flag nurture tokens that are absent from the confirmed input corpus."""
    grounded_norm = re.sub(r"[\s_-]+", "", str(grounded or "")).lower()
    for match in _NURTURE_STATE_NAME_RE.finditer(str(text or "")):
        token = re.sub(r"[\s_-]+", "", str(match.group(0) or "")).lower()
        if token and token not in grounded_norm:
            return True
    return False

# B5/B6：exit 分支-出边一致性、疑虑误路由（2026-07-30 §19.12）
_DOUBT_CONDITION_RE = re.compile(r"(疑虑|犹豫|担心|顾虑|迟疑|需要考虑|需商量|需商议)")
# B8：拒绝类 condition（目标限定为人工承接/转接确认类节点才判错配，故"拒绝"裸词安全——
# 指向结束/挽留/需求唤起等节点的拒绝分流不受影响）
_REJECTISH_CONDITION_RE = re.compile(r"(拒绝|回绝|谢绝|不接受|不办理|不再联系|不感兴趣|不需要)")
_NEGATED_REJECT_RE = re.compile(r"(?:非|未|没有|并未|并没有|无)(?:明确)?拒绝")
_TRANSFER_STATE_NAME_RE = re.compile(
    r"(人工承接|人工转接|转接确认|承接确认|人工跟进|专员回呼|负责人跟进|人工服务)"
)
_EXPLICIT_TRANSFER_CONSENT_RE = re.compile(
    r"(?:客户|用户|商家|候选人).{0,16}?(?:明确)?(?:表示|确认|选择)?"
    r".{0,5}?(?:同意|愿意).{0,12}?(?:人工|专员|负责人|转接|回电|跟进|联系)"
)
_NEGATED_TRANSFER_CONSENT_RE = re.compile(
    r"(?:未|不|没有|尚未|拒绝|并未).{0,10}(?:同意|愿意).{0,12}"
    r"(?:人工|专员|负责人|转接|回电|跟进|联系)"
)
# exit_condition 中的"X则进入Y节点"分句；X 为触发条件、Y 为目标节点名
_EXIT_BRANCH_RE = re.compile(
    r"([^；;。，,]{2,24}?)(?:则|后|时)?(?:直接)?(?:进入|转入|跳转至?|移至|转)([^；;。，,]{2,15}?节点)"
)
# 触发条件中的通用词（剥离后过短的分句不参与判定，避免"完成后进入结束节点"类泛化表述误报）
_EXIT_COND_GENERIC_RE = re.compile(r"客户|已经|完成|后|则|直接|并|且|或|的|了|后|准备|可以|需要")
_EXIT_COND_STOP_BIGRAM_RE = re.compile(r"^(.{0,1}[的了和与及或并且如果若当此时]+)$")


def _norm_cond_text(text: str) -> str:
    """条件文本同义归一：exit 声明与出边 condition 措辞常不同（同意/确认/愿意），归一后再做子串判定。"""
    text = re.sub(r"同意|确认|愿意|接受|认可|赞成", "同意", text)
    text = re.sub(r"不同意|不愿意|拒绝|谢绝|回绝", "拒绝", text)
    text = re.sub(r"结束|终止|挂断|挂机", "结束", text)
    text = re.sub(r"兴趣|意向|意愿", "意向", text)
    return text


def _extract_procedure_text_for_fidelity(md: str) -> str:
    """取 main_sop_markdown 的 Procedure 正文（剥掉 # Referance file 段与 # Procedure 标题）。"""
    if not md:
        return ""
    m = re.search(r"^\s*#\s*refer[ea]nce\s*file\b", md, re.IGNORECASE | re.MULTILINE)
    proc = md[: m.start()] if m else md
    proc = re.sub(
        r"^\s*#\s*procedure\b\s*(?:[\\/:：-]\s*)?",
        "",
        proc,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    proc = re.sub(
        r"^\s*#\s*Step1\s+主SOP(?:\s*[（(][^\n）)]*[）)])?\s*$",
        "",
        proc,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    proc = re.sub(
        r"^\s*-\s*(?:node_id|hierarchy_kind|transitions_json|control_type|"
        r"is_end_state|parent_node_id|section_path|level)\s*:.*$",
        "",
        proc,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    return proc.strip()


# ---------- B7/C3：阶段锚点序列检查（2026-07-30 §19.12） ----------
_SOP_STAGE_ANCHOR_RE = re.compile(r"([一-鿿A-Za-z0-9]{2,14})节点")
# 必经关卡类阶段：happy path 不得跳过（确认/承接/转接/核实/核验类）
_MANDATORY_GATE_ANCHOR_RE = re.compile(r"(确认|承接|转接|核实|核验)")
# SOP 声明分支："（若/当…)X则(直接)进入/转 Y节点"
_SOP_BRANCH_TARGET_RE = re.compile(
    r"([^。；;！!？?\n]{0,40}?)(?:则)?(?:直接)?(?:进入|转入|跳转至?|移至|转)([一-鿿A-Za-z0-9]{2,14}节点)"
)
_BRANCH_COND_PREFIX_RE = re.compile(r"^(之后|随后|然后|若|如果|当|如|在|，|,|、|：|:|；|;|。)+")


# 伪锚点过滤：分支描述混入的"X节点"（如"核验失败直接进入结束通话节点"整段被贪婪匹配为锚点）
_ANCHOR_NAME_REJECT_RE = re.compile(r"(进入|转入|直接|则|若|如果|失败|通过|挂断|场景|覆盖|之后|随后|客户|或)")


def _extract_sop_anchor_order(sop_text: str) -> List[str]:
    """按文档顺序抽取"X节点"锚点名（去重保序）；过滤含分支动词的伪锚点。"""
    anchors: List[str] = []
    for m in _SOP_STAGE_ANCHOR_RE.finditer(sop_text or ""):
        name = m.group(1)
        if _ANCHOR_NAME_REJECT_RE.search(name) or re.search(r"话术等|等固定话术", name):
            continue
        if name not in anchors:
            anchors.append(name)
    return anchors


def _anchor_state_map(anchors: List[str], states: List[Dict[str, Any]]) -> Dict[str, str]:
    """锚点名 → state_id 映射。仅保留无歧义映射（严格最高分）。

    打分：共享 bigram 数 + 精确同名加成。如"人工转接"对"人工转接确认/人工转接"两态
    bigram 打平时，精确同名者胜出；仍打平则视为歧义不映射（防止误判）。
    """

    def _bigrams(s: str) -> set:
        return {s[i : i + 2] for i in range(len(s) - 1)}

    mapping: Dict[str, str] = {}
    for anchor in anchors:
        ab = _bigrams(anchor)
        best_id, best_score, second_score = None, 0, 0
        for s in states:
            sid = str(s.get("state_id") or "")
            name = str(s.get("state_name") or "")
            if not sid or not name:
                continue
            score = len(ab & _bigrams(name))
            if name == anchor:
                score += 100
            elif anchor in name or name in anchor:
                score += 10
            if score > best_score:
                best_id, best_score, second_score = sid, score, best_score
            elif score > second_score:
                second_score = score
        if best_id and best_score >= 2 and best_score > second_score:
            mapping[anchor] = best_id
    return mapping


def _content_bigrams(text: str) -> set:
    """条件文本 → 内容 bigram 集合（归一化 + 通用词剥离）。"""
    t = _norm_cond_text(_EXIT_COND_GENERIC_RE.sub("", text or ""))
    return {t[i : i + 2] for i in range(len(t) - 1)}


def _check_sop_fidelity(
    journey_data: Dict[str, Any], sop_text: str, grounding_text: str = ""
) -> List[str]:
    """主 Journey 对输入 SOP 的忠实度检查，返回 issue 列表（空=通过）。

    grounding_text：澄清答案等扩展对照语料（反虚构方向专用）——
    B1a 培育语义/B4 节点语义着落的对照集用它扩展；锚点/分支声明等结构性解析仍只用 SOP 正文。
    """
    issues: List[str] = []
    states = [s for s in (journey_data.get("sop_states", []) or []) if isinstance(s, dict)]
    if not states or not sop_text.strip():
        return issues

    name_by_id = {
        str(s.get("state_id") or ""): str(s.get("state_name") or "")
        for s in states
        if s.get("state_id")
    }
    grounded = f"{sop_text}\n{grounding_text}" if str(grounding_text or "").strip() else sop_text
    sop_ngrams = text_ngrams(grounded)
    # B1a：SOP 未描述的培育类终结语义（虚构培育/分层触达——检查 state_name 与 description）
    for s in states:
        sid = str(s.get("state_id") or "")
        name = str(s.get("state_name") or "")
        desc = str(s.get("description") or "")
        if s.get("is_end_state") is True and _has_ungrounded_nurture_semantics(name, grounded):
            issues.append(
                f"fidelity: nurture-style end state not described in SOP (invented terminal semantics): {sid} ({name})"
            )
        if _has_ungrounded_nurture_semantics(desc, grounded):
            issues.append(
                f"fidelity: nurture semantics invented in state description (not in SOP): {sid} "
                f"(`{desc[:40]}`)"
            )
        kinfo = s.get("node_key_info")
        ktext = kinfo if isinstance(kinfo, str) else json.dumps(kinfo, ensure_ascii=False) if kinfo else ""
        if ktext and _has_ungrounded_nurture_semantics(ktext, grounded):
            issues.append(
                f"fidelity: nurture semantics invented in state key_info (not in SOP): {sid} "
                f"(`{ktext[:40]}`)"
            )

    # B1b / B2：逐边检查
    for s in states:
        sid = str(s.get("state_id") or "")
        transitions = [t for t in (s.get("transitions", []) or []) if isinstance(t, dict)]
        for t in transitions:
            cond = str(t.get("condition") or "").strip()
            tid = str(t.get("target_state_id") or "")
            if not tid or tid == sid:
                continue
            tname = name_by_id.get(tid, "")
            # B1b：硬拒绝/停呼类边流入培育态
            if _HARD_REJECT_CONDITION_RE.search(cond) and _NURTURE_STATE_NAME_RE.search(tname):
                issues.append(
                    f"fidelity: hard-reject edge routes into nurture state: {sid} -> {tid} ({tname})"
                )
            # B2：同意/确认类 condition（不含否定/终止语义）指向纯负向（拒绝/挽留/流失类）节点；
            # 目标为"结束/终止"属正常终结、目标名含动作/承接语义属混合工作节点，均不误判
            if (
                _POSITIVE_CONDITION_RE.search(cond)
                and not _NEGATIVE_CONDITION_TOKEN_RE.search(cond)
                and _PURE_NEGATIVE_STATE_NAME_RE.search(tname)
                and not _ACTION_STATE_NAME_RE.search(tname)
                and not re.search(r"(流程完成|完成状态|已完成|成功完成|正常完成)", tname)
            ):
                issues.append(
                    f"fidelity: positive-condition edge routes to negative/end state: {sid} -> {tid} "
                    f"(condition=`{cond[:40]}` target=`{tname}`)"
                )
            # B6：疑虑/犹豫/顾虑类 condition 指向人工承接/转接确认类节点属语义错配
            # （客户尚有疑虑应回需求唤醒/问题处理环节，而非进入转接确认）
            if (
                _DOUBT_CONDITION_RE.search(cond)
                and _TRANSFER_STATE_NAME_RE.search(tname)
                and not (
                    _EXPLICIT_TRANSFER_CONSENT_RE.search(cond)
                    and not _NEGATED_TRANSFER_CONSENT_RE.search(cond)
                )
            ):
                issues.append(
                    f"fidelity: doubt-condition edge routes to transfer/confirm state: {sid} -> {tid} "
                    f"(condition=`{cond[:40]}` target=`{tname}`)"
                )
            # B8：拒绝类 condition 指向人工承接/转接确认类节点属语义错配
            # （客户已拒绝应进入结束/挽留类分流，确认类节点只承接同意/模糊回应）
            effective_cond = _NEGATED_REJECT_RE.sub("", cond)
            if _REJECTISH_CONDITION_RE.search(effective_cond) and _TRANSFER_STATE_NAME_RE.search(tname):
                issues.append(
                    f"fidelity: reject-condition edge routes to transfer/confirm state: {sid} -> {tid} "
                    f"(condition=`{cond[:40]}` target=`{tname}`)"
                )

    # B5：exit_condition 声明的"X则进入Y节点"分支必须有对应出边
    # （防"只写进 exit 文本不建边"与"exit 说进确认、边却跳过确认"两类失真）
    for s in states:
        sid = str(s.get("state_id") or "")
        exit_cond = str(s.get("exit_condition") or "")
        if not exit_cond:
            continue
        transitions = [t for t in (s.get("transitions", []) or []) if isinstance(t, dict)]
        for m in _EXIT_BRANCH_RE.finditer(exit_cond):
            cond_part = _norm_cond_text(_EXIT_COND_GENERIC_RE.sub("", m.group(1)))
            target_key = m.group(2).replace("节点", "").strip(" ，,、：:（）()")
            if len(cond_part) < 2 or len(target_key) < 2:
                continue
            if "或" in target_key:
                # 或目标（"进入挽留或需求唤醒节点"）：每个候选目标各需至少一条出边；
                # 泛化条件（"根据客户反应"）不做 bigram 匹配，只验建边存在性
                or_targets: set = set()
                for part in re.split(r"或(?:者)?", target_key):
                    part = part.strip(" ，,、：:（）()")
                    if len(part) < 2:
                        continue
                    for osid, oname in name_by_id.items():
                        if oname and (part in oname or oname in part):
                            or_targets.add(osid)
                if or_targets and sid not in or_targets:
                    edge_targets = {str(t.get("target_state_id") or "") for t in transitions}
                    missing = or_targets - edge_targets - {sid}
                    if missing:
                        issues.append(
                            f"fidelity: exit-condition branch has no matching transition: {sid} "
                            f"declares `{m.group(0)[:36]}` but no edge to {json.dumps(sorted(missing), ensure_ascii=False)}"
                        )
                continue
            resolved = {
                osid
                for osid, oname in name_by_id.items()
                if oname and (target_key in oname or oname in target_key)
            }
            if not resolved or sid in resolved:
                continue  # 目标无法解析（如"下一节点"）或指向自身时无法判定，跳过
            # 建边存在性判定：exit 声明指向的目标节点有任一出边即可。
            # （曾要求 condition bigram 匹配，但 exit 声明与出边 condition 措辞空间太大，
            #   会产生 LLM 无法收敛的重试死循环；条件-目标语义一致性由 B7/B8/C3 分层覆盖）
            edge_targets = {str(t.get("target_state_id") or "") for t in transitions}
            if not (resolved & edge_targets):
                issues.append(
                    f"fidelity: exit-condition branch has no matching transition: {sid} "
                    f"declares `{m.group(0)[:36]}` but no edge covers it"
                )

    # B7/C3：基于 SOP 阶段锚点序列的结构检查
    _anchors = _extract_sop_anchor_order(sop_text)
    _a2sid = _anchor_state_map(_anchors, states)
    if _anchors and _a2sid:
        # B7：正向边不得跳过 SOP 声明的必经关卡类阶段（确认/承接/转接/核实/核验）
        _a_order = {a: i for i, a in enumerate(_anchors)}
        _sid2a = {sid: a for a, sid in _a2sid.items()}
        for s in states:
            sid = str(s.get("state_id") or "")
            src_anchor = _sid2a.get(sid)
            if not src_anchor:
                continue
            i = _a_order[src_anchor]
            for t in [t for t in (s.get("transitions", []) or []) if isinstance(t, dict)]:
                cond = str(t.get("condition") or "").strip()
                tid = str(t.get("target_state_id") or "")
                tgt_anchor = _sid2a.get(tid)
                if not cond or not tgt_anchor or tid == sid:
                    continue
                j = _a_order[tgt_anchor]
                if j <= i + 1:
                    continue  # 顺序推进或回退不算跳阶段
                if not (_POSITIVE_CONDITION_RE.search(cond) and not _NEGATIVE_CONDITION_TOKEN_RE.search(cond)):
                    continue  # 只约束 happy path；负向/终止类分流允许直达
                skipped = [a for a in _anchors[i + 1 : j] if _MANDATORY_GATE_ANCHOR_RE.search(a)]
                if skipped:
                    issues.append(
                        f"fidelity: positive edge skips SOP-declared mandatory stage "
                        f"{json.dumps(skipped, ensure_ascii=False)}: {sid}({src_anchor}) -> {tid}({tgt_anchor}) "
                        f"(condition=`{cond[:36]}`)"
                    )
        # C3：SOP 声明的"X→Y节点"分支必须落成出边，且出边 condition 与声明触发语义有共同内容词
        id_by_state = {str(s.get("state_id") or ""): s for s in states if s.get("state_id")}
        for m in _SOP_BRANCH_TARGET_RE.finditer(sop_text):
            tgt_name = m.group(2).replace("节点", "")
            if tgt_name not in _a2sid:
                continue  # 目标锚点映射歧义（如"人工承接"对"人工承接确认/执行"），无法判定
            src_mention = None
            for am in _SOP_STAGE_ANCHOR_RE.finditer(sop_text[: m.start()]):
                src_mention = am.group(1)
            if not src_mention or src_mention not in _a2sid or src_mention == tgt_name:
                continue
            cond_raw = m.group(1).split("；")[-1].split("。")[-1].split("；")[-1]
            cond_raw = _BRANCH_COND_PREFIX_RE.sub("", cond_raw.strip())
            cond_bgs = _content_bigrams(cond_raw)
            if not cond_bgs:
                continue  # 无显式触发语义（如"随后进入"），只要求建边的情况已由结构检查覆盖
            src_state = id_by_state.get(_a2sid[src_mention]) or {}
            tgt_sid = _a2sid[tgt_name]
            covered = False
            for t in [t for t in (src_state.get("transitions", []) or []) if isinstance(t, dict)]:
                if str(t.get("target_state_id") or "") != tgt_sid:
                    continue
                t_bgs = _content_bigrams(str(t.get("condition") or ""))
                if cond_bgs & t_bgs:
                    covered = True
                    break
            if not covered:
                issues.append(
                    f"fidelity: SOP-declared branch not reflected as edge: "
                    f"`{cond_raw[:24]}→{tgt_name}` (src={_a2sid[src_mention]}, expect target={tgt_sid})"
                )

    # B4：节点语义接地 + instruction 完整性
    for s in states:
        sid = str(s.get("state_id") or "")
        name = str(s.get("state_name") or "")
        blob = " ".join(
            [
                name,
                str(s.get("instruction") or ""),
                str(s.get("exit_condition") or ""),
            ]
        )
        bn = text_ngrams(blob)
        name_norm = re.sub(r"(?:节点|环节|阶段)$", "", name).replace("核实", "确认").replace("核验", "确认")
        sop_norm = grounded.replace("核实", "确认").replace("核验", "确认")
        name_tokens = re.findall(r"[\u4e00-\u9fff]{2,}", name_norm)
        name_grounded = bool(name_tokens) and (
            sum(1 for token in name_tokens if token in sop_norm)
            >= max(1, (len(name_tokens) + 1) // 2)
        )
        if bn and containment(bn, sop_ngrams) < 0.12 and not name_grounded:
            issues.append(
                f"fidelity: node semantics weakly grounded in SOP (possible invention): {sid} ({name})"
            )
        instr = str(s.get("instruction") or "").strip()
        if not instr:
            issues.append(f"fidelity: instruction empty: {sid} ({name})")
            continue
        if len(instr) < 10:
            issues.append(
                f"fidelity: instruction too short / possibly truncated: {sid} (len={len(instr)})"
            )
        elif looks_truncated_sentence(instr):
            issues.append(
                f"fidelity: instruction truncated (dangling sentence): {sid} (`{instr[-16:]}`)"
            )
        if _META_ZOMBIE_INSTRUCTION_RE.search(instr):
            issues.append(
                f"fidelity: meta/zombie instruction (node describes own removal or system passthrough): {sid} "
                f"(`{instr[:36]}`)"
            )
        if _META_SOURCE_ANNOTATION_RE.search(instr):
            issues.append(
                f"fidelity: meta/source annotation in instruction (should be absorbed as action or guideline seed): {sid} "
                f"(`{instr[:36]}`)"
            )
        if _MID_FRAGMENT_RE.search(instr) or has_dangling_quote(instr):
            issues.append(
                f"fidelity: instruction mid-sentence fragment / dangling quote: {sid} (`{instr[:36]}`)"
            )

    return issues


# C6：canned 话术中的具体日期（2024年10月31日 类）必须在输入语料有出处（§24 R2-F7）
_CANNED_DATE_RE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?|\d{4}[-/]\d{1,2}[-/]\d{1,2}")


def _check_canned_param_grounding(canned_items: Any, grounded_text: str) -> List[str]:
    """canned content 中的具体日期/数字+运营单位必须在输入语料（SOP+澄清答案）有出处——
    防"2024年10月31日"式参数编造（与 journey C5 同源的 canned 侧兜底）。"""
    issues: List[str] = []
    if not isinstance(canned_items, list) or not str(grounded_text or "").strip():
        return issues
    corpus_nums = set(_NUM_UNIT_RE.findall(grounded_text))
    corpus_dates = {m.group(0) for m in _CANNED_DATE_RE.finditer(grounded_text)}
    for c in canned_items:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("canned_response_id") or c.get("id") or "").strip()
        content = str(c.get("content") or "")
        if any(m.group(0) not in corpus_dates for m in _CANNED_DATE_RE.finditer(content)):
            bad = next(m.group(0) for m in _CANNED_DATE_RE.finditer(content) if m.group(0) not in corpus_dates)
            issues.append(
                f"canned-param: canned response uses concrete date absent from input corpus (possible invention): {cid} (`{bad}`)"
            )
        if any((n, u) not in corpus_nums for n, u in _NUM_UNIT_RE.findall(content)):
            bad_n, bad_u = next((n, u) for n, u in _NUM_UNIT_RE.findall(content) if (n, u) not in corpus_nums)
            issues.append(
                f"canned-param: canned response uses numeric parameter absent from input corpus (possible invention): {cid} (`{bad_n}{bad_u}`)"
            )
    return issues


# C8：canned↔guideline 对齐与保真（§26 P0/P2）——防“像话术但错场景/同文复用/名为保真实为跑偏”
def _check_canned_guideline_alignment(
    canned_items: Any,
    guidelines_items: Any,
) -> List[str]:
    issues: List[str] = []
    if not isinstance(canned_items, list):
        return issues
    from ..utils.canned_guideline_binding import (
        _canned_matches_guideline,
        _fixed_script_overlap,
        _guideline_theme_key,
        _is_generic_opening,
        fixed_script_source_issue,
        guideline_requires_fixed_script_source,
    )

    gl_by_id = {
        str(g.get("guideline_id") or "").strip(): g
        for g in (guidelines_items or [])
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }
    seen: Dict[str, str] = {}
    for c in canned_items:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("canned_response_id") or "").strip()
        content = str(c.get("content") or "").strip()
        binds = [str(x).strip() for x in (c.get("bind_guideline_ids") or []) if str(x).strip()]
        gid = binds[0] if binds else ""
        gl = gl_by_id.get(gid) or {}
        theme = _guideline_theme_key(gl, cid)
        src = c.get("fixed_script_source")
        if guideline_requires_fixed_script_source(gl) and not isinstance(src, dict):
            issues.append(
                f"canned-source: 固定话术缺少可信的客户话语来源证据: "
                f"{cid} ({fixed_script_source_issue(src)})"
            )
        if isinstance(src, dict):
            source_issue = fixed_script_source_issue(src)
            if source_issue:
                issues.append(
                    f"canned-source: 固定话术缺少可信的客户话语来源证据: "
                    f"{cid} ({source_issue})"
                )
            quote = str(src.get("quote") or "").strip()
            if quote and _fixed_script_overlap(content, quote) < 0.35:
                issues.append(
                    f"canned-align: fixed_script adopted but content drifted from quote: {cid}"
                )
            if not source_issue:
                continue
        if content and gl and not _canned_matches_guideline(content, gl, cid):
            issues.append(
                f"canned-align: content off-theme for bound guideline: {cid} -> {gid} (theme={theme or 'generic'})"
            )
        if content and gl and _is_generic_opening(content) and theme and theme != "greet":
            issues.append(
                f"canned-align: generic opening script bound to non-greet guideline: {cid} -> {gid}"
            )
        norm = " ".join(content.split())
        if norm and gid:
            prev_theme = seen.get(norm)
            if prev_theme is not None and prev_theme != (theme or ""):
                issues.append(
                    f"canned-align: duplicate content reused across themes: {cid} (theme={theme or 'generic'} vs {prev_theme})"
                )
            else:
                seen.setdefault(norm, theme or "")
    return issues


_INSTRUCTION_POINT_MIN_TOUCH = 0.5

# 信息点尾部的流转语义（"…后/并进入X节点"）属 transitions 职责（instruction/condition 分工），
# 匹配前剥离，避免把流转文本漏写误判为 instruction 信息点缺失
_POINT_FLOW_SUFFIX_RE = re.compile(r"[，,]?(随后|然后|之后|后|并)?(直接)?(进入|转入|跳转至?|移至|转往)[^，,。；;]{2,14}?节点[。；;]?.*$")


def _check_instruction_points_coverage(
    journey_data: Dict[str, Any], semantic_map: Dict[str, Any]
) -> List[str]:
    """§24 B3：sop_semantic_map.instruction_points 的每个信息点必须在对应节点
    instruction/key_info/description 中有语义触及——防"规划层抽取了信息点但写不进 instruction"。
    节点映射失败时跳过（无法判定，不误伤）。
    """
    issues: List[str] = []
    if not isinstance(semantic_map, dict):
        return issues
    points = semantic_map.get("instruction_points")
    if not isinstance(points, list) or not points:
        return issues
    states = [s for s in (journey_data.get("sop_states", []) or []) if isinstance(s, dict)]
    by_id = {str(s.get("state_id") or ""): s for s in states if s.get("state_id")}
    if not by_id:
        return issues
    for p in points[:40]:
        if not isinstance(p, dict):
            continue
        quote = str(p.get("quote") or p.get("content") or "").strip()
        node_id = str(p.get("node_id") or "").strip()
        if len(quote) < 4 or not node_id:
            continue
        state = by_id.get(node_id)
        if not isinstance(state, dict):
            continue
        kinfo = state.get("node_key_info")
        blob = " ".join(
            [
                str(state.get("instruction") or ""),
                kinfo if isinstance(kinfo, str) else json.dumps(kinfo, ensure_ascii=False) if kinfo else "",
                str(state.get("description") or ""),
                # exit_condition 是节点级行为声明（"预约成功后发送确认短信"类信息点常为
                # instruction+exit 混合语义），纳入覆盖证据，避免同义换写近失
                str(state.get("exit_condition") or ""),
            ]
        )
        quote_match = _POINT_FLOW_SUFFIX_RE.sub("", quote).strip(" ，,、。；;")
        if len(quote_match) < 4:
            quote_match = quote
        qn = text_ngrams(quote_match)
        if qn and containment(qn, text_ngrams(blob)) < _INSTRUCTION_POINT_MIN_TOUCH:
            issues.append(
                f"instruction-incomplete: node {node_id} misses instruction point `{quote[:32]}`"
            )
    return issues


def _check_state_field_completeness(journey_data: Dict[str, Any]) -> List[str]:
    """字段完整性硬检查（§24 A2/C）：exit_condition 与 transition.condition 不得为空。"""
    issues: List[str] = []
    states = [s for s in (journey_data.get("sop_states", []) or []) if isinstance(s, dict)]
    for s in states:
        sid = str(s.get("state_id") or "")
        name = str(s.get("state_name") or "")
        is_end = s.get("is_end_state") is True
        exit_cond = str(s.get("exit_condition") or "").strip()
        if not is_end and not exit_cond:
            issues.append(f"completeness: exit_condition empty: {sid} ({name})")
        for t in [t for t in (s.get("transitions") or []) if isinstance(t, dict)]:
            cond = str(t.get("condition") or "").strip()
            if not cond:
                issues.append(
                    f"completeness: transition condition empty: {sid} -> {t.get('target_state_id')}"
                )
    return issues


# ---------- C1/C2：SOP→Journey 覆盖与固定话术保真（2026-07-30 §19） ----------
_COVERAGE_MIN_TOUCH = 0.25
_COVERAGE_ITEM_MIN_TOUCH = 0.5
_FIXED_SCRIPT_MIN_CONTAINMENT = 0.6
_SCRIPT_QUOTED_RE = re.compile(r"[「『\"“]([^\r\n」』\"”]{4,80})[」』\"”]")
# 章节标题（如"三、产品介绍"）不是 journey 覆盖对象
_HEADING_UNIT_RE = re.compile(r"^[一二三四五六七八九十]+、")
# 规则/禁令类语句属于 guideline 素材（另有全局 guideline 覆盖检查），不作 journey 覆盖判定
_RULE_UNIT_TOKEN_RE = re.compile(r"(禁止|不得|严禁|不允许)")
# 异议/示例类局部标记：引号/枚举项前 ~20 字符内出现这些词时，判为"客户说法示例"（由 condition/guideline 覆盖），
# 不作保真/覆盖判定。用局部窗口而非整句跳过——单段式 SOP 的一句内常同时含固定话术与拒绝描述。
_EXAMPLE_MARKER_RE = re.compile(
    r"(异议|质疑|顾虑|担心|拒绝|婉拒|例如|针对|示例|如|用户提出|客户提出|客户原话|用户原话)"
)
_EXPLICIT_EXAMPLE_LIST_RE = re.compile(
    r"(触发条件.{0,24}(?:用户|客户)提出|(?:用户|客户)(?:原话|示例)|例如|示例)"
)


def _near_example_marker(text: str, start: int, end: int | None = None, window: int = 20) -> bool:
    pre = (text or "")[max(0, start - window) : start]
    if _EXAMPLE_MARKER_RE.search(pre):
        return True
    clause_start = max(
        (text or "").rfind(token, 0, start) for token in ("。", "；", ";", "\n")
    )
    clause_pre = (text or "")[clause_start + 1 : start]
    if _EXPLICIT_EXAMPLE_LIST_RE.search(clause_pre):
        return True
    if end is not None:
        post = (text or "")[end : end + 14]
        if re.search(r"(异议|顾虑|质疑|等说法|等回应)", post):
            return True
    return False
_ENUM_ITEM_LEADING_VERB_RE = re.compile(
    r"^(严格按\S{0,8}话术|按\S{0,6}话术|介绍|说明|核实|核对|回答|告知|确认|包含|包括|提供|了解|回应|"
    r"温和说明|低压说明|耐心说明|委婉说明|温和介绍|重点说明)+"
)


_MD_HEADING_PREFIX_RE = re.compile(r"^#{1,6}\s*\d*\.?\s*")
_MD_FIELD_LINE_RE = re.compile(
    r"^[-*]?\s*(node_id|node_name|node_key_info|instruction|exit_condition|transitions|source_evidence|"
    r"sop_id|sop_type|sop_title|sop_description|section_path|level|parent_node_id|hierarchy_kind|"
    r"semantic_role|reference_section_paths|source_line|source_line_start|source_line_end|"
    r"source_outcome_id|source_outcome_node_id|branch_outcomes|terminal_branches)\s*(?:[:：]|$)"
)
_META_UNIT_RE = re.compile(
    r"^(Step\s*\d|主SOP（|业务确认续跑|LLM\s*语义骨架|Refer[ea]nce\s*file)",
    re.IGNORECASE,
)
_NUMERIC_SECTION_ONLY_RE = re.compile(r"^\d+(?:\.\d+)*\.?$")
_RULE_HEADING_UNIT_RE = re.compile(
    r"^(?:全局|业务|流程|SOP)?(?:执行)?(?:原则|规则|规范|约束)$",
    re.IGNORECASE,
)
# 裸"X节点"锚点单元（step1 markdown 标题切行产物）
_BARE_ANCHOR_UNIT_RE = re.compile(r"^[一-鿿A-Za-z0-9]{2,14}节点$")
# C4：品牌类拉丁词（首字母大写、长度≥4），如 GlobalTrust
_BRAND_TOKEN_RE = re.compile(r"[A-Z][a-zA-Z0-9]{3,}")
# 结构词豁免（step1 markdown/字段名中的拉丁词不是品牌）
_BRAND_TOKEN_SKIP_RE = re.compile(
    r"^(Agent|Step\d*|Procedure|Refer[ea]nce|File|Markdown|JSON|SOP\d*|True|False|None|Procedure|Referance)$"
)
# C5：数字+运营单位（时长/金额类）
_NUM_UNIT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*个?\s*(工作日|分钟|小时|秒|个月|周|天|元|块)")


def _split_sop_semantic_units(sop_text: str) -> List[str]:
    """把 SOP Procedure 正文确定性切分为语义单元（句→若/则/否则 分流产段）。

    过滤：章节标题前缀、step1-markdown 结构行（字段行/元标题）、规则/禁令单元（归 guideline 覆盖）。
    """
    units: List[str] = []
    for seg in re.split(r"[。；;！!？?\n]+", sop_text or ""):
        seg = seg.strip(" ，,、：:")
        if re.search(r"#\s*refer[ea]nce\s*file\b", seg, re.IGNORECASE):
            continue
        if _MD_FIELD_LINE_RE.match(seg):
            continue
        seg = _MD_HEADING_PREFIX_RE.sub("", seg).strip(" ，,、：:")
        seg = re.sub(r"^Procedure\\?\s*", "", seg, flags=re.IGNORECASE)
        seg = re.sub(r"^.{0,20}?SOP(?:始于|详细过程如下|内容如下|如下)?[：:]?", "", seg, count=1) if "SOP" in seg[:25] else seg
        # 整段被括号包裹的元标记（如"（业务确认续跑）"）剥壳后再判 meta，避免误入覆盖检查
        meta_probe = seg.strip("（）()")
        if len(seg) < 6 or _META_UNIT_RE.match(seg) or _META_UNIT_RE.match(meta_probe):
            continue
        if _RULE_UNIT_TOKEN_RE.search(seg):
            continue
        parts = [p.strip(" ，,、") for p in re.split(r"(?=若|否则|则进入|则转|则直接)", seg)]
        for p in parts:
            if len(p) >= 6:
                units.append(p)
            elif _NUMERIC_SECTION_ONLY_RE.match(p):
                continue
            elif p and units:
                units[-1] = f"{units[-1]}，{p}"
    # 裸锚点单元（step1 markdown 把"X节点"标题单独切行时产生）无动作内容，由锚点/B4 检查覆盖，不作覆盖判定
    return [
        u
        for u in units
        if not _HEADING_UNIT_RE.match(u)
        and not _BARE_ANCHOR_UNIT_RE.match(u)
        and not _RULE_HEADING_UNIT_RE.match(u)
    ]


def _sop_sentences(sop_text: str) -> List[str]:
    return [s.strip() for s in re.split(r"[。；;！!？?\n]+", sop_text or "") if s.strip()]


def _extract_sop_enum_items(sop_text: str) -> List[str]:
    """抽取信息项枚举（顿号连接的并列名词短语），用于信息项级覆盖检查。

    只处理含 ≥2 个顿号的句子（3+ 并列项更像信息清单）；规则句整句跳过，
    异议/示例按"枚举项局部窗口"判定（单段式 SOP 一句内可同时含信息清单与拒绝描述）。
    另支持"+/＋"连接的信息项（如"缓解现金流压力+优惠截止时间"）：
    各项取逗号尾段，避免把前文条件句误判为信息项。
    """
    items: List[str] = []
    seen: set = set()
    for m in re.finditer(r"[^。；;！!？?\n]+", sop_text or ""):
        seg = m.group(0)
        if _RULE_UNIT_TOKEN_RE.search(seg):
            continue
        plus_mode = False
        if seg.count("、") >= 2:
            raw_parts = seg.split("、")
        elif re.search(r"[+＋]", seg):
            raw_parts = re.split(r"[+＋]", seg)
            plus_mode = True
        else:
            continue
        cursor = m.start()
        offset = 0
        for raw in raw_parts:
            item_start = cursor + offset
            offset += len(raw) + 1
            part = _ENUM_ITEM_LEADING_VERB_RE.sub("", raw.strip(" ，,：:（）()\"“”「」『』"))
            for sub in re.split(r"及|和|与", part):
                if plus_mode:
                    item = sub.rsplit("，", 1)[-1].strip(" ，,：:等")
                else:
                    item = sub.split("，", 1)[0].strip(" ，,：:等")
                if "：" in item:
                    item = item.rsplit("：", 1)[-1]
                if "（" in item:
                    item = item.split("（", 1)[0]
                item = re.sub(r"等[^，]{0,3}$", "", item)
                item = re.sub(r"(?<=[性度额率款])后$", "", item)  # "保费可负担性后"→"保费可负担性"（"后"为下句连接词）
                if "的" in item and len(item) > 10:
                    item = item.rsplit("的", 1)[-1]
                if re.match(r"^#{1,6}\s*\d+[.、]\s*", item):
                    continue
                if not (2 <= len(item) <= 10) or item in seen:
                    continue
                # "+" 枚举成员（紧邻加号之后）是显式信息项，豁免异议/示例窗口判定——
                # 同句前文可能含"针对…拒绝"等异议描述（如"针对首次轻度拒绝，温和说明A+优惠截止时间"）
                is_plus_member = plus_mode and item_start > 0 and sop_text[item_start - 1] in "+＋"
                if not is_plus_member and _near_example_marker(sop_text, item_start):
                    continue
                seen.add(item)
                items.append(item)
    return items


def _journey_coverage_blob(journey_data: Dict[str, Any]) -> str:
    states = [s for s in (journey_data.get("sop_states", []) or []) if isinstance(s, dict)]
    parts: List[str] = [
        str(journey_data.get("sop_title") or ""),
        str(journey_data.get("sop_description") or ""),
        json.dumps(journey_data.get("trigger_conditions") or [], ensure_ascii=False),
        json.dumps(journey_data.get("journey_triggers") or [], ensure_ascii=False),
    ]
    for s in states:
        if not isinstance(s, dict):
            continue
        parts.extend(
            [
                str(s.get("state_name") or ""),
                str(s.get("instruction") or ""),
                str(s.get("exit_condition") or ""),
                str(s.get("node_key_info") or ""),
                str(s.get("description") or ""),
            ]
        )
        for t in s.get("transitions", []) or []:
            if isinstance(t, dict):
                parts.append(str(t.get("condition") or ""))
    return " ".join(p for p in parts if p)


def _check_sop_coverage(
    journey_data: Dict[str, Any], sop_text: str, grounding_text: str = ""
) -> List[str]:
    """C1/C1b：SOP 语义单元与信息项枚举必须在 journey 全文本中有"语义触及"（只查彻底缺失）。

    grounding_text：澄清答案等扩展对照语料（反虚构方向专用）——
    C5 数字参数的「合法出处集」用它扩展（Q&A 明文出现的参数允许落地）；
    C1/C1b/C4 的覆盖要求仍只来自 SOP 正文（Q&A 的语义覆盖走 semantic_routing_map 种子链路）。
    """
    issues: List[str] = []
    states = [s for s in (journey_data.get("sop_states", []) or []) if isinstance(s, dict)]
    if not states or not sop_text.strip():
        return issues
    grounded = f"{sop_text}\n{grounding_text}" if str(grounding_text or "").strip() else sop_text
    blob_text = _journey_coverage_blob(journey_data)
    blob_ngrams = text_ngrams(blob_text)
    for unit in _split_sop_semantic_units(sop_text):
        un = text_ngrams(unit)
        if un and containment(un, blob_ngrams) < _COVERAGE_MIN_TOUCH:
            issues.append(f"coverage: SOP semantic unit not reflected in journey: `{unit[:40]}`")
    # C4：品牌/专有拉丁词（GlobalTrust 类）必须在 journey 中保留——
    # CJK bigram 包含度会掩盖整体丢失（品牌词丢失但其余语义仍在）
    for tok in sorted(set(_BRAND_TOKEN_RE.findall(sop_text))):
        if _BRAND_TOKEN_SKIP_RE.match(tok):
            continue
        if tok not in blob_text:
            issues.append(f"coverage-brand: SOP brand/proper noun not preserved in journey: `{tok}`")
    # C5：journey 中的数字+运营单位（0.8秒/2小时/50元 类）必须在输入语料（SOP+澄清答案）有出处——
    # 防 LLM 编造运营参数（约束7的确定性兜底）；%/折/位 类不计（多为程度表述）
    sop_num_units = set(_NUM_UNIT_RE.findall(grounded))
    invented_num = []
    for num, unit in _NUM_UNIT_RE.findall(blob_text):
        if (num, unit) not in sop_num_units and f"{num}{unit}" not in (invented_num or []):
            invented_num.append(f"{num}{unit}")
    for nu in invented_num[:5]:
        issues.append(f"coverage-param: journey uses numeric parameter absent from SOP (possible invention): `{nu}`")
    for item in _extract_sop_enum_items(sop_text):
        in_ = text_ngrams(item)
        if not in_ or containment(in_, blob_ngrams) >= _COVERAGE_ITEM_MIN_TOUCH:
            continue
        # 同义换写豁免：仅对 ≤4 字的 CJK 短项生效——头词（首两字）已出现在 journey 文本中，
        # 则非"彻底缺失"（如 SOP 写"挽留失败"、journey 写"挽留后仍拒绝"）；
        # 更长信息项（如"优惠截止时间"）头词常见，不适用豁免，仍按 bigram 包含度判定
        if 2 <= len(item) <= 4 and item[:2] in blob_text:
            continue
        issues.append(f"coverage-item: SOP info item not reflected in journey: `{item}`")
    return issues


def _check_fixed_script_preservation(journey_data: Dict[str, Any], sop_text: str) -> List[str]:
    """C2：SOP 引号内固定话术/专有名称必须保真出现在 journey（异议/示例类引号除外）。"""
    issues: List[str] = []
    states = [s for s in (journey_data.get("sop_states", []) or []) if isinstance(s, dict)]
    if not states or not sop_text.strip():
        return issues
    blob = _journey_coverage_blob(journey_data)
    blob_ngrams = text_ngrams(blob)
    seen: set = set()
    for m in _SCRIPT_QUOTED_RE.finditer(sop_text):
        script = str(m.group(1) or "").strip()
        if len(script) < 4 or script in seen:
            continue
        if _near_example_marker(sop_text, m.start(), m.end()):
            continue
        seen.add(script)
        if script in blob:
            continue
        if containment(text_ngrams(script), blob_ngrams) < _FIXED_SCRIPT_MIN_CONTAINMENT:
            issues.append(f"fixed-script: quoted script not preserved in journey: `{script[:40]}`")
    return issues


def collect_main_journey_validation_issues(
    journey_data: Dict[str, Any],
    *,
    sop_text: str = "",
    grounding_text: str = "",
    semantic_map: Dict[str, Any] | None = None,
) -> List[str]:
    """Run the Step8 validation contract for a main Journey."""

    issues = list(_check_journey_state_machine(journey_data))
    source = _extract_procedure_text_for_fidelity(str(sop_text or "")).strip()
    journey_blob = _journey_coverage_blob(journey_data)
    journey_han_count = len(re.findall(r"[\u4e00-\u9fff]", journey_blob))
    journey_latin_count = len(re.findall(r"[A-Za-z]", journey_blob))
    source_han_count = len(re.findall(r"[\u4e00-\u9fff]", source))
    source_latin_count = len(re.findall(r"[A-Za-z]", source))

    # Use only user-visible semantic fields here. Stable IDs and retained source
    # metadata can legitimately remain in the source language throughout Step8.
    semantic_parts: List[str] = []
    instruction_parts: List[str] = []
    for state in journey_data.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        for field in ("state_name", "instruction", "description", "exit_condition"):
            semantic_parts.append(str(state.get(field) or ""))
        instruction_parts.append(str(state.get("instruction") or ""))
        for transition in state.get("transitions") or []:
            if isinstance(transition, dict):
                semantic_parts.append(str(transition.get("condition") or ""))
                semantic_parts.append(str(transition.get("action") or ""))
    semantic_blob = "\n".join(semantic_parts)
    semantic_han_count = len(re.findall(r"[\u4e00-\u9fff]", semantic_blob))
    semantic_latin_count = len(re.findall(r"[A-Za-z]", semantic_blob))
    instruction_blob = "\n".join(instruction_parts)
    instruction_han_count = len(re.findall(r"[\u4e00-\u9fff]", instruction_blob))
    instruction_latin_count = len(re.findall(r"[A-Za-z]", instruction_blob))

    cross_language_source = bool(
        source
        and (
            (
                contains_cjk_text(source)
                and journey_latin_count >= 20
                and journey_latin_count >= max(1, journey_han_count * 2)
            )
            or (
                source_latin_count >= 20
                and source_latin_count >= max(1, source_han_count * 2)
                and (
                    (
                        instruction_han_count >= 20
                        and instruction_han_count >= max(1, instruction_latin_count * 2)
                    )
                    or (
                        not instruction_blob.strip()
                        and semantic_han_count >= 20
                        and semantic_han_count >= max(1, semantic_latin_count * 2)
                    )
                )
            )
        )
    )
    if source and not cross_language_source:
        issues.extend(_check_sop_fidelity(journey_data, source, grounding_text))
        issues.extend(_check_sop_coverage(journey_data, source, grounding_text))
        issues.extend(_check_fixed_script_preservation(journey_data, source))
    issues.extend(_check_state_field_completeness(journey_data))
    if isinstance(semantic_map, dict) and semantic_map and not cross_language_source:
        issues.extend(_check_instruction_points_coverage(journey_data, semantic_map))

    deduped: List[str] = []
    seen: set[str] = set()
    for issue in issues:
        text = str(issue or "").strip()
        if text and text not in seen:
            seen.add(text)
            deduped.append(text)
    return deduped


def _compute_quality_score(
    *,
    json_parse_errors: int,
    missing_required_paths: int,
    schema_errors: int,
    journey_schema_errors: int,
    state_machine_issues: int,
    conflict_issues: int,
    backbone_issues: int,
    contract_issues: int,
) -> int:
    """简单可解释的质量分（0-100）。

    用于 Step8 可选返工门控：分数低于阈值则建议回跳返工。
    """
    score = 100
    # 解析/结构错误权重大
    score -= min(40, json_parse_errors * 8)
    score -= min(30, missing_required_paths * 10)
    score -= min(30, schema_errors * 6)
    score -= min(30, journey_schema_errors * 3)
    score -= min(20, state_machine_issues * 3)
    score -= min(20, conflict_issues * 3)
    score -= min(20, backbone_issues * 10)
    score -= min(20, contract_issues * 4)
    if score < 0:
        score = 0
    if score > 100:
        score = 100
    return int(score)


def _partition_variable_contract_issues(
    issues: List[str], *, scenario_mode: bool
) -> Tuple[List[str], List[str]]:
    if not scenario_mode:
        return list(issues), []
    journey_issues: List[str] = []
    variable_issues: List[str] = []
    for issue in issues:
        text = str(issue or "")
        is_variable = (
            text.startswith("scenario_variable:")
            or "non-canned `variables` exceeds maximum" in text
            or ": variable[" in text
            or ": undeclared_variable_" in text
            or ": unused_variable:" in text
            or "`variables` must be a list" in text
        )
        (variable_issues if is_variable else journey_issues).append(issue)
    return journey_issues, variable_issues


_AUXILIARY_CONTRACT_MARKERS: Tuple[str, ...] = (
    "`variables` must be non-empty",
    "missing tool_impl.py",
    "local variable `",
    "has invalid or missing scope",
)

# Step8 默认仅对「结构/解析」类失败返工（validationPassed 仍检查全部主流程项）
_DEFAULT_REWORK_TRIGGER_CATEGORIES: Tuple[str, ...] = (
    "json_parse_errors",
    "missing_paths",
    "journey_schema_errors",
    "state_machine_issues",
    "source_contract_issues",
)

_SOURCE_BACKED_STRUCTURE_ADVISORY_CODES = frozenset(
    {
        "SEQUENCE_FANOUT",
        "EXCLUSIVE_AS_SEQUENCE",
        "SKIP_MANDATORY_GATE",
        "MIXED_SIBLING_CONDITION",
    }
)


def _partition_graph_review_defects(
    records: List[Dict[str, Any]],
    *,
    source_contract_expected: bool = False,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Keep source-backed hierarchy diagnostics visible without blocking rework."""
    blockers: List[Dict[str, Any]] = []
    advisories: List[Dict[str, Any]] = []
    for raw in records or []:
        item = dict(raw) if isinstance(raw, dict) else {"message": str(raw)}
        code = str(item.get("code") or "").strip().upper()
        evidence = str(
            item.get("evidence")
            or item.get("source_quote")
            or item.get("message")
            or ""
        ).strip()
        target = str(
            item.get("target_state_id")
            or item.get("expected_target_id")
            or ""
        ).strip()
        if code in _SOURCE_BACKED_STRUCTURE_ADVISORY_CODES and (
            evidence or source_contract_expected
        ):
            item["severity"] = "advisory"
            item["owner"] = item.get("owner") or "hierarchy_diagnostic"
            item["blocking"] = False
            advisories.append(item)
        else:
            blockers.append(item)
    return blockers, advisories


def _partition_contract_issues(issues: List[str]) -> Tuple[List[str], List[str]]:
    """主流程合约 vs 辅助元素（variables/tools 为空等不触发返工）。"""
    main: List[str] = []
    aux: List[str] = []
    for item in issues:
        if any(marker in item for marker in _AUXILIARY_CONTRACT_MARKERS):
            aux.append(item)
        else:
            main.append(item)
    return main, aux


def _main_pipeline_validation_failed(
    *,
    json_parse_errors: List[str],
    missing_paths: List[str],
    backbone_issues: List[str],
    schema_errors: List[str],
    journey_schema_errors: List[str],
    state_machine_issues: List[str],
    conflict_issues: List[str],
    main_contract_issues: List[str],
    source_contract_issues: List[str],
    edge_case_issues: List[str],
) -> bool:
    return bool(
        json_parse_errors
        or missing_paths
        or backbone_issues
        or schema_errors
        or journey_schema_errors
        or state_machine_issues
        or conflict_issues
        or main_contract_issues
        or source_contract_issues
        or edge_case_issues
    )


def _normalize_rework_trigger_categories(raw: Any) -> List[str]:
    if raw is None:
        return list(_DEFAULT_REWORK_TRIGGER_CATEGORIES)
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ("all", "*", "strict"):
            return [
                "json_parse_errors",
                "missing_paths",
                "backbone_issues",
                "schema_errors",
                "journey_schema_errors",
                "state_machine_issues",
                "conflict_issues",
                "main_contract_issues",
                "source_contract_issues",
                "edge_case_issues",
            ]
        if text in ("none", "off", "disabled"):
            return []
        return [text]
    if isinstance(raw, list):
        out: List[str] = []
        for item in raw:
            token = str(item or "").strip()
            if token and token not in out:
                out.append(token)
        return out
    return list(_DEFAULT_REWORK_TRIGGER_CATEGORIES)


def _main_pipeline_rework_failed(
    *,
    categories: List[str],
    json_parse_errors: List[str],
    missing_paths: List[str],
    backbone_issues: List[str],
    schema_errors: List[str],
    journey_schema_errors: List[str],
    state_machine_issues: List[str],
    conflict_issues: List[str],
    main_contract_issues: List[str],
    source_contract_issues: List[str],
    edge_case_issues: List[str],
) -> bool:
    """Return True when any configured issue category should trigger Step9 rework."""
    if not categories:
        return False
    buckets = {
        "json_parse_errors": json_parse_errors,
        "missing_paths": missing_paths,
        "backbone_issues": backbone_issues,
        "schema_errors": schema_errors,
        "journey_schema_errors": journey_schema_errors,
        "state_machine_issues": state_machine_issues,
        "conflict_issues": conflict_issues,
        "main_contract_issues": main_contract_issues,
        "source_contract_issues": source_contract_issues,
        "edge_case_issues": edge_case_issues,
    }
    for cat in categories:
        if buckets.get(cat):
            return True
    return False


def _select_rework_restart_step(
    *,
    default_step: int,
    backbone_issues: List[str],
    source_contract_issues: List[str],
    conflict_issues: List[str],
    json_parse_errors: List[str],
    missing_paths: List[str],
    schema_errors: List[str],
    journey_schema_errors: List[str],
    state_machine_issues: List[str],
    main_contract_issues: List[str],
    edge_case_issues: List[str],
) -> int:
    """Compatibility wrapper for the centralized rework planner."""

    return select_validation_rework_restart_step(
        default_step=default_step,
        backbone_issues=backbone_issues,
        source_contract_issues=source_contract_issues,
        conflict_issues=conflict_issues,
        json_parse_errors=json_parse_errors,
        missing_paths=missing_paths,
        schema_errors=schema_errors,
        journey_schema_errors=journey_schema_errors,
        state_machine_issues=state_machine_issues,
        main_contract_issues=main_contract_issues,
        edge_case_issues=edge_case_issues,
    )


def _has_cjk_text(value: Any) -> bool:
    return contains_cjk_text(value)


_LANGUAGE_CHECK_KEYS = {
    "description",
    "condition",
    "action",
    "content",
    "template",
    "remark",
    "sop_title",
    "sop_description",
    "state_name",
    "instruction",
    "chat_state",
    "exit_condition",
    "query_intent",
    "reason",
    "name",
    "title",
    "agent_description",
    "target_market",
    "primary_use_case",
    "tone",
    "trigger",
    "trigger_examples",
    "triggers",
    "node_key_info",
    "label",
    "value",
    "values",
    "default_value",
    "synonyms",
}


def _check_payload_language(
    payload: Any,
    *,
    file_path: Path,
    primary_language: str,
    key: str = "",
    issues: Optional[List[str]] = None,
) -> List[str]:
    issues = issues if issues is not None else []
    if str(primary_language or "zh-CN").strip().lower().startswith("zh"):
        return issues
    if isinstance(payload, dict):
        for k, v in payload.items():
            ks = str(k)
            if ks.endswith("_id") or ks in {"id", "agent_id", "source_sop_id", "source_node_id"}:
                continue
            _check_payload_language(v, file_path=file_path, primary_language=primary_language, key=ks, issues=issues)
    elif isinstance(payload, list):
        for item in payload:
            _check_payload_language(item, file_path=file_path, primary_language=primary_language, key=key, issues=issues)
    elif (
        isinstance(payload, str)
        and key in _LANGUAGE_CHECK_KEYS
        and natural_language_blob_wrong_language(payload, primary_language)
    ):
        issues.append(
            f"{file_path}: source-language text remains in `{key}` "
            f"for target language `{primary_language}`"
        )
    return issues


_VARIABLE_IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _check_variable_identifiers(variables: Any, file_path: Path) -> List[str]:
    issues: List[str] = []
    if not isinstance(variables, list):
        return issues
    for index, variable in enumerate(variables):
        if not isinstance(variable, dict):
            continue
        identifiers = [str(variable.get(key) or "").strip() for key in ("id", "name", "title")]
        if (
            not all(_VARIABLE_IDENTIFIER_RE.fullmatch(value) for value in identifiers)
            or len(set(identifiers)) != 1
        ):
            issues.append(
                f"{file_path}: variable[{index}] id/name/title must be identical "
                "lowercase ASCII identifiers"
            )
    return issues


def _check_edge_journey_count(step6_edge_sops: List[Dict[str, Any]]) -> List[str]:
    """校验 Step6 边缘场景数量约束：每个父节点 1~3 个。"""
    issues: List[str] = []
    if not step6_edge_sops:
        issues.append("step6_edge_case_sops is empty")
        return issues

    per_parent: Dict[str, int] = defaultdict(int)
    for item in step6_edge_sops:
        if not isinstance(item, dict):
            continue
        parent_node_id = str(item.get("parent_node_id") or "").strip()
        if parent_node_id:
            per_parent[parent_node_id] += 1

    if not per_parent:
        issues.append("step6_edge_case_sops has no valid parent_node_id")
        return issues

    for parent_node_id, cnt in per_parent.items():
        if cnt < 1 or cnt > 3:
            issues.append(
                f"edge journey count out of range for `{parent_node_id}`: {cnt} (expected 1~3)"
            )
    return issues


def _check_soft_quota_bounds(package_dir: Path, policy: Dict[str, Any], *, skip_branch: bool = False, skip_edge: bool = False) -> List[str]:
    issues: List[str] = []
    if not bool((policy or {}).get("enabled", False)):
        return issues

    agents_dir = package_dir / "agents"
    if not agents_dir.exists():
        return issues

    branch_count = 0
    edge_count = 0
    per_branch_guidelines: List[Tuple[str, int]] = []
    per_branch_observations: List[Tuple[str, int]] = []

    for agent_dir in [p for p in agents_dir.iterdir() if p.is_dir()]:
        journeys_dir = agent_dir / "02_journeys"
        if not journeys_dir.exists():
            continue
        for journey_dir in [p for p in journeys_dir.iterdir() if p.is_dir()]:
            name = journey_dir.name
            if name.startswith("branch_"):
                branch_count += 1
            if name.startswith("edge_"):
                edge_count += 1

            gfile = journey_dir / "sop_guidelines.json"
            if gfile.exists():
                try:
                    gdata = repair_json(gfile.read_text(encoding="utf-8"), return_objects=True) or {}
                except Exception:
                    gdata = {}
                gl = gdata.get("sop_scoped_guidelines", []) if isinstance(gdata, dict) else []
                if name.startswith("branch_"):
                    per_branch_guidelines.append((name, len(gl) if isinstance(gl, list) else 0))
                if name.startswith("edge_"):
                    edge_gl_cfg = (policy.get("edge_node_guidelines") or {})
                    edge_soft = int(edge_gl_cfg.get("soft_cap", 0) or 0)
                    if edge_soft > 0 and isinstance(gl, list) and len(gl) > edge_soft:
                        issues.append(f"{gfile}: edge guidelines exceeds soft_cap={edge_soft}, actual={len(gl)}")

            ofile = journey_dir / "sop_observations.json"
            if ofile.exists():
                try:
                    odata = repair_json(ofile.read_text(encoding="utf-8"), return_objects=True) or {}
                except Exception:
                    odata = {}
                obs = odata.get("sop_observations", []) if isinstance(odata, dict) else []
                if name.startswith("branch_"):
                    per_branch_observations.append((name, len(obs) if isinstance(obs, list) else 0))
                if name.startswith("edge_"):
                    edge_obs_cfg = (policy.get("edge_node_observations") or {})
                    edge_obs_soft = int(edge_obs_cfg.get("soft_cap", 0) or 0)
                    if edge_obs_soft > 0 and isinstance(obs, list) and len(obs) > edge_obs_soft:
                        issues.append(f"{ofile}: edge observations exceeds soft_cap={edge_obs_soft}, actual={len(obs)}")

    branch_soft = int(((policy.get("branch_total") or {}).get("soft_cap", 0) or 0))
    if not skip_branch and branch_soft > 0 and branch_count > branch_soft:
        issues.append(f"branch journey total exceeds soft_cap={branch_soft}, actual={branch_count}")
    branch_min = int(((policy.get("branch_total") or {}).get("minimum_keep", 0) or 0))
    if not skip_branch and branch_min > 0 and branch_count < branch_min:
        issues.append(f"branch journey total below minimum_keep={branch_min}, actual={branch_count}")

    edge_soft = int(((policy.get("edge_total") or {}).get("soft_cap", 0) or 0))
    if not skip_edge and edge_soft > 0 and edge_count > edge_soft:
        issues.append(f"edge journey total exceeds soft_cap={edge_soft}, actual={edge_count}")
    edge_min = int(((policy.get("edge_total") or {}).get("minimum_keep", 0) or 0))
    if not skip_edge and edge_min > 0 and edge_count < edge_min:
        issues.append(f"edge journey total below minimum_keep={edge_min}, actual={edge_count}")

    branch_gl_soft = int(((policy.get("branch_node_guidelines") or {}).get("soft_cap", 0) or 0))
    if not skip_branch and branch_gl_soft > 0:
        for name, cnt in per_branch_guidelines:
            if cnt > branch_gl_soft:
                issues.append(f"{name}: branch guidelines exceeds soft_cap={branch_gl_soft}, actual={cnt}")

    branch_obs_soft = int(((policy.get("branch_node_observations") or {}).get("soft_cap", 0) or 0))
    if not skip_branch and branch_obs_soft > 0:
        for name, cnt in per_branch_observations:
            if cnt > branch_obs_soft:
                issues.append(f"{name}: branch observations exceeds soft_cap={branch_obs_soft}, actual={cnt}")

    return issues



def _extract_sop_states(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    states = payload.get("sop_states") or payload.get("states")
    if isinstance(states, list):
        return [x for x in states if isinstance(x, dict)]
    nested = payload.get("sop")
    if isinstance(nested, dict):
        return _extract_sop_states(nested)
    return []


def _tool_ids_from_meta_payload(payload: Any) -> Set[str]:
    ids: Set[str] = set()
    if not isinstance(payload, dict):
        return ids
    tools = payload.get("tools")
    if isinstance(tools, list):
        for item in tools:
            if isinstance(item, dict):
                tid = str(item.get("tool_id") or item.get("id") or "").strip()
                if tid:
                    ids.add(tid)
    tid = str(payload.get("tool_id") or payload.get("id") or "").strip()
    if tid:
        ids.add(tid)
    return ids


def _check_tool_reference_integrity(agent_dir: Path) -> List[str]:
    issues: List[str] = []
    referenced: Set[str] = set()

    rules_dir = agent_dir / "01_agent_rules"
    gfile = rules_dir / "agent_guidelines.json"
    if gfile.exists():
        try:
            gdata = repair_json(gfile.read_text(encoding="utf-8"), return_objects=True) or {}
            gl = gdata.get("agent_guidelines", []) if isinstance(gdata, dict) else []
            for guideline in gl:
                if isinstance(guideline, dict):
                    referenced.update(str(x).strip() for x in (guideline.get("tool_ids") or []) if str(x).strip())
        except Exception as exc:
            issues.append(f"{gfile}: unable to inspect guideline tool references: {type(exc).__name__}: {exc}")

    journeys_dir = agent_dir / "02_journeys"
    if journeys_dir.exists():
        for sop_file in journeys_dir.rglob("sop.json"):
            try:
                sop_data = repair_json(sop_file.read_text(encoding="utf-8"), return_objects=True) or {}
            except Exception as exc:
                issues.append(f"{sop_file}: unable to inspect SOP tool references: {type(exc).__name__}: {exc}")
                continue
            for state in _extract_sop_states(sop_data):
                state_id = str(state.get("state_id") or state.get("id") or "").strip()
                for tool_id in [str(x).strip() for x in (state.get("tool_ids") or state.get("tools") or []) if str(x).strip()]:
                    referenced.add(tool_id)
                    if not state_id:
                        issues.append(f"{sop_file}: state with tool `{tool_id}` missing state_id")

    existing: Set[str] = set()
    tools_dir = agent_dir / "03_tools"
    if tools_dir.exists():
        for meta_file in tools_dir.rglob("tool_meta.json"):
            try:
                meta = repair_json(meta_file.read_text(encoding="utf-8"), return_objects=True) or {}
            except Exception as exc:
                issues.append(f"{meta_file}: invalid tool_meta.json: {type(exc).__name__}: {exc}")
                continue
            ids = _tool_ids_from_meta_payload(meta)
            if not ids:
                issues.append(f"{meta_file}: tool_meta.json missing tool_id")
            existing.update(ids)

    for tool_id in sorted(referenced - existing):
        issues.append(f"{agent_dir}: references missing tool_meta for `{tool_id}`")
    return issues

def _check_relationship_integrity(package_dir: Path, policy: Dict[str, Any]) -> List[str]:
    issues: List[str] = []
    if not bool((policy or {}).get("enabled", True)):
        return issues

    # observation 元素已整体下线：默认不再要求 guideline↔observation 闭环链接
    require_obs = bool((policy or {}).get("require_guideline_observation_links", False))
    require_cr = bool((policy or {}).get("require_guideline_response_links", True))
    agents_dir = package_dir / "agents"
    if not agents_dir.exists():
        return issues

    for agent_dir in [p for p in agents_dir.iterdir() if p.is_dir()]:
        rules_dir = agent_dir / "01_agent_rules"
        if rules_dir.exists():
            gfile = rules_dir / "agent_guidelines.json"
            ofile = rules_dir / "agent_observations.json"
            cfile = rules_dir / "agent_canned_responses.json"
            try:
                gdata = repair_json(gfile.read_text(encoding="utf-8"), return_objects=True) if gfile.exists() else {}
                odata = repair_json(ofile.read_text(encoding="utf-8"), return_objects=True) if ofile.exists() else {}
                cdata = repair_json(cfile.read_text(encoding="utf-8"), return_objects=True) if cfile.exists() else {}
            except Exception:
                gdata, odata, cdata = {}, {}, {}
            gl = gdata.get("agent_guidelines", []) if isinstance(gdata, dict) else []
            obs = odata.get("agent_observations", []) if isinstance(odata, dict) else []
            crs = cdata.get("agent_canned_responses", []) if isinstance(cdata, dict) else []
            gl_ids = {str(x.get("guideline_id", "")).strip() for x in gl if isinstance(x, dict)}
            obs_ids = {str(x.get("observation_id", "")).strip() for x in obs if isinstance(x, dict)}
            cr_ids = {str(x.get("canned_response_id", "")).strip() for x in crs if isinstance(x, dict)}

            if require_obs:
                for g in gl:
                    if not isinstance(g, dict):
                        continue
                    gid = str(g.get("guideline_id", "")).strip()
                    deps = [str(x).strip() for x in (g.get("dependencies") or []) if str(x).strip()]
                    bind_obs = [str(x).strip() for x in (g.get("bind_observation_ids") or []) if str(x).strip()]
                    if not deps and not bind_obs:
                        issues.append(f"{gfile}: agent guideline `{gid}` missing observation links")
                    for oid in deps + bind_obs:
                        if oid not in obs_ids:
                            issues.append(f"{gfile}: agent guideline `{gid}` references missing observation `{oid}`")
                for o in obs if isinstance(obs, list) else []:
                    if not isinstance(o, dict):
                        continue
                    oid = str(o.get("observation_id", "")).strip()
                    bind_gl = [str(x).strip() for x in (o.get("bind_guideline_ids") or []) if str(x).strip()]
                    if not bind_gl:
                        issues.append(f"{ofile}: agent observation `{oid}` missing bind_guideline_ids")
                    for gid in bind_gl:
                        if gid not in gl_ids:
                            issues.append(f"{ofile}: agent observation `{oid}` references missing guideline `{gid}`")

            for g in gl:
                if not isinstance(g, dict):
                    continue
                gid = str(g.get("guideline_id", "")).strip()
                bind_cr = [str(x).strip() for x in (g.get("bind_canned_response_ids") or []) if str(x).strip()]
                if require_cr and not bind_cr:
                    issues.append(f"{gfile}: agent guideline `{gid}` missing canned response links")
                for cid in bind_cr:
                    if cid not in cr_ids:
                        issues.append(f"{gfile}: agent guideline `{gid}` references missing canned response `{cid}`")
                    else:
                        canned_item = next(
                            (
                                item
                                for item in crs
                                if isinstance(item, dict)
                                and str(item.get("canned_response_id") or "").strip() == cid
                            ),
                            {},
                        )
                        reverse_ids = [
                            str(x).strip()
                            for x in (canned_item.get("bind_guideline_ids") or [])
                            if str(x).strip()
                        ]
                        if gid not in reverse_ids:
                            issues.append(
                                f"{gfile}: agent guideline `{gid}` and canned `{cid}` are not bidirectionally bound"
                            )
            for cr in crs if isinstance(crs, list) else []:
                if not isinstance(cr, dict):
                    continue
                cid = str(cr.get("canned_response_id", "")).strip()
                bind_gl = [str(x).strip() for x in (cr.get("bind_guideline_ids") or []) if str(x).strip()]
                if not bind_gl:
                    issues.append(f"{cfile}: agent canned `{cid}` missing bind_guideline_ids")
                for gid in bind_gl:
                    if gid not in gl_ids:
                        issues.append(f"{cfile}: agent canned `{cid}` references missing guideline `{gid}`")
                    else:
                        guideline_item = next(
                            (
                                item
                                for item in gl
                                if isinstance(item, dict)
                                and str(item.get("guideline_id") or "").strip() == gid
                            ),
                            {},
                        )
                        reverse_ids = [
                            str(x).strip()
                            for x in (guideline_item.get("bind_canned_response_ids") or [])
                            if str(x).strip()
                        ]
                        if cid not in reverse_ids:
                            issues.append(
                                f"{cfile}: canned `{cid}` and agent guideline `{gid}` are not bidirectionally bound"
                            )

        journeys_dir = agent_dir / "02_journeys"
        if not journeys_dir.exists():
            continue
        for journey_dir in [p for p in journeys_dir.iterdir() if p.is_dir()]:
            gfile = journey_dir / "sop_guidelines.json"
            ofile = journey_dir / "sop_observations.json"
            cfile = journey_dir / "sop_canned_responses.json"
            sop_file = journey_dir / "sop.json"

            gdata = {}
            odata = {}
            cdata = {}
            sop_data = {}
            try:
                if gfile.exists():
                    gdata = repair_json(gfile.read_text(encoding="utf-8"), return_objects=True) or {}
                if ofile.exists():
                    odata = repair_json(ofile.read_text(encoding="utf-8"), return_objects=True) or {}
                if cfile.exists():
                    cdata = repair_json(cfile.read_text(encoding="utf-8"), return_objects=True) or {}
                if sop_file.exists():
                    sop_data = repair_json(sop_file.read_text(encoding="utf-8"), return_objects=True) or {}
            except Exception:
                continue

            gl = gdata.get("sop_scoped_guidelines", []) if isinstance(gdata, dict) else []
            obs = odata.get("sop_observations", []) if isinstance(odata, dict) else []
            crs = cdata.get("sop_canned_responses", []) if isinstance(cdata, dict) else []
            sop_id = str((sop_data or {}).get("sop_id") or (gdata or {}).get("sop_id") or "").strip()

            gl_ids = {str(x.get("guideline_id", "")).strip() for x in gl if isinstance(x, dict)}
            obs_ids = {str(x.get("observation_id", "")).strip() for x in obs if isinstance(x, dict)}
            cr_ids = {str(x.get("canned_response_id", "")).strip() for x in crs if isinstance(x, dict)}

            if require_obs:
                for g in gl:
                    if not isinstance(g, dict):
                        continue
                    gid = str(g.get("guideline_id", "")).strip()
                    deps = [str(x).strip() for x in (g.get("dependencies") or []) if str(x).strip()]
                    bind_obs = [str(x).strip() for x in (g.get("bind_observation_ids") or []) if str(x).strip()]
                    if not deps and not bind_obs:
                        issues.append(f"{gfile}: guideline `{gid}` missing observation links")
                    for oid in deps + bind_obs:
                        if oid not in obs_ids:
                            issues.append(f"{gfile}: guideline `{gid}` references missing observation `{oid}`")

            for g in gl:
                if not isinstance(g, dict):
                    continue
                gid = str(g.get("guideline_id", "")).strip()
                bind_cr = [str(x).strip() for x in (g.get("bind_canned_response_ids") or []) if str(x).strip()]
                if require_cr and not bind_cr:
                    issues.append(f"{gfile}: guideline `{gid}` missing canned response links")
                for cid in bind_cr:
                    if cid not in cr_ids:
                        issues.append(f"{gfile}: guideline `{gid}` references missing canned response `{cid}`")
                    else:
                        canned_item = next(
                            (
                                item
                                for item in crs
                                if isinstance(item, dict)
                                and str(item.get("canned_response_id") or "").strip() == cid
                            ),
                            {},
                        )
                        reverse_ids = [
                            str(x).strip()
                            for x in (canned_item.get("bind_guideline_ids") or [])
                            if str(x).strip()
                        ]
                        if gid not in reverse_ids:
                            issues.append(
                                f"{gfile}: guideline `{gid}` and canned `{cid}` are not bidirectionally bound"
                            )
            for cr in crs if isinstance(crs, list) else []:
                if not isinstance(cr, dict):
                    continue
                cid = str(cr.get("canned_response_id", "")).strip()
                bind_gl = [str(x).strip() for x in (cr.get("bind_guideline_ids") or []) if str(x).strip()]
                if not bind_gl:
                    issues.append(f"{cfile}: canned `{cid}` missing bind_guideline_ids")
                for gid in bind_gl:
                    if gid not in gl_ids:
                        issues.append(f"{cfile}: canned `{cid}` references missing guideline `{gid}`")
                    else:
                        guideline_item = next(
                            (
                                item
                                for item in gl
                                if isinstance(item, dict)
                                and str(item.get("guideline_id") or "").strip() == gid
                            ),
                            {},
                        )
                        reverse_ids = [
                            str(x).strip()
                            for x in (guideline_item.get("bind_canned_response_ids") or [])
                            if str(x).strip()
                        ]
                        if cid not in reverse_ids:
                            issues.append(
                                f"{cfile}: canned `{cid}` and guideline `{gid}` are not bidirectionally bound"
                            )

            if sop_id:
                for g in gl:
                    if not isinstance(g, dict):
                        continue
                    gid = str(g.get("guideline_id", "")).strip()
                    source_sop_id = str(g.get("source_sop_id", "")).strip()
                    if source_sop_id and source_sop_id != sop_id:
                        issues.append(f"{gfile}: guideline `{gid}` source_sop_id mismatch ({source_sop_id} != {sop_id})")
                for o in obs:
                    if not isinstance(o, dict):
                        continue
                    oid = str(o.get("observation_id", "")).strip()
                    source_sop_id = str(o.get("source_sop_id", "")).strip()
                    if source_sop_id and source_sop_id != sop_id:
                        issues.append(f"{ofile}: observation `{oid}` source_sop_id mismatch ({source_sop_id} != {sop_id})")

    return issues


def _collect_relationship_metrics(package_dir: Path) -> Dict[str, int]:
    metrics = {
        "journey_count": 0,
        "guideline_total": 0,
        "observation_total": 0,
        "canned_total": 0,
        "guideline_with_observation_links": 0,
        "guideline_with_response_links": 0,
        "observation_with_source_sop": 0,
        "canned_with_bind_guideline": 0,
    }
    agents_dir = package_dir / "agents"
    if not agents_dir.exists():
        return metrics

    for agent_dir in [p for p in agents_dir.iterdir() if p.is_dir()]:
        journeys_dir = agent_dir / "02_journeys"
        if not journeys_dir.exists():
            continue
        for journey_dir in [p for p in journeys_dir.iterdir() if p.is_dir()]:
            metrics["journey_count"] += 1
            gfile = journey_dir / "sop_guidelines.json"
            ofile = journey_dir / "sop_observations.json"
            cfile = journey_dir / "sop_canned_responses.json"

            gdata = {}
            odata = {}
            cdata = {}
            try:
                if gfile.exists():
                    gdata = repair_json(gfile.read_text(encoding="utf-8"), return_objects=True) or {}
                if ofile.exists():
                    odata = repair_json(ofile.read_text(encoding="utf-8"), return_objects=True) or {}
                if cfile.exists():
                    cdata = repair_json(cfile.read_text(encoding="utf-8"), return_objects=True) or {}
            except Exception:
                continue

            gl = gdata.get("sop_scoped_guidelines", []) if isinstance(gdata, dict) else []
            obs = odata.get("sop_observations", []) if isinstance(odata, dict) else []
            crs = cdata.get("sop_canned_responses", []) if isinstance(cdata, dict) else []

            if isinstance(gl, list):
                metrics["guideline_total"] += len(gl)
                for g in gl:
                    if not isinstance(g, dict):
                        continue
                    deps = g.get("dependencies", []) or []
                    bind_obs = g.get("bind_observation_ids", []) or []
                    bind_cr = g.get("bind_canned_response_ids", []) or []
                    if (isinstance(deps, list) and len(deps) > 0) or (isinstance(bind_obs, list) and len(bind_obs) > 0):
                        metrics["guideline_with_observation_links"] += 1
                    if isinstance(bind_cr, list) and len(bind_cr) > 0:
                        metrics["guideline_with_response_links"] += 1

            if isinstance(obs, list):
                metrics["observation_total"] += len(obs)
                for o in obs:
                    if isinstance(o, dict) and str(o.get("source_sop_id", "")).strip():
                        metrics["observation_with_source_sop"] += 1

            if isinstance(crs, list):
                metrics["canned_total"] += len(crs)
                for c in crs:
                    if not isinstance(c, dict):
                        continue
                    bind_gl = c.get("bind_guideline_ids", []) or []
                    if isinstance(bind_gl, list) and len([x for x in bind_gl if str(x).strip()]) > 0:
                        metrics["canned_with_bind_guideline"] += 1

    return metrics


async def step8_validation_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 8(v2): final validation and release gate started")
    # Step8 validates the canonical package. Step9 is translation-only.
    validation_language = str(context.get("primary_language") or "zh-CN")
    output_dir = Path(context.get("output_dir", "./output/step8_validation"))
    output_dir.mkdir(parents=True, exist_ok=True)
    log_dir = Path(context.get("step_log_dir", output_dir / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    msg_dir = Path(context.get("step_message_archive_dir", output_dir / "message_archive"))
    msg_dir.mkdir(parents=True, exist_ok=True)
    step_log_file = log_dir / "step8_validation.log"
    archive_file = msg_dir / "step8_validation_messages.jsonl"

    def _append_log(msg: str):
        with open(step_log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] {msg}\n")

    def _append_archive(event: str, payload: dict):
        with open(archive_file, "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"ts": datetime.now().isoformat(), "event": event, "payload": payload},
                    ensure_ascii=False,
                )
                + "\n"
            )

    _append_log("Step8 validation started")

    try:
        output_base = Path(context.get("output_base_dir", output_dir.parent))
        package_dir = output_base / "parlant_agent_config"
        if not package_dir.exists():
            # 兼容 Step7 目录内副本
            alt = output_base / "step7_config_assembly" / "parlant_agent_config"
            if alt.exists():
                package_dir = alt
            else:
                raise ValueError("Step8 requires parlant_agent_config generated by Step7")
        _append_archive("input_loaded", {"package_dir": str(package_dir)})

        # 1) JSON 可解析性（json_repair）
        raw_ctx_cfg = context.get("config") or {}
        raw_orch_cfg = getattr(orchestrator, "config", {}) or {}
        sys_cfg = (
            (raw_ctx_cfg.get("system_config") if isinstance(raw_ctx_cfg, dict) else {})
            or (raw_ctx_cfg if isinstance(raw_ctx_cfg, dict) else {})
            or (raw_orch_cfg.get("system_config") if isinstance(raw_orch_cfg, dict) else {})
            or (raw_orch_cfg if isinstance(raw_orch_cfg, dict) else {})
            or {}
        )
        guideline_quality_policy = (sys_cfg.get("guideline_quality", {}) or {})
        json_files = _collect_json_files(package_dir)
        preprocess_report = context.get("package_json_preprocess_report")
        if not isinstance(preprocess_report, dict):
            # Direct/legacy handler calls remain read-only. The canonical stage
            # owns optional repair writes before invoking validation.
            preprocess_report = preprocess_json_files(
                json_files,
                write_repairs=False,
            ).to_dict()
        json_parse_errors = list(preprocess_report.get("parse_errors") or [])
        json_auto_fixed = list(preprocess_report.get("auto_fixed") or [])

        # 2) 关键结构校验
        required_dirs = [
            package_dir / "agents",
        ]
        missing_paths = [str(p) for p in required_dirs if not p.exists()]
        main_states_for_review: List[Dict[str, Any]] = []

        # 3) JSON Schema 校验（关键文件）
        schema_errors: List[str] = []
        journey_schema_errors: List[str] = []
        state_machine_issues: List[str] = []
        conflict_issues: List[str] = []
        contract_issues: List[str] = []
        scenario_variable_mode = str(context.get("agent_scenario") or "") in {"inbound", "outbound"}
        if scenario_variable_mode:
            contract_issues.extend(
                f"scenario_variable:{issue}"
                for issue in (context.get("scenario_variable_binding_issues") or [])
            )
        auxiliary_contract_issues: List[str] = []
        source_contract_issues: List[str] = []
        source_contract_advisories: List[str] = []
        source_contract_defect_records: List[Dict[str, Any]] = []
        edge_case_issues: List[str] = []
        source_contract_cfg = (sys_cfg.get("source_contract_gate", {}) or {})
        source_contract_enabled = bool(source_contract_cfg.get("enabled", True))
        source_contract_mode = str(source_contract_cfg.get("mode") or "enforce").strip().lower()
        source_contract_expected = bool(context.get("source_contract_expected", False))
        state_description_policy = resolve_main_state_description_policy(sys_cfg)
        step1_source_dir = output_base / "step1_objective_alignment_main_sop"
        source_text = str(context.get("raw_main_sop_text") or "").strip()
        if not source_text:
            for source_path in (
                step1_source_dir / "main_sop.raw.txt",
                step1_source_dir / "main_sop.source.md",
            ):
                if source_path.exists():
                    try:
                        source_text = source_path.read_text(encoding="utf-8").strip()
                    except Exception:
                        source_text = ""
                    if source_text:
                        break

        manifest_path = step1_source_dir / "sop_requirement_manifest.json"
        source_manifest = (
            context.get("sop_requirement_manifest")
            if isinstance(context.get("sop_requirement_manifest"), dict)
            else load_requirement_manifest(manifest_path)
        )
        if source_contract_enabled and not source_text:
            message = "[SOURCE_TEXT_MISSING] immutable main SOP source is unavailable"
            (source_contract_issues if source_contract_expected and source_contract_mode == "enforce" else source_contract_advisories).append(message)
        if source_contract_enabled and not source_manifest:
            if source_contract_expected:
                message = f"[SOURCE_MANIFEST_MISSING] expected manifest at {manifest_path}"
                (source_contract_issues if source_contract_mode == "enforce" else source_contract_advisories).append(message)
            if source_text:
                source_doc = parse_sop_document(source_text)
                source_manifest = build_requirement_manifest(
                    source_text,
                    source_mode=(
                        str(context.get("main_sop_source_mode") or "")
                        or ("hierarchy" if source_doc.hierarchy_detected else "flat")
                    ),
                    nodes=source_doc.nodes,
                    parse_diagnostics=source_doc.parse_diagnostics,
                )
                if not source_contract_expected:
                    source_contract_advisories.append(
                        "[SOURCE_CONTRACT_DEGRADED] manifest rebuilt during Step8 for legacy input"
                    )
        if source_contract_enabled and source_text and source_manifest:
            integrity = [format_contract_issue(item) for item in validate_manifest_integrity(source_manifest, source_text)]
            if source_contract_mode == "enforce":
                source_contract_issues.extend(integrity)
            else:
                source_contract_advisories.extend(integrity)

        def _record_source_contract(result: Dict[str, Any]) -> None:
            source_contract_defect_records.extend(
                contract_result_to_quality_defects(result, owner="generation")
            )
            blockers = [
                format_contract_issue(item)
                for item in (result.get("blockers") or [])
                if isinstance(item, dict)
            ]
            advisories = [
                format_contract_issue(item)
                for item in (result.get("advisories") or [])
                if isinstance(item, dict)
            ]
            # Flat-only：存在 block 边契约时，BRANCH_MISSING / TERMINAL_CLASS_MISMATCH 强制 enforce。
            # Hierarchy 契约路径保持原 mode，避免改变有格式 Gate 行为。
            _flat_force_codes = ("BRANCH_MISSING", "TERMINAL_CLASS_MISMATCH")
            _flat_force_enforce = False
            try:
                from ..utils.sop_flat_stage_compiler import flat_block_branch_contracts

                _flat_force_enforce = bool(flat_block_branch_contracts(source_manifest))
            except Exception:
                _flat_force_enforce = False
            if _flat_force_enforce and source_contract_mode != "enforce":
                forced: List[str] = []
                rest: List[str] = []
                for item in blockers:
                    if any(code in item for code in _flat_force_codes):
                        forced.append(item)
                    else:
                        rest.append(item)
                source_contract_issues.extend(forced)
                source_contract_advisories.extend(rest)
            elif source_contract_mode == "enforce":
                source_contract_issues.extend(blockers)
            else:
                source_contract_advisories.extend(blockers)
            source_contract_advisories.extend(advisories)

        agent_dirs = [p for p in (package_dir / "agents").glob("*") if p.is_dir()] if (package_dir / "agents").exists() else []
        metadata_schema = {
            "type": "object",
            "properties": {
                "agent_id": {"type": "string"},
                "agent_name": {"type": "string"},
            },
            "required": ["agent_id", "agent_name"],
        }
        guidelines_schema = {
            "type": "object",
            "properties": {
                "agent_guidelines": {"type": "array"},
            },
            "required": ["agent_guidelines"],
        }
        for ad in agent_dirs:
            metadata_file = ad / "00_agent_base" / "agent_metadata.json"
            if metadata_file.exists():
                try:
                    data = repair_json(metadata_file.read_text(encoding="utf-8"), return_objects=True)
                    jsonschema_validate(instance=data, schema=metadata_schema)
                    contract_issues.extend(_check_payload_language(data, file_path=metadata_file, primary_language=validation_language))
                    for required_key in ("target_market", "primary_use_case", "variables"):
                        if required_key not in data:
                            contract_issues.append(f"{metadata_file}: missing required key `{required_key}`")
                    vars_value = data.get("variables", [])
                    if not isinstance(vars_value, list):
                        contract_issues.append(f"{metadata_file}: `variables` must be a list")
                    elif (
                        len(vars_value) if scenario_variable_mode else count_limited_runtime_variables(vars_value, ad)
                    ) > int(
                        (sys_cfg.get("variable_extract") or {}).get("scenario_max_variables", 20)
                        if scenario_variable_mode else variable_extract_settings()["max_variables"]
                    ):
                        limited_variable_count = (
                            len(vars_value) if scenario_variable_mode
                            else count_limited_runtime_variables(vars_value, ad)
                        )
                        variable_limit = (
                            (sys_cfg.get("variable_extract") or {}).get("scenario_max_variables", 20)
                            if scenario_variable_mode else variable_extract_settings()["max_variables"]
                        )
                        contract_issues.append(
                            f"{metadata_file}: non-canned `variables` exceeds maximum "
                            f"{variable_limit} "
                            f"(actual={limited_variable_count}, total={len(vars_value)})"
                        )
                    elif len(vars_value) == 0:
                        auxiliary_contract_issues.append(
                            f"{metadata_file}: `variables` is empty (allowed, no rework)"
                        )
                    else:
                        contract_issues.extend(
                            _check_variable_identifiers(vars_value, metadata_file)
                        )
                        if scenario_variable_mode:
                            from ..utils.scenario_variable_binding import audit_scenario_agent_variables

                            variable_usage_issues = audit_scenario_agent_variables(ad, vars_value)
                        else:
                            variable_usage_issues = validate_agent_variable_usage(vars_value, ad)
                        contract_issues.extend(
                            f"{metadata_file}: {issue}" for issue in variable_usage_issues
                        )
                except Exception as e:
                    schema_errors.append(f"{metadata_file}: {type(e).__name__}: {e}")

            semantic_file = ad / "00_agent_base" / "agent_semantic.json"
            if not semantic_file.exists():
                contract_issues.append(f"{ad}: missing 00_agent_base/agent_semantic.json")
            else:
                try:
                    semantic_data = repair_json(semantic_file.read_text(encoding="utf-8"), return_objects=True)
                    contract_issues.extend(_check_payload_language(semantic_data, file_path=semantic_file, primary_language=validation_language))
                    variables = semantic_data.get("variables", [])
                    if isinstance(variables, list):
                        contract_issues.extend(
                            _check_variable_identifiers(variables, semantic_file)
                        )
                        for v in variables:
                            if not isinstance(v, dict):
                                continue
                            title = str(v.get("title") or v.get("name") or "").strip()
                            if v.get("source_journey") and not (v.get("used_by") or v.get("description")):
                                auxiliary_contract_issues.append(
                                    f"{semantic_file}: local variable `{title or '<unknown>'}` "
                                    f"missing used_by/description (non-blocking)"
                                )
                except Exception as e:
                    contract_issues.append(f"{semantic_file}: parse_error {type(e).__name__}: {e}")

            guidelines_file = ad / "01_agent_rules" / "agent_guidelines.json"
            if guidelines_file.exists():
                try:
                    data = repair_json(guidelines_file.read_text(encoding="utf-8"), return_objects=True)
                    jsonschema_validate(instance=data, schema=guidelines_schema)
                    contract_issues.extend(_check_payload_language(data, file_path=guidelines_file, primary_language=validation_language))
                    global_guidelines = data.get("agent_guidelines", []) or []
                    for guideline_index, guideline in enumerate(global_guidelines):
                        if isinstance(guideline, dict) and guideline.get("priority") != 1:
                            contract_issues.append(
                                f"{guidelines_file}: agent_guidelines[{guideline_index}].priority "
                                f"must be 1 (got {guideline.get('priority')!r})"
                            )
                    conflict_issues.extend(
                        _detect_guideline_duplicates(global_guidelines, guidelines_file)
                    )
                    conflict_issues.extend(
                        _detect_vague_guideline_conditions(
                            global_guidelines,
                            guidelines_file,
                            policy=guideline_quality_policy,
                        )
                    )
                    min_global_guidelines = int(
                        (guideline_quality_policy or {}).get("min_global_guidelines", 0) or 0
                    )
                    max_global_guidelines = int(
                        (guideline_quality_policy or {}).get("max_global_guidelines", 20) or 20
                    )
                    if min_global_guidelines > 0 and len(global_guidelines) < min_global_guidelines:
                        conflict_issues.append(
                            f"{guidelines_file}: global guideline count "
                            f"{len(global_guidelines)} below minimum {min_global_guidelines}"
                        )
                    elif len(global_guidelines) > max_global_guidelines:
                        conflict_issues.append(
                            f"{guidelines_file}: global guideline count "
                            f"{len(global_guidelines)} exceeds maximum {max_global_guidelines}"
                        )
                    # 语义级同层重合校验（step7 已去重，此处兜底防回归）
                    for _i, _ga in enumerate(global_guidelines):
                        if not isinstance(_ga, dict):
                            continue
                        for _gb in global_guidelines[_i + 1 :]:
                            if isinstance(_gb, dict) and guideline_similarity(_ga, _gb) >= 0.6:
                                conflict_issues.append(
                                    f"{guidelines_file}: semantic overlap "
                                    f"`{_ga.get('guideline_id')}` ~= `{_gb.get('guideline_id')}`"
                                )
                                break
                except Exception as e:
                    schema_errors.append(f"{guidelines_file}: {type(e).__name__}: {e}")

            # C6：canned 话术参数出处检查（§24 R2-F7）——日期/数字参数须在 SOP+澄清答案有出处
            canned_file = ad / "01_agent_rules" / "agent_canned_responses.json"
            if canned_file.exists():
                try:
                    _cdata = repair_json(canned_file.read_text(encoding="utf-8"), return_objects=True)
                    _crs = _cdata.get("agent_canned_responses") if isinstance(_cdata, dict) else []
                    _fid_sop_text_c = _extract_procedure_text_for_fidelity(
                        source_text
                        or str(context.get("source_main_sop_markdown") or "")
                        or str(context.get("main_sop_markdown") or "")
                    )
                    _fid_grounding_c = clarification_answers_text(context.get("clarification_answers"))
                    for _cpi in _check_canned_param_grounding(
                        _crs, f"{_fid_sop_text_c}\n{_fid_grounding_c}"
                    ):
                        conflict_issues.append(f"{canned_file}: {_cpi}")
                    # C8：canned↔guideline 对齐与保真（§26）
                    _gdata = repair_json(guidelines_file.read_text(encoding="utf-8"), return_objects=True) if guidelines_file.exists() else {}
                    _gls = _gdata.get("agent_guidelines") if isinstance(_gdata, dict) else []
                    for _cai in _check_canned_guideline_alignment(_crs, _gls):
                        conflict_issues.append(f"{canned_file}: {_cai}")
                except Exception as e:
                    schema_errors.append(f"{canned_file}: {type(e).__name__}: {e}")

            # journey 级 schema/一致性检查
            journeys_dir = ad / "02_journeys"
            # §24 B3：instruction_points 完备性对照（来自 step3 语义分层产物，每次 agent 目录加载一次）
            _step3_semantic_map: Dict[str, Any] = {}
            try:
                _refined_path = output_base / "step3_global_rules_and_glossary" / "step3_refined_main_sop.json"
                if _refined_path.exists():
                    _refined_obj = repair_json(_refined_path.read_text(encoding="utf-8"), return_objects=True)
                    if isinstance(_refined_obj, dict) and isinstance(_refined_obj.get("sop_semantic_map"), dict):
                        _step3_semantic_map = _refined_obj["sop_semantic_map"]
            except Exception:
                _step3_semantic_map = {}
            if journeys_dir.exists():
                sop_schema = {
                    "type": "object",
                    "properties": {
                        "sop_id": {"type": "string"},
                        "sop_title": {"type": "string"},
                        "sop_states": {"type": "array"},
                    },
                    "required": ["sop_id", "sop_states"],
                }
                sop_guidelines_schema = {
                    "type": "object",
                    "properties": {
                        "sop_id": {"type": "string"},
                        "sop_scoped_guidelines": {"type": "array"},
                    },
                    "required": ["sop_id"],
                }
                sop_observations_schema = {
                    "type": "object",
                    "properties": {
                        "sop_id": {"type": "string"},
                        "sop_observations": {"type": "array"},
                    },
                    "required": ["sop_id"],
                }

                for journey_folder in [p for p in journeys_dir.glob("*") if p.is_dir()]:
                    sop_file = journey_folder / "sop.json"
                    sop_guidelines_file = journey_folder / "sop_guidelines.json"
                    sop_observations_file = journey_folder / "sop_observations.json"

                    # sop.json
                    if sop_file.exists():
                        try:
                            sop_data = repair_json(sop_file.read_text(encoding="utf-8"), return_objects=True)
                            sop_file_hash_at_load = journey_content_hash(sop_data)
                            jsonschema_validate(instance=sop_data, schema=sop_schema)
                            contract_issues.extend(_check_payload_language(sop_data, file_path=sop_file, primary_language=validation_language))
                            if str(sop_data.get("sop_type") or "").strip().lower() == "main":
                                main_states_for_review = [
                                    state for state in sop_data.get("sop_states") or []
                                    if isinstance(state, dict)
                                ]
                                _fid_sop_text = _extract_procedure_text_for_fidelity(
                                    source_text
                                    or str(context.get("source_main_sop_markdown") or "")
                                    or str(context.get("main_sop_markdown") or "")
                                )
                                # 反虚构对照语料扩展：澄清答案（questions）属合法输入出处（§24 A1）
                                _fid_grounding = clarification_answers_text(
                                    context.get("clarification_answers")
                                )
                                for _main_issue in collect_main_journey_validation_issues(
                                    sop_data,
                                    sop_text=_fid_sop_text,
                                    grounding_text=_fid_grounding,
                                    semantic_map=_step3_semantic_map,
                                ):
                                    state_machine_issues.append(
                                        f"{sop_file}: {_main_issue}"
                                    )
                                if (
                                    source_contract_enabled
                                    and source_contract_expected
                                    and state_description_policy.get("enabled")
                                    and state_description_policy.get("require_for_new_tasks")
                                ):
                                    _description_issues = validate_main_state_descriptions(
                                        sop_data,
                                        required=True,
                                        duplicate_threshold=float(
                                            state_description_policy.get("duplicate_threshold") or 0.9
                                        ),
                                    )
                                    _description_bucket = (
                                        source_contract_issues
                                        if source_contract_mode == "enforce"
                                        else source_contract_advisories
                                    )
                                    _description_bucket.extend(
                                        f"{sop_file}: {issue}" for issue in _description_issues
                                    )
                                if source_contract_enabled and source_manifest:
                                    _record_source_contract(
                                        validate_journey_contract(sop_data, source_manifest)
                                    )
                                    _repair_audit_path = (
                                        output_base
                                        / "step7_config_assembly"
                                        / "main_sop_repair_audit.json"
                                    )
                                    _repair_audit: Dict[str, Any] = {}
                                    if _repair_audit_path.exists():
                                        try:
                                            _repair_audit = repair_json(
                                                _repair_audit_path.read_text(encoding="utf-8"),
                                                return_objects=True,
                                            )
                                        except Exception:
                                            _repair_audit = {}
                                    _record_source_contract(
                                        validate_repair_audit(sop_data, _repair_audit)
                                    )
                                    _mutator_audit_path = (
                                        output_base
                                        / "step7_config_assembly"
                                        / "main_sop_mutator_audit.json"
                                    )
                                    _mutator_bucket = (
                                        source_contract_issues
                                        if source_contract_mode == "enforce"
                                        else source_contract_advisories
                                    )
                                    if not _mutator_audit_path.exists():
                                        _mutator_bucket.append(
                                            f"{sop_file}: main_sop_mutator_audit.json missing"
                                        )
                                    else:
                                        try:
                                            _mutator_audit = repair_json(
                                                _mutator_audit_path.read_text(encoding="utf-8"),
                                                return_objects=True,
                                            )
                                            _mutator_records = [
                                                item
                                                for item in (_mutator_audit.get("executions") or [])
                                                if isinstance(item, dict)
                                            ]
                                            for _issue in validate_mutator_execution_records(
                                                _mutator_records
                                            ):
                                                _mutator_bucket.append(
                                                    f"{sop_file}: mutator audit: {_issue}"
                                                )
                                            audit_final_hash = str(
                                                _mutator_audit.get("final_output_hash") or ""
                                            )
                                            if audit_final_hash != sop_file_hash_at_load:
                                                _mutator_bucket.append(
                                                    f"{sop_file}: mutator audit final hash mismatch "
                                                    f"(audit={audit_final_hash}, file={sop_file_hash_at_load})"
                                                )
                                        except Exception as _mutator_exc:
                                            _mutator_bucket.append(
                                                f"{sop_file}: invalid mutator audit: {_mutator_exc}"
                                            )
                            if str(sop_data.get("sop_type") or "").strip().lower() == "main":
                                _, sanitize_patches = sanitize_main_sop_state_fields(sop_data)
                                if sanitize_patches:
                                    contract_issues.append(
                                        f"{sop_file}: main sop has fixable field issues "
                                        f"({sanitize_patches[0]}{'...' if len(sanitize_patches) > 1 else ''})"
                                    )
                                gate = validate_main_sop_quality(sop_data)
                                for item in gate.get("issues") or []:
                                    if str(item.get("severity") or "") == "error":
                                        contract_issues.append(
                                            f"{sop_file}: {item.get('rule_id')}: {item.get('message')}"
                                        )
                            elif str(sop_data.get("sop_type") or "").strip().lower() == "branch":
                                states = sop_data.get("sop_states") or []
                                fork_ok, fork_issues = validate_branch_intent_fork_targets(states)
                                if not fork_ok:
                                    for fi in fork_issues:
                                        state_machine_issues.append(f"{sop_file}: {fi}")
                            else:
                                for issue in _check_journey_state_machine(sop_data):
                                    state_machine_issues.append(f"{sop_file}: {issue}")
                            if "parent_node_id" in sop_data:
                                contract_issues.append(f"{sop_file}: legacy key `parent_node_id` found, expected `parent_state_id`")
                        except Exception as e:
                            journey_schema_errors.append(f"{sop_file}: {type(e).__name__}: {e}")
                    else:
                        journey_schema_errors.append(f"{journey_folder}: missing sop.json")

                    # sop_guidelines.json
                    if sop_guidelines_file.exists():
                        try:
                            gdata = repair_json(sop_guidelines_file.read_text(encoding="utf-8"), return_objects=True)
                            jsonschema_validate(instance=gdata, schema=sop_guidelines_schema)
                            contract_issues.extend(_check_payload_language(gdata, file_path=sop_guidelines_file, primary_language=validation_language))

                            # exclusions/dependencies 环路与自依赖检查
                            guidelines = gdata.get("sop_scoped_guidelines", []) or []
                            for guideline_index, guideline in enumerate(guidelines):
                                if isinstance(guideline, dict) and guideline.get("priority") != 1:
                                    contract_issues.append(
                                        f"{sop_guidelines_file}: "
                                        f"sop_scoped_guidelines[{guideline_index}].priority "
                                        f"must be 1 (got {guideline.get('priority')!r})"
                                    )
                            conflict_issues.extend(
                                _detect_guideline_duplicates(guidelines, sop_guidelines_file)
                            )
                            conflict_issues.extend(
                                _detect_vague_guideline_conditions(
                                    guidelines,
                                    sop_guidelines_file,
                                    policy=guideline_quality_policy,
                                )
                            )
                            min_journey_guidelines = int(
                                (guideline_quality_policy or {}).get("min_journey_guidelines", 1) or 1
                            )
                            max_journey_guidelines = int(
                                (guideline_quality_policy or {}).get("max_journey_guidelines", 5) or 5
                            )
                            if len(guidelines) < min_journey_guidelines:
                                conflict_issues.append(
                                    f"{sop_guidelines_file}: journey guideline count "
                                    f"{len(guidelines)} below minimum {min_journey_guidelines}"
                                )
                            elif len(guidelines) > max_journey_guidelines:
                                conflict_issues.append(
                                    f"{sop_guidelines_file}: journey guideline count "
                                    f"{len(guidelines)} exceeds maximum {max_journey_guidelines}"
                                )
                            # 跨层重合校验：journey 级规则不得与全局规则语义重合（全局优先）
                            if guidelines and guidelines_file.exists():
                                try:
                                    _gdata = repair_json(
                                        guidelines_file.read_text(encoding="utf-8"),
                                        return_objects=True,
                                    )
                                    _globals = (
                                        _gdata.get("agent_guidelines", []) or []
                                        if isinstance(_gdata, dict)
                                        else []
                                    )
                                    for _jg in guidelines:
                                        if not isinstance(_jg, dict):
                                            continue
                                        for _gg in _globals:
                                            if isinstance(_gg, dict) and guideline_similarity(
                                                _jg, _gg
                                            ) >= 0.55:
                                                conflict_issues.append(
                                                    f"{sop_guidelines_file}: cross-layer overlap "
                                                    f"`{_jg.get('guideline_id')}` ~= global "
                                                    f"`{_gg.get('guideline_id')}`"
                                                )
                                                break
                                except Exception:
                                    pass
                            dep_edges: Dict[str, List[str]] = defaultdict(list)
                            ex_edges: Dict[str, List[str]] = defaultdict(list)
                            for g in guidelines:
                                if not isinstance(g, dict):
                                    continue
                                gid = g.get("guideline_id")
                                if not gid:
                                    continue
                                for dep in g.get("dependencies", []) or []:
                                    if dep == gid:
                                        conflict_issues.append(f"{sop_guidelines_file}: self dependency `{gid}`")
                                    dep_edges[gid].append(dep)
                                for ex in g.get("exclusions", []) or []:
                                    if ex == gid:
                                        conflict_issues.append(f"{sop_guidelines_file}: self exclusion `{gid}`")
                                    ex_edges[gid].append(ex)

                            if _detect_cycle_in_graph(dep_edges):
                                conflict_issues.append(f"{sop_guidelines_file}: dependency cycle detected")
                            if _detect_cycle_in_graph(ex_edges):
                                conflict_issues.append(f"{sop_guidelines_file}: exclusion cycle detected")

                            # Basic language gate for en-US runs.
                            primary_language = validation_language
                            if primary_language == "en-US":
                                for g in guidelines:
                                    if not isinstance(g, dict):
                                        continue
                                    if _has_cjk_text(g.get("condition", "")) or _has_cjk_text(g.get("action", "")):
                                        contract_issues.append(f"{sop_guidelines_file}: CJK text found in en-US guideline")
                        except Exception as e:
                            journey_schema_errors.append(f"{sop_guidelines_file}: {type(e).__name__}: {e}")

                    # sop_observations.json（可选：parlant_output.generate_sop_observations=false 时不校验）
                    if generate_sop_observations_enabled(sys_cfg) and sop_observations_file.exists():
                        try:
                            odata = repair_json(sop_observations_file.read_text(encoding="utf-8"), return_objects=True)
                            jsonschema_validate(instance=odata, schema=sop_observations_schema)
                            contract_issues.extend(_check_payload_language(odata, file_path=sop_observations_file, primary_language=validation_language))
                        except Exception as e:
                            journey_schema_errors.append(f"{sop_observations_file}: {type(e).__name__}: {e}")

            # Tool implementation contract: every tool dir should contain tool_impl.py.
            tools_dir = ad / "03_tools"
            if tools_dir.exists():
                for tool_dir in [p for p in tools_dir.glob("*") if p.is_dir()]:
                    if (tool_dir / "tool_meta.json").exists() and not (tool_dir / "tool_impl.py").exists():
                        auxiliary_contract_issues.append(
                            f"{tool_dir}: missing tool_impl.py (tools optional, no rework)"
                        )

        if source_contract_enabled and source_text:
            _record_source_contract(
                validate_candidate_grounding(
                    collect_package_candidate_fields(package_dir),
                    source_text=source_text,
                    approved_grounding_text=clarification_answers_text(
                        context.get("clarification_answers")
                    ),
                )
            )

        # 主干约束校验（来自 Step2）
        main_backbone = context.get("main_sop_backbone", {}) or {}
        if not main_backbone:
            output_base_dir = output_dir.parent
            candidate_files = [
                output_base_dir / "step2_requirement_clarification" / "result.json",
                output_base_dir / "step2_objective_alignment_main_sop" / "step2_main_sop_backbone.json",
                output_base_dir / "step2_objective_alignment_main_sop" / "result.json",
                output_base_dir / "dimension_analysis" / "main_sop_backbone.json",
            ]
            for p in candidate_files:
                if not p.exists():
                    continue
                try:
                    loaded = repair_json(p.read_text(encoding="utf-8"), return_objects=True)
                    if isinstance(loaded, dict) and loaded.get("main_sop_nodes"):
                        main_backbone = loaded
                        context["main_sop_backbone"] = main_backbone
                        break
                    if isinstance(loaded, dict):
                        nested = loaded.get("main_sop_backbone")
                        if isinstance(nested, dict) and nested.get("main_sop_nodes"):
                            main_backbone = nested
                            context["main_sop_backbone"] = main_backbone
                            break
                except Exception:
                    # 忽略回退加载异常，继续按已有 context 校验并在报告中暴露问题
                    pass
        nodes = main_backbone.get("main_sop_nodes", []) or []
        backbone_issues: List[str] = []
        if not nodes:
            backbone_issues.append("main_sop_backbone missing in context")

        # Step6 边缘场景数量约束校验（每个 parent_node_id: 1~3）
        step5_enabled = is_step_enabled(sys_cfg, 5)
        step6_enabled = is_step_enabled(sys_cfg, 6)
        step6_edge_sops: List[Dict[str, Any]] = []
        if step6_enabled:
            if isinstance(context.get("step6_edge_case_sops"), list):
                step6_edge_sops = context.get("step6_edge_case_sops") or []
            else:
                step6_file = output_base / "step6_edge_cases" / "step6_edge_case_sops.json"
                if step6_file.exists():
                    try:
                        loaded_edge = repair_json(step6_file.read_text(encoding="utf-8"), return_objects=True)
                        if isinstance(loaded_edge, list):
                            step6_edge_sops = loaded_edge
                    except Exception as e:
                        edge_case_issues.append(
                            f"{step6_file}: parse_error {type(e).__name__}: {e}"
                        )
            edge_case_issues.extend(_check_edge_journey_count(step6_edge_sops))
        else:
            logger.info("Step8 validation: Step6 disabled, skipping edge journey count validation")
        soft_quota_policy = (sys_cfg.get("soft_quota_policy", {}) or {})
        soft_quota_issues = _check_soft_quota_bounds(
            package_dir, soft_quota_policy,
            skip_branch=not step5_enabled,
            skip_edge=not step6_enabled,
        )
        contract_issues.extend(soft_quota_issues)
        relationship_policy = (sys_cfg.get("relationship_policy", {}) or {})
        relationship_issues = _check_relationship_integrity(package_dir, relationship_policy)
        contract_issues.extend(relationship_issues)
        agents_dir_for_tools = package_dir / "agents"
        if agents_dir_for_tools.exists():
            for agent_dir_for_tools in [p for p in agents_dir_for_tools.iterdir() if p.is_dir()]:
                contract_issues.extend(_check_tool_reference_integrity(agent_dir_for_tools))
        relationship_metrics = _collect_relationship_metrics(package_dir)

        main_contract_issues, partitioned_aux = _partition_contract_issues(contract_issues)
        auxiliary_contract_issues.extend(partitioned_aux)
        contract_issues = main_contract_issues

        graph_review_defect_records = _graph_review_rework_records(
            context, main_states=main_states_for_review
        )
        graph_review_blockers, graph_review_advisories = _partition_graph_review_defects(
            graph_review_defect_records,
            source_contract_expected=source_contract_expected,
        )
        graph_review_defect_messages = [
            f"[{item.get('code')}] {item.get('source_node_id') or item.get('node_id')}: {item.get('message')}"
            for item in graph_review_blockers
        ]
        graph_review_advisory_messages = [
            f"[{item.get('code')}] {item.get('source_node_id') or item.get('node_id')}: {item.get('message')}"
            for item in graph_review_advisories
        ]
        for issue in graph_review_defect_messages:
            if issue not in backbone_issues:
                backbone_issues.append(issue)
        source_contract_defect_records.extend(graph_review_blockers)
        source_contract_advisories.extend(graph_review_advisory_messages)

        # 变量合同失败仍阻止发布，但不改变主 Journey 的质量分。
        journey_contract_issues, variable_contract_issues = _partition_variable_contract_issues(
            main_contract_issues, scenario_mode=scenario_variable_mode
        )
        package_quality_score = _compute_quality_score(
            json_parse_errors=len(json_parse_errors),
            missing_required_paths=len(missing_paths),
            schema_errors=len(schema_errors),
            journey_schema_errors=len(journey_schema_errors),
            state_machine_issues=len(state_machine_issues),
            conflict_issues=len(conflict_issues),
            backbone_issues=len(backbone_issues),
            contract_issues=len(main_contract_issues) + len(source_contract_issues),
        )
        # 质量分与可选返工门控
        quality_score = _compute_quality_score(
            json_parse_errors=len(json_parse_errors),
            missing_required_paths=len(missing_paths),
            schema_errors=len(schema_errors),
            journey_schema_errors=len(journey_schema_errors),
            state_machine_issues=len(state_machine_issues),
            conflict_issues=len(conflict_issues),
            backbone_issues=len(backbone_issues),
            contract_issues=len(journey_contract_issues) + len(source_contract_issues),
        )
        private_enabled = bool(context.get("private_knowledge_enabled", False))
        private_used = bool(context.get("private_knowledge_used", False))
        private_source = str(context.get("private_knowledge_source", "") or "")
        private_reason = str(context.get("private_knowledge_reason", "") or "")
        private_items = int(context.get("private_knowledge_items_count", 0) or 0)
        quality_gate_cfg = (sys_cfg.get("step8_quality_gate", {}) or {})
        quality_gate_enabled = bool(quality_gate_cfg.get("enabled", False))
        quality_threshold = int(quality_gate_cfg.get("rework_trigger_threshold", 80))
        v8_gate = (
            sys_cfg.get("step8_validation_gate")
            or sys_cfg.get("step9_validation_gate")
            or {}
        )
        v8_rework_enabled = bool(v8_gate.get("enabled", True))
        rework_on_main_only = bool(v8_gate.get("rework_on_main_pipeline_only", True))
        configured_rework_restart_step = int(v8_gate.get("rework_restart_step", 3))
        max_rework_rounds = int(v8_gate.get("max_rework_rounds", 1))
        main_pipeline_failed = _main_pipeline_validation_failed(
            json_parse_errors=json_parse_errors,
            missing_paths=missing_paths,
            backbone_issues=backbone_issues,
            schema_errors=schema_errors,
            journey_schema_errors=journey_schema_errors,
            state_machine_issues=state_machine_issues,
            conflict_issues=conflict_issues,
            main_contract_issues=main_contract_issues,
            source_contract_issues=source_contract_issues,
            edge_case_issues=edge_case_issues,
        )
        passed = not main_pipeline_failed
        rework_trigger_categories = _normalize_rework_trigger_categories(
            v8_gate.get("rework_trigger_categories")
        )
        rework_pipeline_failed = _main_pipeline_rework_failed(
            categories=rework_trigger_categories,
            json_parse_errors=json_parse_errors,
            missing_paths=missing_paths,
            backbone_issues=backbone_issues,
            schema_errors=schema_errors,
            journey_schema_errors=journey_schema_errors,
            state_machine_issues=state_machine_issues,
            conflict_issues=conflict_issues,
            main_contract_issues=main_contract_issues,
            source_contract_issues=source_contract_issues,
            edge_case_issues=edge_case_issues,
        )
        rework_restart_step = _select_rework_restart_step(
            default_step=configured_rework_restart_step,
            backbone_issues=backbone_issues,
            source_contract_issues=source_contract_issues,
            conflict_issues=conflict_issues,
            json_parse_errors=json_parse_errors,
            missing_paths=missing_paths,
            schema_errors=schema_errors,
            journey_schema_errors=journey_schema_errors,
            state_machine_issues=state_machine_issues,
            main_contract_issues=main_contract_issues,
            edge_case_issues=edge_case_issues,
        )

        # Step8 返工：仅主流程失败时回跳（variables/tools 为空不返工）
        rework_required = False
        if v8_rework_enabled:
            rework_on_failed = bool(v8_gate.get("rework_on_failed", True))
            score_threshold = int(v8_gate.get("rework_trigger_threshold", quality_threshold))
            score_rework = bool(v8_gate.get("rework_on_low_score", False)) or quality_gate_enabled
            if rework_on_main_only:
                rework_required = bool(
                    (rework_on_failed and rework_pipeline_failed)
                    or (
                        score_rework
                        and quality_score < score_threshold
                        and rework_pipeline_failed
                    )
                )
            else:
                strict_failed = rework_pipeline_failed or bool(auxiliary_contract_issues)
                rework_required = bool(
                    (score_rework and quality_score < score_threshold)
                    or (rework_on_failed and strict_failed)
                )

        error_rework_records = [
            item
            for item in source_contract_defect_records
            if isinstance(item, dict) and item.get("severity") == "error"
        ]
        shadow = context.get("main_journey_shadow") or {}
        shadow_draft = (
            shadow.get("main_journey_draft")
            if isinstance(shadow, dict)
            else {}
        ) or {}
        shadow_state_ids = {
            str(state.get("state_id") or state.get("node_id") or "").strip()
            for state in (
                shadow_draft.get("sop_states")
                or shadow_draft.get("states")
                or []
            )
            if isinstance(state, dict)
            and str(state.get("state_id") or state.get("node_id") or "").strip()
        }
        rework_executable = False
        if rework_required and error_rework_records and shadow_state_ids:
            rework_executable = any(
                str(item.get("source_node_id") or "").strip() in shadow_state_ids
                and str(item.get("expected_target_id") or "").strip()
                in shadow_state_ids
                and str(item.get("expected_condition") or "").strip()
                and (
                    str(item.get("repairability") or "") == "deterministic"
                    or bool(item.get("allowed_operations"))
                )
                for item in error_rework_records
            )

        validation_report_lines = [
            "# Step 8 Validation Report",
            "",
            f"- generated_at: {datetime.now().isoformat()}",
            f"- package_dir: `{package_dir}`",
            f"- json_files_checked: {len(json_files)}",
            f"- passed: {passed}",
            f"- passed_main_pipeline: {passed}",
            f"- auxiliary_contract_issues: {len(auxiliary_contract_issues)}",
            "",
            "## JSON Parse Errors",
        ] + ([f"- {x}" for x in json_parse_errors] if json_parse_errors else ["- 无"]) + [
            "",
            "## JSON Schema Errors",
        ] + ([f"- {x}" for x in schema_errors] if schema_errors else ["- 无"]) + [
            "",
            "## Journey Schema Errors",
        ] + ([f"- {x}" for x in journey_schema_errors] if journey_schema_errors else ["- 无"]) + [
            "",
            "## State Machine Issues",
        ] + ([f"- {x}" for x in state_machine_issues] if state_machine_issues else ["- 无"]) + [
            "",
            "## Guideline Conflict Issues",
        ] + ([f"- {x}" for x in conflict_issues] if conflict_issues else ["- 无"]) + [
            "",
            "## Contract Issues (main pipeline)",
        ] + ([f"- {x}" for x in main_contract_issues] if main_contract_issues else ["- 无"]) + [
            "",
            "## Source Contract Issues (blocking)",
        ] + ([f"- {x}" for x in source_contract_issues] if source_contract_issues else ["- 无"]) + [
            "",
            "## Source Contract Advisories (non-blocking)",
        ] + (
            [f"- {x}" for x in source_contract_advisories]
            if source_contract_advisories
            else ["- 无"]
        ) + [
            "",
            "## Auxiliary Contract Notes (non-blocking)",
        ] + (
            [f"- {x}" for x in auxiliary_contract_issues]
            if auxiliary_contract_issues
            else ["- 无"]
        ) + [
            "",
            "## Relationship Metrics",
            f"- journey_count: {relationship_metrics.get('journey_count', 0)}",
            f"- guideline_total: {relationship_metrics.get('guideline_total', 0)}",
            f"- observation_total: {relationship_metrics.get('observation_total', 0)}",
            f"- canned_total: {relationship_metrics.get('canned_total', 0)}",
            f"- guideline_with_observation_links: {relationship_metrics.get('guideline_with_observation_links', 0)}",
            f"- guideline_with_response_links: {relationship_metrics.get('guideline_with_response_links', 0)}",
            f"- observation_with_source_sop: {relationship_metrics.get('observation_with_source_sop', 0)}",
            f"- canned_with_bind_guideline: {relationship_metrics.get('canned_with_bind_guideline', 0)}",
            "",
            "## Edge Journey Count Issues",
        ] + ([f"- {x}" for x in edge_case_issues] if edge_case_issues else ["- 无"]) + [
            "",
            "## Missing Required Paths",
        ] + ([f"- {x}" for x in missing_paths] if missing_paths else ["- 无"]) + [
            "",
            "## Main Backbone Checks",
        ] + ([f"- {x}" for x in backbone_issues] if backbone_issues else ["- 无"]) + [
            "",
            "## Private Knowledge Injection",
            f"- enabled: {private_enabled}",
            f"- used: {private_used}",
            f"- source: `{private_source}`" if private_source else "- source: 无",
            f"- reason: {private_reason or 'n/a'}",
            f"- items_count: {private_items}",
            "",
        ]

        write_markdown("\n".join(validation_report_lines), str(output_dir / "step8_validation_report.md"))

        compliance_certificate = {
            "generated_at": datetime.now().isoformat(),
            "passed": passed,
            "quality_score": quality_score,
            "package_quality_score": package_quality_score,
            "score_policy_version": "journey-v2-variable-isolated" if scenario_variable_mode else "legacy-v1",
            "checks": {
                "json_parse_errors": len(json_parse_errors),
                "json_auto_fixed": len(json_auto_fixed),
                "schema_errors": len(schema_errors),
                "journey_schema_errors": len(journey_schema_errors),
                "state_machine_issues": len(state_machine_issues),
                "conflict_issues": len(conflict_issues),
                "contract_issues": len(main_contract_issues),
                "variable_contract_issues": len(variable_contract_issues),
                "source_contract_issues": len(source_contract_issues),
                "source_contract_advisories": len(source_contract_advisories),
                "auxiliary_contract_issues": len(auxiliary_contract_issues),
                "edge_case_issues": len(edge_case_issues),
                "missing_required_paths": len(missing_paths),
                "main_backbone_issues": len(backbone_issues),
                "backbone_advisories": len(graph_review_advisories),
                "main_pipeline_failed": main_pipeline_failed,
                "relationship_metrics": relationship_metrics,
            },
        }
        write_json(compliance_certificate, str(output_dir / "step8_compliance_certificate.json"))

        # 4) 产出正式目录（仅在校验通过时生成最终版本）
        final_dir = output_base / "final_parlant_config"
        if passed:
            if final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            shutil.copytree(package_dir, final_dir)
        elif final_dir.exists():
            # Never expose a stale package from an earlier successful run as
            # the official output for the current failed validation attempt.
            shutil.rmtree(final_dir, ignore_errors=True)
        _append_archive(
            "output_written",
            {
                "passed": passed,
                "json_files_checked": len(json_files),
                "schema_errors": len(schema_errors),
                "journey_schema_errors": len(journey_schema_errors),
                "state_machine_issues": len(state_machine_issues),
                "conflict_issues": len(conflict_issues),
                "final_dir": str(final_dir) if passed else "",
            },
        )
        _append_log("Step8 validation completed")

        return {
            "passed": passed,
            "output_files": [
                "step8_validation_report.md",
                "step8_compliance_certificate.json",
                *( [str(final_dir)] if passed else [] ),
            ],
            "metadata": {
                "json_files_checked": len(json_files),
                "json_parse_errors": len(json_parse_errors),
                "json_auto_fixed": len(json_auto_fixed),
                "schema_errors": len(schema_errors),
                "journey_schema_errors": len(journey_schema_errors),
                "state_machine_issues": len(state_machine_issues),
                "conflict_issues": len(conflict_issues),
                "contract_issues": len(main_contract_issues),
                "variable_contract_issues": len(variable_contract_issues),
                "source_contract_issues": len(source_contract_issues),
                "source_contract_advisories": len(source_contract_advisories),
                "auxiliary_contract_issues": len(auxiliary_contract_issues),
                "edge_case_issues": len(edge_case_issues),
                "missing_required_paths": len(missing_paths),
                "main_backbone_issues": len(backbone_issues),
                "main_pipeline_failed": main_pipeline_failed,
                "rework_pipeline_failed": rework_pipeline_failed,
                "rework_trigger_categories": rework_trigger_categories,
                "quality_score": quality_score,
                "package_quality_score": package_quality_score,
                "score_policy_version": "journey-v2-variable-isolated" if scenario_variable_mode else "legacy-v1",
                "rework_required": rework_required,
                "rework_reason": (
                    "Step8 structural validation failed (rework_trigger_categories)"
                    if rework_required
                    else (
                        "Step8 validation failed but not in rework categories"
                        if main_pipeline_failed
                        else ""
                    )
                ),
                "rework_restart_step": rework_restart_step,
                "rework_executable": rework_executable,
                "max_rework_rounds": max_rework_rounds,
                "private_knowledge_enabled": private_enabled,
                "private_knowledge_used": private_used,
                "private_knowledge_source": private_source,
                "private_knowledge_reason": private_reason,
                "private_knowledge_items_count": private_items,
                "issue_samples": {
                    "contract_issues": main_contract_issues[:20],
                    "source_contract_issues": source_contract_issues[:20],
                    "source_contract_advisories": source_contract_advisories[:20],
                    "conflict_issues": conflict_issues[:20],
                    "state_machine_issues": state_machine_issues[:20],
                    "backbone_advisories": graph_review_advisory_messages[:20],
                    "journey_schema_errors": journey_schema_errors[:20],
                    "schema_errors": schema_errors[:20],
                },
                "journey_rework_defects": (
                    (
                        graph_review_defect_messages[:12]
                        + state_machine_issues[:20]
                        + source_contract_issues[:8]
                    )
                    if rework_required
                    else []
                ),
                "journey_rework_defect_records": (
                    [
                        item
                        for item in source_contract_defect_records
                        if item.get("severity") == "error"
                    ][:24]
                    if rework_required
                    else []
                ),
            },
            "journey_rework_defects": (
                (
                    graph_review_defect_messages[:12]
                    + state_machine_issues[:20]
                    + source_contract_issues[:8]
                )
                if rework_required
                else []
            ),
            "journey_rework_defect_records": (
                [
                    item
                    for item in source_contract_defect_records
                    if item.get("severity") == "error"
                ][:24]
                if rework_required
                else []
            ),
        }
    except Exception as e:
        _append_log(f"Step8 validation failed: {type(e).__name__}: {e}")
        _append_archive(
            "error",
            {"error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()},
        )
        raise
