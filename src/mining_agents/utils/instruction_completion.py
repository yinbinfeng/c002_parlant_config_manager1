"""instruction 缺陷补全兜底（§24 A3）。

当主 SOP 重写器 keep_input 回退或其输出仍残留缺陷 instruction（空/过短/半句截断）时，
用一次轻量 LLM 调用基于节点自身材料（名称/key_info/exit_condition）补写完整 instruction。

边界：
- 僵尸/元注释节点不在此修复（那是规划层结构问题，由 gate 红灯拦截）；
- 补写只做句子级修复，不新增/删除节点、不改流转；
- 采纳有硬守卫（长度/句型/元注释），不合格保留原文由 gate 判红——缺陷不外发绿灯。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from json_repair import repair_json

from .context_signal_catalog import render_mining_prompt
from .logger import logger
from .language_utils import english_instruction_is_actionable, is_english_language
from .sentence_shape import (
    looks_truncated_sentence,
    META_ZOMBIE_INSTRUCTION_RE as _META_ZOMBIE_RE,
    META_SOURCE_ANNOTATION_RE as _META_SOURCE_ANNOTATION_RE,
)

_MIN_INSTRUCTION_LEN = 20


def _is_defective_instruction(instr: str, primary_language: str = "zh-CN") -> bool:
    t = str(instr or "").strip()
    if not t:
        return True
    if len(t) < 10:
        return True
    if is_english_language(primary_language) and not english_instruction_is_actionable(t):
        return True
    return looks_truncated_sentence(t)


def find_defective_instruction_states(
    sop: Dict[str, Any], primary_language: str = "zh-CN"
) -> List[Dict[str, Any]]:
    """返回 instruction 为空/过短/截断的节点（僵尸节点除外——结构问题不在这里修）。"""
    if not isinstance(sop, dict):
        return []
    out: List[Dict[str, Any]] = []
    for s in sop.get("sop_states") or []:
        if not isinstance(s, dict):
            continue
        instr = str(s.get("instruction") or "")
        if not _is_defective_instruction(instr, primary_language):
            continue
        if _META_ZOMBIE_RE.search(instr):
            continue
        out.append(s)
    return out


def _build_completion_prompt(
    state: Dict[str, Any], business_desc: str, output_language: str
) -> str:
    key_info = state.get("node_key_info")
    key_info_text = (
        key_info.strip()
        if isinstance(key_info, str)
        else json.dumps(key_info, ensure_ascii=False)
        if key_info
        else "（无）"
    )
    return render_mining_prompt(
        "journey/instruction_complete_prompt.txt",
        business_desc=str(business_desc or "")[:400],
        state_id=state.get("state_id"),
        state_name=state.get("state_name"),
        key_info_text=key_info_text,
        exit_condition=str(state.get("exit_condition") or "")[:200],
        instruction=str(state.get("instruction") or "")[:200],
        output_language=output_language,
    )


async def complete_defective_instructions_via_llm(
    *,
    sop: Dict[str, Any],
    orchestrator: Any,
    business_desc: str,
    primary_language: str = "zh-CN",
    context: Dict[str, Any] | None = None,
) -> int:
    """对缺陷 instruction 逐节点补写并就地采纳，返回修复条数。"""
    defective = find_defective_instruction_states(sop, primary_language)
    if not defective:
        return 0
    try:
        await orchestrator.initialize_agent(
            agent_type="CoordinatorAgent", agent_name="MainSOPInstructionCompleter"
        )
        agent = orchestrator.agents.get("MainSOPInstructionCompleter")
    except Exception as exc:
        logger.warning("instruction 补全 agent 初始化失败，跳过兜底: {}", exc)
        return 0
    if agent is None:
        return 0

    lang = str(primary_language or "zh-CN").strip()
    output_language = (
        "中文"
        if lang.lower().startswith("zh")
        else "English (en-US)"
        if lang.lower().startswith("en")
        else lang
    )
    fixed = 0
    if context is not None:
        prompt = (
            "一次性修复下列所有 instruction。保持 state_id 不变，仅输出 JSON："
            '{"repairs":[{"state_id":"...","instruction":"..."}]}。\n'
            f"业务描述：{business_desc}\n输出语言：{output_language}\n"
            + json.dumps(defective, ensure_ascii=False, indent=2)
        )
        try:
            raw = await agent.call_llm(
                prompt,
                context={
                    **context,
                    "task": "complete_defective_instructions_batch",
                    "call_purpose": "api3.step8.instruction.batch_repair",
                },
            )
            parsed = repair_json(str(raw or ""), return_objects=True)
            repairs = parsed.get("repairs") if isinstance(parsed, dict) else []
            by_id = {
                str(item.get("state_id") or "").strip(): item
                for item in defective
                if isinstance(item, dict)
            }
            for repair in repairs if isinstance(repairs, list) else []:
                if not isinstance(repair, dict):
                    continue
                sid = str(repair.get("state_id") or "").strip()
                cand = str(repair.get("instruction") or "").strip()
                if sid not in by_id or len(cand) < _MIN_INSTRUCTION_LEN:
                    continue
                if looks_truncated_sentence(cand) or _META_ZOMBIE_RE.search(cand):
                    continue
                if is_english_language(primary_language) and not english_instruction_is_actionable(cand):
                    continue
                by_id[sid]["instruction"] = cand
                fixed += 1
            return fixed
        except Exception as exc:
            logger.warning("instruction 批量补全调用失败: {}", exc)
            return 0
    for s in defective:
        sid = str(s.get("state_id") or "")
        try:
            prompt = _build_completion_prompt(s, business_desc, output_language)
            resp = await agent.call_llm(
                prompt, context={"task": "complete_defective_instruction"}
            )
            cand = str(resp or "").strip().strip("「」\"'“”‘’").strip()
            cand = cand.split("\n")[0].strip() if "\n" in cand else cand
            if len(cand) < _MIN_INSTRUCTION_LEN:
                logger.info(
                    "instruction 补全未采纳（过短 len={}）: {}", len(cand), sid
                )
                continue
            if (
                looks_truncated_sentence(cand)
                or _META_ZOMBIE_RE.search(cand)
                or _META_SOURCE_ANNOTATION_RE.search(cand)
                or (
                    is_english_language(primary_language)
                    and not english_instruction_is_actionable(cand)
                )
            ):
                logger.info("instruction 补全未采纳（句型/元注释不合格）: {}", sid)
                continue
            s["instruction"] = cand
            fixed += 1
        except Exception as exc:
            logger.warning("instruction 补全调用失败: {} ({})", sid, exc)
    if fixed:
        logger.info("instruction 缺陷补全兜底: 修复 {}/{} 个节点", fixed, len(defective))
    return fixed


_B3_ISSUE_RE = re.compile(r"instruction-incomplete: node (\S+) misses instruction point `([^`]+)`")


def fill_missing_instruction_points_from_source(
    *,
    sop: Dict[str, Any],
    semantic_map: Dict[str, Any] | None,
) -> int:
    """Restore missing Step3 instruction points without another model call.

    The semantic map contains source-backed quotes that have already passed the
    Step3 evidence audit.  Preserve those details in ``node_key_info`` so the
    runtime instruction stays concise while Step8 and Step9 evaluate the same
    final payload.  Returns the number of nodes changed.
    """
    if not isinstance(sop, dict) or not isinstance(semantic_map, dict):
        return 0
    try:
        from ..steps.step8_validation import _check_instruction_points_coverage
    except Exception:
        return 0

    missing_prefixes: Dict[str, List[str]] = {}
    for issue in _check_instruction_points_coverage(sop, semantic_map):
        match = _B3_ISSUE_RE.search(issue)
        if match:
            missing_prefixes.setdefault(match.group(1), []).append(match.group(2))
    if not missing_prefixes:
        return 0

    source_points: Dict[str, List[str]] = {}
    for point in semantic_map.get("instruction_points") or []:
        if not isinstance(point, dict):
            continue
        node_id = str(point.get("node_id") or "").strip()
        quote = str(point.get("quote") or point.get("content") or "").strip()
        if not node_id or not quote:
            continue
        prefixes = missing_prefixes.get(node_id) or []
        if any(quote.startswith(prefix) or prefix.startswith(quote) for prefix in prefixes):
            source_points.setdefault(node_id, []).append(quote)

    states = {
        str(state.get("state_id") or "").strip(): state
        for state in (sop.get("sop_states") or [])
        if isinstance(state, dict) and str(state.get("state_id") or "").strip()
    }
    changed = 0
    for node_id, quotes in source_points.items():
        state = states.get(node_id)
        if not state:
            continue
        current = state.get("node_key_info")
        parts = (
            [str(item).strip() for item in current if str(item).strip()]
            if isinstance(current, list)
            else [str(current).strip()]
            if str(current or "").strip()
            else []
        )
        before = list(parts)
        compact_existing = "".join(parts).replace(" ", "")
        for quote in quotes:
            compact_quote = "".join(quote.split())
            if compact_quote and compact_quote not in compact_existing:
                parts.append(quote)
                compact_existing += compact_quote
        if parts != before:
            state["node_key_info"] = "；".join(parts)
            changed += 1
    return changed


def _build_point_fill_prompt(
    state: Dict[str, Any], missing_points: List[str], business_desc: str, output_language: str
) -> str:
    points_text = "\n".join(f"- {p}" for p in missing_points)
    return render_mining_prompt(
        "journey/instruction_point_fill_prompt.txt",
        business_desc=str(business_desc or "")[:400],
        state_id=state.get("state_id"),
        state_name=state.get("state_name"),
        instruction=str(state.get("instruction") or "")[:240],
        points_text=points_text,
        output_language=output_language,
    )


async def fill_missing_instruction_points_via_llm(
    *,
    sop: Dict[str, Any],
    semantic_map: Dict[str, Any] | None,
    orchestrator: Any,
    business_desc: str,
    primary_language: str = "zh-CN",
) -> int:
    """§24 G：B3 信息点缺口定向补全。

    重写器反馈环屡修不好的「instruction 漏写 SOP 声明信息点」（如同义换写丢失关键期限、
    固定话术被改写），用一次轻量 LLM 调用按信息点原文定向整合。采纳硬守卫：
    句型/元注释合格 + 缺失点 bigram 触及率达标（≥ step8 B3 阈值），不合格保留原文由 gate 判红。
    """
    if not isinstance(sop, dict) or not isinstance(semantic_map, dict):
        return 0
    try:
        from ..steps.step8_validation import _check_instruction_points_coverage
    except Exception:
        return 0

    issues = _check_instruction_points_coverage(sop, semantic_map)
    if not issues:
        return 0
    by_node: Dict[str, List[str]] = {}
    for i in issues:
        m = _B3_ISSUE_RE.search(i)
        if m:
            by_node.setdefault(m.group(1), []).append(m.group(2))
    states = {str(s.get("state_id") or ""): s for s in (sop.get("sop_states") or []) if isinstance(s, dict)}
    targets = [(nid, states[nid], pts) for nid, pts in by_node.items() if nid in states]
    if not targets:
        return 0

    try:
        await orchestrator.initialize_agent(
            agent_type="CoordinatorAgent", agent_name="MainSOPInstructionCompleter"
        )
        agent = orchestrator.agents.get("MainSOPInstructionCompleter")
    except Exception as exc:
        logger.warning("信息点补全 agent 初始化失败，跳过: {}", exc)
        return 0
    if agent is None:
        return 0

    lang = str(primary_language or "zh-CN").strip()
    output_language = (
        "中文"
        if lang.lower().startswith("zh")
        else "English (en-US)"
        if lang.lower().startswith("en")
        else lang
    )
    fixed = 0
    for sid, state, points in targets:
        try:
            prompt = _build_point_fill_prompt(state, points, business_desc, output_language)
            resp = await agent.call_llm(prompt, context={"task": "fill_instruction_point"})
            cand = str(resp or "").strip().strip("「」\"'“”‘’").strip()
            cand = cand.split("\n")[0].strip() if "\n" in cand else cand
            if not (_MIN_INSTRUCTION_LEN <= len(cand) <= 240):
                logger.info("信息点补全未采纳（长度 {} 越界）: {}", len(cand), sid)
                continue
            if (
                looks_truncated_sentence(cand)
                or _META_ZOMBIE_RE.search(cand)
                or _META_SOURCE_ANNOTATION_RE.search(cand)
                or (
                    is_english_language(primary_language)
                    and not english_instruction_is_actionable(cand)
                )
            ):
                logger.info("信息点补全未采纳（句型/元注释不合格）: {}", sid)
                continue
            # 采纳守卫与 gate 同口径：候选就位后重跑 B3 全量检查，该节点零残留才采纳
            old_instr = state.get("instruction")
            state["instruction"] = cand
            residual = [
                i for i in _check_instruction_points_coverage(sop, semantic_map) if f"node {sid} " in i
            ]
            if residual:
                state["instruction"] = old_instr
                logger.info("信息点补全未采纳（gate 口径仍不达标 {}）: {}", len(residual), sid)
                continue
            fixed += 1
        except Exception as exc:
            logger.warning("信息点补全调用失败: {} ({})", sid, exc)
    if fixed:
        logger.info("instruction 信息点缺口补全: 修复 {}/{} 个节点", fixed, len(targets))
    return fixed
