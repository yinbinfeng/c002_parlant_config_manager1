"""有格式层级 SOP：语义增强-only（禁改拓扑）。

在确定性构图锁定 node_id / target_state_id 后，用轻量 LLM 填写：
- journey_triggers
- instruction（坐席动作）
- speak_scripts / node_key_info（对客话术与要点）
- transitions[].condition（可观测信号，target 必须已存在）
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple

from json_repair import repair_json

from .business_text_utils import is_generic_exit_condition, normalize_planned_transitions
from .context_signal_catalog import render_mining_prompt
from .language_utils import (
    english_condition_is_observable,
    english_instruction_is_actionable,
    is_english_language,
)
from .logger import logger

_INSTRUCTION_MAX = 180
_BLACKBOX_COND_RE = re.compile(
    r"(进入下一阶段|安全收尾|礼貌收尾|已完成处理|本分支处理完成(?!，进入)|进入「[^」]+」环节)"
)


def hierarchy_enrich_enabled() -> bool:
    try:
        from .journey_quality_config import main_journey_hierarchy_graph_settings

        return bool(main_journey_hierarchy_graph_settings().get("enrich_semantics", True))
    except Exception:
        return True


def _nid(n: dict) -> str:
    return str(n.get("node_id") or "").strip()


def _node_targets(node: dict) -> Set[str]:
    return {
        str(t.get("target_state_id") or "").strip()
        for t in normalize_planned_transitions(node.get("transitions"), self_id=_nid(node))
        if str(t.get("target_state_id") or "").strip()
    }


def _topology_snapshot(nodes: List[dict]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for n in nodes:
        if not isinstance(n, dict):
            continue
        sid = _nid(n)
        if not sid:
            continue
        targets = sorted(_node_targets(n))
        required_edges = [
            {
                "target_state_id": str(edge.get("target_state_id") or "").strip(),
                "condition": str(edge.get("condition") or "").strip(),
                "source": str(edge.get("source") or ""),
            }
            for edge in normalize_planned_transitions(
                n.get("transitions"), self_id=sid
            )
        ]
        out.append(
            {
                "node_id": sid,
                "node_name": str(n.get("node_name") or "")[:40],
                "section_path": str(n.get("section_path") or ""),
                "parent_node_id": str(n.get("parent_node_id") or ""),
                "allowed_targets": targets,
                "required_edge_conditions": required_edges,
                "node_key_info": str(n.get("node_key_info") or n.get("instruction") or "")[:500],
            }
        )
    return out


def build_hierarchy_enrich_prompt(
    *,
    topology: List[Dict[str, Any]],
    sop_text: str,
    business_desc: str = "",
    business_scenario: str = "",
    clarification_json: str = "",
    require_full_coverage: bool = False,
    quality_feedback: str = "",
    primary_language: str = "zh-CN",
) -> str:
    topo_json = json.dumps(topology, ensure_ascii=False, indent=2)
    coverage_rule = (
        "1) nodes 必须逐项覆盖拓扑列表中的每个 node_id，且每个恰好一次；禁止新增/删除/遗漏节点；\n"
        "2) 每个节点的 edge_conditions 必须逐条覆盖 required_edge_conditions；"
        "同一 target 的不同 condition 是不同客户反馈，必须全部返回，禁止合并或覆盖；\n"
        if require_full_coverage
        else "1) nodes[].node_id 必须属于拓扑列表；禁止新增/删除节点；可仅返回确需增强的节点；\n"
        "2) edge_conditions[].target_state_id 必须属于该节点 allowed_targets；禁止新 target；\n"
    )
    language_rule = (
        "10) All natural-language values must be in en-US. Each instruction must be a complete, "
        "imperative agent action with an explicit verb. Each condition must be a complete observable "
        "customer or system fact, not a label, keyword list, translation fragment, or Chinese punctuation.\n"
        if is_english_language(primary_language)
        else f"10) 所有自然语言值必须使用目标语言 {primary_language}。\n"
    )
    english = is_english_language(primary_language)
    trigger_example = (
        "Observable trigger for the main workflow" if english else "主流程触发条件"
    )
    evidence_example = (
        "Exact source excerpt from the SOP or use case" if english else "SOP/用例原文子串"
    )
    instruction_example = (
        "Ask the customer to provide the required account details."
        if english
        else "坐席动作一句（询问/告知/引导/结束），不含客户分支叙事"
    )
    script_example = (
        "Customer-facing wording grounded in the source SOP"
        if english
        else "对客户说的原话，须来自SOP参考话术/引号"
    )
    key_info_example = (
        "Source-backed fields, limits, exceptions, and script details"
        if english
        else "保留数字/槽位/红线/话术要点"
    )
    condition_example = (
        "The customer provides all required account details."
        if english
        else "可观测客户/系统信号"
    )
    human_example = "A possible customer statement" if english else "客户可能原话"
    quality_feedback_block = (
        "【图质量缺陷（只把已有边 condition / instruction 写清楚；禁止改 target、禁止发明新边）】\n"
        f"{str(quality_feedback).strip()[:2000]}\n\n"
        if str(quality_feedback or "").strip()
        else ""
    )
    return render_mining_prompt(
        "journey/locked_semantics_enrich_prompt.txt",
        language_rule=language_rule,
        trigger_example=trigger_example,
        human_example=human_example,
        evidence_example=evidence_example,
        instruction_example=instruction_example,
        script_example=script_example,
        key_info_example=key_info_example,
        condition_example=condition_example,
        coverage_rule=coverage_rule,
        quality_feedback_block=quality_feedback_block,
        business_desc=str(business_desc or "")[:600],
        business_scenario=str(business_scenario or "")[:400],
        clarification_json=str(clarification_json or "")[:1200],
        topo_json=topo_json,
        sop_text=str(sop_text or "")[:6000],
    )


def parse_hierarchy_enrich_response(raw: str) -> Optional[Dict[str, Any]]:
    text = str(raw or "").strip()
    if not text:
        return None
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if fence:
        text = fence.group(1).strip()
    try:
        obj = repair_json(text, return_objects=True)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    # ``nodes`` is the historical wire key. Keep both aliases during the
    # delta migration so old callers and new prompts observe the same list.
    if "nodes" not in obj and isinstance(obj.get("node_updates"), list):
        obj["nodes"] = obj["node_updates"]
    elif "node_updates" not in obj and isinstance(obj.get("nodes"), list):
        obj["node_updates"] = obj["nodes"]
    return obj


def _fact_tokens_from_sop(sop_text: str) -> List[str]:
    """从 SOP 抽取应保留的数字/槽位片段（轻量，非业务硬编码表）。"""
    text = str(sop_text or "")
    toks: List[str] = []
    for m in re.finditer(r"#[^#\n]{1,40}#", text):
        toks.append(m.group(0))
    for m in re.finditer(r"\d+(?:\.\d+)?(?:万|元|%|分钟|天|次)?", text):
        s = m.group(0)
        if len(s) >= 2:
            toks.append(s)
    # 去重保序
    seen: Set[str] = set()
    out: List[str] = []
    for t in toks:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:40]


_QUANTIFIED_FACT_RE = re.compile(
    r"\d+(?:\.\d+)?(?:[:：]\d+)?(?:万|元|%|分钟|小时|天|日|次|遍|轮|个月|月|年|岁|条|个|位|份|项|款|折)?"
    r"|[零〇一二两三四五六七八九十百千万]+(?:次|遍|轮|分钟|小时|天|日|个月|月|年|岁)"
)


def _payload_literal_facts(payload: Dict[str, Any]) -> Set[str]:
    """Extract literal facts only from natural-language fields, never IDs."""
    values: List[str] = []
    for trigger in payload.get("journey_triggers") or []:
        if isinstance(trigger, dict):
            values.extend(
                str(trigger.get(key) or "") for key in ("content", "evidence")
            )
            examples = trigger.get("trigger_examples") or []
            values.extend(
                str(item or "")
                for item in (examples if isinstance(examples, list) else [examples])
            )
            description_examples = trigger.get("description_examples") or []
            values.extend(
                str(item or "")
                for item in (
                    description_examples
                    if isinstance(description_examples, list)
                    else [description_examples]
                )
            )
    for node in payload.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        values.extend(
            str(node.get(key) or "")
            for key in ("instruction", "node_key_info")
        )
        scripts = node.get("speak_scripts") or []
        values.extend(str(item or "") for item in (scripts if isinstance(scripts, list) else [scripts]))
        for edge in node.get("edge_conditions") or []:
            if not isinstance(edge, dict):
                continue
            values.append(str(edge.get("condition") or ""))
            examples = edge.get("human_examples") or []
            values.extend(
                str(item or "")
                for item in (examples if isinstance(examples, list) else [examples])
            )
    return {
        match.group(0)
        for value in values
        for match in _QUANTIFIED_FACT_RE.finditer(value)
    }


def validate_enrich_payload(
    payload: Dict[str, Any],
    *,
    nodes: List[dict],
    sop_text: str = "",
    grounding_text: str = "",
    require_full_coverage: bool = False,
    update_conditions: bool = True,
    primary_language: str = "zh-CN",
) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    if not isinstance(payload, dict):
        return False, ["payload_not_object"]
    valid_ids = {_nid(n) for n in nodes if _nid(n)}
    allowed: Dict[str, Set[str]] = {_nid(n): _node_targets(n) for n in nodes if _nid(n)}
    required_target_counts: Dict[str, Counter[str]] = {
        _nid(node): Counter(
            str(edge.get("target_state_id") or "").strip()
            for edge in normalize_planned_transitions(
                node.get("transitions"), self_id=_nid(node)
            )
            if str(edge.get("target_state_id") or "").strip()
        )
        for node in nodes
        if _nid(node)
    }

    triggers = payload.get("journey_triggers")
    if not isinstance(triggers, list) or not triggers:
        issues.append("journey_triggers_empty")

    node_items = payload.get("nodes")
    if not isinstance(node_items, list) or not node_items:
        issues.append("nodes_empty")
        return False, issues

    seen_ids: List[str] = []
    seen_targets: Dict[str, Set[str]] = {}
    seen_target_counts: Dict[str, Counter[str]] = {}
    for item in node_items:
        if not isinstance(item, dict):
            issues.append("node_item_invalid")
            continue
        sid = str(item.get("node_id") or "").strip()
        if sid not in valid_ids:
            issues.append(f"unknown_node:{sid}")
            continue
        seen_ids.append(sid)
        instruction = str(item.get("instruction") or "").strip()
        if not instruction:
            issues.append(f"instruction_empty:{sid}")
        elif is_english_language(primary_language) and not english_instruction_is_actionable(
            instruction
        ):
            issues.append(f"invalid_target_language_instruction:{sid}")
        item_targets: Set[str] = set()
        item_target_counts: Counter[str] = Counter()
        if update_conditions:
            for ec in item.get("edge_conditions") or []:
                if not isinstance(ec, dict):
                    continue
                tgt = str(ec.get("target_state_id") or "").strip()
                if not tgt:
                    continue
                item_targets.add(tgt)
                item_target_counts[tgt] += 1
                if tgt not in allowed.get(sid, set()):
                    issues.append(f"illegal_target:{sid}->{tgt}")
                cond = str(ec.get("condition") or "").strip()
                if cond and _BLACKBOX_COND_RE.search(cond) and len(cond) < 24:
                    issues.append(f"blackbox_condition:{sid}->{tgt}")
                if not cond:
                    issues.append(f"condition_empty:{sid}->{tgt}")
                elif is_english_language(
                    primary_language
                ) and not english_condition_is_observable(cond):
                    issues.append(f"invalid_target_language_condition:{sid}->{tgt}")
        seen_targets[sid] = item_targets
        seen_target_counts[sid] = item_target_counts

    duplicate_ids = sorted({sid for sid in seen_ids if seen_ids.count(sid) > 1})
    missing_ids = sorted(valid_ids - set(seen_ids))
    if duplicate_ids:
        issues.append(f"duplicate_nodes:{','.join(duplicate_ids)}")
    if require_full_coverage and missing_ids:
        issues.append(f"missing_nodes:{','.join(missing_ids)}")
    if update_conditions and require_full_coverage:
        for sid in sorted(valid_ids if require_full_coverage else set(seen_ids)):
            if sid in seen_targets and seen_targets[sid] != allowed.get(sid, set()):
                missing = sorted(allowed.get(sid, set()) - seen_targets[sid])
                extra = sorted(seen_targets[sid] - allowed.get(sid, set()))
                issues.append(
                    f"edge_target_coverage:{sid}:missing={','.join(missing)}:extra={','.join(extra)}"
                )
            if (
                sid in seen_target_counts
                and seen_target_counts[sid]
                != required_target_counts.get(sid, Counter())
            ):
                issues.append(
                    f"edge_contract_count:{sid}:expected="
                    f"{dict(required_target_counts.get(sid, Counter()))}:"
                    f"actual={dict(seen_target_counts[sid])}"
                )

    # 事实保真：高频数字/槽位至少有一部分落在增强结果中
    blob = json.dumps(payload, ensure_ascii=False)
    facts = _fact_tokens_from_sop(sop_text)
    if facts:
        hit = sum(1 for f in facts if f in blob)
        if hit < max(1, min(3, len(facts) // 4)):
            issues.append(f"fact_coverage_low:{hit}/{len(facts)}")

    # Inline flow is a full-batch rewrite of semantic fields.  Reject the batch
    # when it introduces a concrete literal fact absent from all approved input.
    if require_full_coverage:
        grounded = str(grounding_text or sop_text or "")
        for fact in sorted(_payload_literal_facts(payload)):
            if fact and fact not in grounded:
                issues.append(f"unsupported_literal_fact:{fact}")

    # 非法 target 为硬失败；其余为软警告（仍可写回时由调用方决定）
    hard = [
        x
        for x in issues
        if x.startswith(
            (
                "unknown_node",
                "illegal_target",
                "nodes_empty",
                "payload",
                "duplicate_nodes",
                "missing_nodes",
                "edge_target_coverage",
                "edge_contract_count",
                "instruction_empty",
                "condition_empty",
                "invalid_target_language_instruction",
                "invalid_target_language_condition",
                "unsupported_literal_fact",
            )
        )
    ]
    return (len(hard) == 0), issues


def apply_hierarchy_enrichment(
    refined_sop: Dict[str, Any],
    payload: Dict[str, Any],
    *,
    update_conditions: bool = True,
    primary_language: str = "zh-CN",
) -> Dict[str, Any]:
    """将校验通过的增强结果写回；不改变任何 target_state_id。"""
    if not isinstance(refined_sop, dict) or not isinstance(payload, dict):
        return refined_sop
    out = dict(refined_sop)
    nodes = [dict(n) for n in (out.get("main_sop_nodes") or []) if isinstance(n, dict)]
    by_id = {_nid(n): n for n in nodes if _nid(n)}

    # journey_triggers
    triggers = payload.get("journey_triggers")
    if isinstance(triggers, list) and triggers:
        routing = out.get("semantic_routing_map")
        if not isinstance(routing, dict):
            routing = {}
        cleaned = []
        for t in triggers:
            if not isinstance(t, dict):
                continue
            content = str(t.get("content") or t.get("trigger") or "").strip()
            if not content:
                continue
            raw_trigger_examples = t.get("trigger_examples") or []
            if not isinstance(raw_trigger_examples, list):
                raw_trigger_examples = [raw_trigger_examples]
            raw_description_examples = t.get("description_examples") or []
            if not isinstance(raw_description_examples, list):
                raw_description_examples = [raw_description_examples]
            cleaned.append(
                {
                    "content": content[:200],
                    "source": str(t.get("source") or "hierarchy_enrich").strip(),
                    "evidence": str(t.get("evidence") or "")[:80],
                    "trigger_examples": [
                        str(item).strip()
                        for item in raw_trigger_examples
                        if str(item).strip()
                    ][:4],
                    "description_examples": [
                        str(item).strip()
                        for item in raw_description_examples
                        if str(item).strip()
                    ][:8],
                }
            )
        if cleaned:
            routing = dict(routing)
            routing["journey_triggers"] = cleaned
            out["semantic_routing_map"] = routing

    for item in payload.get("nodes") or []:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("node_id") or "").strip()
        node = by_id.get(sid)
        if not node:
            continue
        instr = str(item.get("instruction") or "").strip()
        if instr and (
            not is_english_language(primary_language)
            or english_instruction_is_actionable(instr)
        ):
            # 截断到完整句优先
            from .sop_hierarchy_semantics import extract_fixed_scripts

            if len(instr) > _INSTRUCTION_MAX and not extract_fixed_scripts(instr):
                cut = max(
                    instr.rfind("。", 0, _INSTRUCTION_MAX),
                    instr.rfind("；", 0, _INSTRUCTION_MAX),
                    instr.rfind("!", 0, _INSTRUCTION_MAX),
                    instr.rfind("？", 0, _INSTRUCTION_MAX),
                )
                instr = instr[: cut + 1] if cut >= 20 else instr[:_INSTRUCTION_MAX]
            node["instruction"] = instr

        scripts = item.get("speak_scripts") or []
        script_parts = [
            str(x).strip()
            for x in (scripts if isinstance(scripts, list) else [scripts])
            if str(x or "").strip()
        ]
        key_info = str(item.get("node_key_info") or "").strip()
        base_key = str(node.get("node_key_info") or "").strip()
        # 以原文要点为底，LLM 文案/话术追加合并，避免覆盖掉金额/槽位/产品名
        merged_key = base_key
        if key_info and key_info not in merged_key:
            merged_key = (merged_key + "；" + key_info).strip("；") if merged_key else key_info
        if script_parts:
            script_block = "参考话术：" + " / ".join(script_parts[:3])
            if script_block not in merged_key:
                merged_key = (merged_key + "；" + script_block).strip("；") if merged_key else script_block
        # 保底：base 中的数字/槽位若被截断丢失则补回
        for tok in re.findall(r"#[^#\n]{1,40}#|\d+(?:\.\d+)?(?:万|元)?", base_key):
            if tok and tok not in merged_key:
                merged_key = (merged_key + "；" + tok).strip("；")
        if merged_key:
            node["node_key_info"] = merged_key[:1200]

        # edge conditions: only update matching targets
        if not update_conditions:
            continue
        allowed = _node_targets(node)
        transitions = normalize_planned_transitions(
            node.get("transitions"), valid_ids=None, self_id=sid
        )
        cond_by_tgt: Dict[str, List[Dict[str, Any]]] = {}
        for ec in item.get("edge_conditions") or []:
            if not isinstance(ec, dict):
                continue
            tgt = str(ec.get("target_state_id") or "").strip()
            cond = str(ec.get("condition") or "").strip()
            if not tgt or not cond or tgt not in allowed:
                continue
            if is_english_language(
                primary_language
            ) and not english_condition_is_observable(cond):
                continue
            if _BLACKBOX_COND_RE.fullmatch(cond.strip()) or (
                _BLACKBOX_COND_RE.search(cond) and len(cond) < 20
            ):
                continue
            entry: Dict[str, Any] = {"condition": cond[:120]}
            ex = ec.get("human_examples")
            if isinstance(ex, list) and ex:
                entry["human_examples"] = [str(x)[:80] for x in ex[:2] if str(x).strip()]
            cond_by_tgt.setdefault(tgt, []).append(entry)
        target_offsets: Dict[str, int] = {}
        new_tr: List[Dict[str, Any]] = []
        for t in transitions:
            tgt = str(t.get("target_state_id") or "").strip()
            e = dict(t)
            offset = target_offsets.get(tgt, 0)
            candidates = cond_by_tgt.get(tgt) or []
            if offset < len(candidates):
                selected = candidates[offset]
                target_offsets[tgt] = offset + 1
                e["condition"] = selected["condition"]
                e["source"] = "hierarchy_enrich"
                if selected.get("human_examples"):
                    e["human_examples"] = selected["human_examples"]
            new_tr.append(e)
        node["transitions"] = new_tr

    out["main_sop_nodes"] = nodes
    notes = list(out.get("assembly_notes") or []) if isinstance(out.get("assembly_notes"), list) else []
    notes.append("hierarchy_semantics_enrich:applied")
    out["assembly_notes"] = notes
    return out


def apply_hierarchy_observable_exit_conditions(
    refined_sop: Dict[str, Any],
    *,
    primary_language: str = "zh-CN",
) -> Dict[str, Any]:
    """Derive observable exit conditions from the already locked topology."""
    out = dict(refined_sop or {})
    nodes = [dict(node) for node in (out.get("main_sop_nodes") or []) if isinstance(node, dict)]
    english = str(primary_language or "").lower().startswith("en")
    for node in nodes:
        current_exit = str(node.get("exit_condition") or "").strip()
        if current_exit and not is_generic_exit_condition(current_exit):
            continue
        conditions = list(
            dict.fromkeys(
                str(transition.get("condition") or "").strip()
                for transition in (node.get("transitions") or [])
                if isinstance(transition, dict)
                and str(transition.get("condition") or "").strip()
            )
        )
        if conditions:
            joined = "; ".join(conditions[:6])
            node["exit_condition"] = (
                f"One of these observable routing results is present: {joined}."
                if english
                else f"已出现以下任一可观测路由结果：{joined}。"
            )
            continue
        name = str(node.get("node_name") or node.get("node_id") or "").strip()
        node["exit_condition"] = (
            f'The final action or script defined by "{name}" has been executed.'
            if english
            else f"已执行「{name}」规定的最终话术或处理动作。"
        )
    out["main_sop_nodes"] = nodes
    return out


async def enrich_hierarchy_semantics_via_llm(
    refined_sop: Dict[str, Any],
    *,
    agent: Any,
    sop_text: str,
    business_desc: str = "",
    business_scenario: str = "",
    clarification_answers: Any = None,
    context: Optional[Dict[str, Any]] = None,
    quality_feedback: str = "",
    update_conditions: bool = True,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """调用 LLM 增强语义；失败则原样返回。

    Returns:
        (refined_sop, meta)
    """
    meta: Dict[str, Any] = {"applied": False, "skipped": False}
    if not hierarchy_enrich_enabled():
        meta["skipped"] = True
        meta["reason"] = "enrich_semantics_disabled"
        return refined_sop, meta
    if agent is None or not isinstance(refined_sop, dict):
        meta["skipped"] = True
        meta["reason"] = "no_agent_or_sop"
        return refined_sop, meta

    nodes = [n for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)]
    if len(nodes) < 2:
        meta["skipped"] = True
        meta["reason"] = "too_few_nodes"
        return refined_sop, meta

    topology = _topology_snapshot(nodes)
    require_full_coverage = any(
        str(node.get("hierarchy_kind") or "").strip().lower().startswith("inline_flow")
        or bool(node.get("source_unit_ids"))
        for node in nodes
    )
    clar = clarification_answers
    if not isinstance(clar, str):
        try:
            clar = json.dumps(clar or {}, ensure_ascii=False)
        except Exception:
            clar = ""
    prompt = build_hierarchy_enrich_prompt(
        topology=topology,
        sop_text=sop_text,
        business_desc=business_desc,
        business_scenario=business_scenario,
        clarification_json=str(clar)[:1200],
        require_full_coverage=require_full_coverage,
        quality_feedback=quality_feedback,
        primary_language=primary_language,
    )
    try:
        raw = await agent.call_llm(prompt, context=context or {})
    except Exception as e:
        logger.warning(f"hierarchy_enrich: LLM 调用失败，保留构图结果: {e}")
        meta["reason"] = f"llm_error:{e}"
        return refined_sop, meta

    payload = parse_hierarchy_enrich_response(str(raw or ""))
    if not payload:
        meta["reason"] = "parse_failed"
        return refined_sop, meta

    ok, issues = validate_enrich_payload(
        payload,
        nodes=nodes,
        sop_text=sop_text,
        grounding_text="\n".join(
            part
            for part in (
                sop_text,
                business_desc,
                business_scenario,
                str(clar or ""),
            )
            if str(part or "").strip()
        ),
        require_full_coverage=require_full_coverage,
        update_conditions=update_conditions,
        primary_language=primary_language,
    )
    meta["issues"] = issues
    selective_language_issues = {
        issue
        for issue in issues
        if issue.startswith(
            (
                "invalid_target_language_instruction",
                "invalid_target_language_condition",
            )
        )
    }
    if not ok and len(selective_language_issues) != len(issues):
        logger.warning(f"hierarchy_enrich: 校验失败，丢弃增强: {issues[:8]}")
        meta["reason"] = "validation_failed"
        return refined_sop, meta

    enriched = apply_hierarchy_enrichment(
        refined_sop,
        payload,
        update_conditions=update_conditions,
        primary_language=primary_language,
    )
    source_completion_by_id = {
        str(node.get("node_id") or ""): node
        for node in nodes
        if str(node.get("hierarchy_kind") or "").strip().lower()
        == "source_completion"
    }
    for node in enriched.get("main_sop_nodes") or []:
        if not isinstance(node, dict):
            continue
        source_node = source_completion_by_id.get(str(node.get("node_id") or ""))
        if not source_node:
            continue
        full_instruction = str(
            source_node.get("node_key_info") or source_node.get("instruction") or ""
        ).strip()
        if full_instruction:
            node["node_key_info"] = full_instruction
            node["instruction"] = full_instruction
    meta["applied"] = True
    meta["reason"] = "partial_language_fields_skipped" if selective_language_issues else "ok"
    if selective_language_issues:
        meta["skipped_language_fields"] = sorted(selective_language_issues)
    meta["nodes_enriched"] = len(payload.get("nodes") or [])
    meta["triggers"] = len((enriched.get("semantic_routing_map") or {}).get("journey_triggers") or [])
    logger.info(
        "hierarchy_enrich: applied nodes={} triggers={} soft_issues={}",
        meta["nodes_enriched"],
        meta["triggers"],
        [x for x in issues if not x.startswith(("unknown", "illegal", "nodes_empty"))][:6],
    )
    return enriched, meta
