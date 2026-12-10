#!/usr/bin/env python3
"""
step3_global_guidelines.py
文件格式: Python 源码

Step 3（v2）: 全局 guideline 生成（Agent 全局规则）
- 基于 Step2 的宏观目标（global_objective / core_goal）与业务描述
- 强制使用 Deep Research（由 GlobalRulesAgent 提示词约束）
- 输出 Parlant 工程化格式：agent_guidelines.json（仅全局 guideline，不生成 SOP/分支）
"""

from __future__ import annotations

from datetime import datetime
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import os
import re
import asyncio
import json

from json_repair import repair_json

from ..utils.logger import logger
from ..utils.business_context import scenario_block_markdown
from ..utils.guideline_quality import (
    filter_vague_guidelines,
    is_vague_condition,
    normalize_composition_mode,
    normalize_guideline_priority,
    normalize_guidelines_composition_modes,
    normalize_guidelines_priorities,
    repair_vague_guideline_conditions,
)
from ..utils.clarification_answers_parser import clarification_payload_to_flat_map
from ..utils.main_sop_transition_coherence import validate_adjacent_backbone_semantics
from ..utils.canned_guideline_binding import (
    align_canned_with_fixed_scripts,
    apply_selective_canned_bindings,
    ensure_fixed_script_canned_pairs,
    generate_bound_canned_contents_via_llm,
    sanitize_bound_canned_alignment,
)
from ..utils.step3_sop_debate import (
    build_consumed_debate_block,
    build_flat_debate_single_pass_prompt,
    empty_debate_payload,
    extract_rework_graph_issues,
    normalize_flat_debate_payload,
    resolve_step3_debate_run_mode,
)
from .step_extract_canned_obs import (
    _normalize_canned_content,
    build_canned_candidate_pool,
    prune_unbound_canned_responses,
    refresh_canned_contents_from_guidelines,
)
from ..utils.domain_lexicon import (
    contamination_terms as lexicon_contamination_terms,
    industry_allow_rules as lexicon_industry_allow_rules,
)
from ..utils.glossary_domain_guard import (
    coerce_glossary_for_business,
    deep_research_matches_business,
    glossary_terms_match_business,
)
from ..utils.glossary_policy import resolve_glossary_policy_cfg
from ..utils.soft_quota import apply_soft_cap_with_backstop, get_quota_config
from ..utils.guideline_semantic_dedupe import dedupe_guidelines_intra, guideline_similarity
from ..utils.runtime_payload_shape import (
    ensure_guideline_description,
    ensure_guidelines_descriptions,
    normalize_agent_guidelines_payload,
)
from ..utils.text_ngram import text_ngrams, containment
from ..utils.api3_journey_delta import (
    JourneyDeltaError,
    apply_journey_delta,
    journey_graph_hash,
    journey_state_hashes,
)
from ..utils.sentence_shape import (
    looks_truncated_sentence,
    META_ZOMBIE_INSTRUCTION_RE,
    META_SOURCE_ANNOTATION_RE,
)


def _main_sop_procedure_text(md: str) -> str:
    """取 main_sop_markdown 的 Procedure 正文（剥掉 # Referance file 段与 # Procedure 标题）。"""
    if not md:
        return ""
    m = re.search(r"^\s*#\s*refer[ea]nce\s*file\b", md, re.IGNORECASE | re.MULTILINE)
    proc = md[: m.start()] if m else md
    proc = re.sub(r"^\s*#\s*procedure\b[^\n]*", "", proc, flags=re.IGNORECASE | re.MULTILINE)
    return proc.strip()


_SOURCE_EVIDENCE_MIN_VALID_RATIO = 0.6


def _audit_refined_sop_source_evidence(refined_sop: Dict[str, Any], sop_md: str) -> Dict[str, Any]:
    """审计 LLM 规划输出的 source_evidence 是否真为 SOP 原文（bigram 包含度≥0.8）。"""
    proc = _main_sop_procedure_text(sop_md)
    sop_ngrams = text_ngrams(proc)
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    total = 0
    valid = 0
    invalid_nodes: List[str] = []
    for n in nodes:
        if not isinstance(n, dict):
            continue
        ev = str(n.get("source_evidence") or "").strip()
        if not ev:
            continue
        total += 1
        if containment(text_ngrams(ev), sop_ngrams) >= 0.8:
            valid += 1
        else:
            invalid_nodes.append(str(n.get("node_id") or "?"))
    return {"total": total, "valid": valid, "invalid_nodes": invalid_nodes}


def _sem_fixed_scripts_by_node(sem: Any) -> Dict[str, List[str]]:
    """从 sop_semantic_map 提取 fixed_scripts（宽容字段名：quote/content/script/text/value × node_id/target_node_id/node/target）。"""
    scripts_by_node: Dict[str, List[str]] = {}
    if not isinstance(sem, dict):
        return scripts_by_node
    for item in sem.get("fixed_scripts") or []:
        if not isinstance(item, dict):
            continue
        nid = str(
            item.get("node_id") or item.get("target_node_id") or item.get("node") or item.get("target") or ""
        ).strip()
        quote = str(
            item.get("quote") or item.get("content") or item.get("script") or item.get("text") or item.get("value") or ""
        ).strip()
        if nid and quote:
            scripts_by_node.setdefault(nid, []).append(quote)
    return scripts_by_node


def _backfill_node_fields_from_semantic_map(refined_sop: Dict[str, Any]) -> int:
    """按 sop_semantic_map.fixed_scripts 回填空 node_key_info（生成侧语义分层的代码兜底）。

    返回回填节点数。仅回填空值，不覆盖 LLM 已写内容。
    """
    if not isinstance(refined_sop, dict):
        return 0
    scripts_by_node = _sem_fixed_scripts_by_node(refined_sop.get("sop_semantic_map"))
    filled = 0
    for node in refined_sop.get("main_sop_nodes") or []:
        if not isinstance(node, dict):
            continue
        nid = str(node.get("node_id") or "").strip()
        if str(node.get("node_key_info") or "").strip():
            continue
        quotes = scripts_by_node.get(nid) or []
        if quotes:
            node["node_key_info"] = "；".join(quotes[:3])
            filled += 1
    return filled


_ROUTING_BUCKETS = ("journey_triggers", "global_rule_seeds", "journey_rule_seeds", "canned_response_seeds")


def _merge_manifest_guideline_seeds(
    refined_sop: Dict[str, Any],
    manifest: Dict[str, Any],
) -> int:
    """Route excluded source rules into semantic buckets without LLM variance."""
    if not isinstance(refined_sop, dict) or not isinstance(manifest, dict):
        return 0
    routing = refined_sop.setdefault("semantic_routing_map", {})
    if not isinstance(routing, dict):
        routing = {}
        refined_sop["semantic_routing_map"] = routing
    nodes = [
        node
        for node in (refined_sop.get("main_sop_nodes") or [])
        if isinstance(node, dict)
    ]
    default_target = str((nodes[0] if nodes else {}).get("node_id") or "")
    added = 0
    for requirement in manifest.get("requirements") or []:
        if not isinstance(requirement, dict) or requirement.get("type") != "guideline":
            continue
        content = str(requirement.get("text") or "").strip()
        if not content:
            continue
        scope = str(requirement.get("guideline_scope") or "global").strip()
        bucket = "journey_rule_seeds" if scope == "journey" else "global_rule_seeds"
        items = routing.setdefault(bucket, [])
        if not isinstance(items, list):
            items = []
            routing[bucket] = items
        compact = re.sub(r"\s+", "", content)
        if any(
            compact
            and compact
            in re.sub(
                r"\s+",
                "",
                str(item.get("content") if isinstance(item, dict) else item or ""),
            )
            for item in items
        ):
            continue
        seed = {
            "content": content[:300],
            "source": "sop_clause_role_ir",
            "evidence": str((requirement.get("source_ref") or {}).get("quote") or content)[:120],
        }
        if bucket == "journey_rule_seeds":
            target = default_target
            if re.search(r"(转人工|人工服务|工单|转接)", content):
                target = next(
                    (
                        str(node.get("node_id") or "")
                        for node in nodes
                        if re.search(
                            r"(转人工|人工服务|工单|转接)",
                            str(node.get("node_name") or ""),
                        )
                    ),
                    default_target,
                )
            seed["target_node_id"] = target
        items.append(seed)
        added += 1
    return added


def _filter_rule_only_refined_nodes(
    refined_sop: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Remove rule-only states reintroduced by an LLM rewrite."""
    if not isinstance(refined_sop, dict):
        return refined_sop, []
    from ..utils.sop_clause_roles import filter_constraint_nodes

    nodes = [
        node
        for node in (refined_sop.get("main_sop_nodes") or [])
        if isinstance(node, dict)
    ]
    kept, excluded = filter_constraint_nodes(nodes)
    if not excluded:
        return refined_sop, []
    valid_ids = {str(node.get("node_id") or "").strip() for node in kept}
    for node in kept:
        node["transitions"] = [
            transition
            for transition in (node.get("transitions") or [])
            if isinstance(transition, dict)
            and str(
                transition.get("target_node_id")
                or transition.get("target_state_id")
                or ""
            ).strip()
            in valid_ids
        ]
    out = dict(refined_sop)
    out["main_sop_nodes"] = kept
    return out, excluded


def _merge_manifest_global_guidelines(
    guidelines_payload: Dict[str, Any],
    manifest: Dict[str, Any],
) -> int:
    """Keep source global constraints in the final global guideline package."""
    if not isinstance(guidelines_payload, dict) or not isinstance(manifest, dict):
        return 0
    guidelines = guidelines_payload.setdefault("agent_guidelines", [])
    if not isinstance(guidelines, list):
        guidelines = []
        guidelines_payload["agent_guidelines"] = guidelines
    used_ids = {
        str(item.get("guideline_id") or "").strip()
        for item in guidelines
        if isinstance(item, dict)
    }
    existing_blob = re.sub(
        r"\s+",
        "",
        " ".join(
            " ".join(
                str(item.get(key) or "")
                for key in ("condition", "action", "description")
            )
            for item in guidelines
            if isinstance(item, dict)
        ),
    )
    added = 0
    for requirement in manifest.get("requirements") or []:
        if (
            not isinstance(requirement, dict)
            or requirement.get("type") != "guideline"
            or requirement.get("guideline_scope") != "global"
        ):
            continue
        content = str(requirement.get("text") or "").strip()
        compact = re.sub(r"\s+", "", content)
        if not content or (compact and compact in existing_blob):
            continue
        added += 1
        guideline_id = f"source_global_constraint_{added:03d}"
        while guideline_id in used_ids:
            added += 1
            guideline_id = f"source_global_constraint_{added:03d}"
        used_ids.add(guideline_id)
        guidelines.append(
            {
                "guideline_id": guideline_id,
                "condition": "当执行当前业务流程的任一客户服务环节时",
                "action": content,
                "description": "该规则来自输入 SOP 的明确全局约束。",
                "scope": "Global",
                "priority": 1,
                "composition_mode": "FLUID",
                "bind_canned_response_ids": [],
                "source": "sop_clause_role_ir",
            }
        )
        existing_blob += compact
    return added


def _routing_map_of(refined_sop: Any) -> Dict[str, List[Dict[str, str]]]:
    """从 refined_sop 提取 semantic_routing_map 四桶（宽容：list of dict/str；dict 宽容字段名）。"""
    out: Dict[str, List[Dict[str, str]]] = {k: [] for k in _ROUTING_BUCKETS}
    if not isinstance(refined_sop, dict):
        return out
    sem = refined_sop.get("semantic_routing_map")
    if not isinstance(sem, dict):
        return out
    for bucket in _ROUTING_BUCKETS:
        raw = sem.get(bucket)
        if not isinstance(raw, list):
            continue
        for it in raw:
            if isinstance(it, dict):
                content = str(
                    it.get("content") or it.get("text") or it.get("rule") or it.get("script") or it.get("trigger") or ""
                ).strip()
                if not content:
                    continue
                raw_trigger_examples = it.get("trigger_examples") or []
                if not isinstance(raw_trigger_examples, list):
                    raw_trigger_examples = [raw_trigger_examples]
                raw_description_examples = it.get("description_examples") or []
                if not isinstance(raw_description_examples, list):
                    raw_description_examples = [raw_description_examples]
                out[bucket].append(
                    {
                        "content": content[:300],
                        "source": str(it.get("source") or "")[:60],
                        "evidence": str(it.get("evidence") or it.get("quote") or "")[:120],
                        "trigger_examples": [
                            str(example).strip()
                            for example in raw_trigger_examples
                            if str(example).strip()
                        ][:4]
                        if bucket == "journey_triggers"
                        else [],
                        "description_examples": [
                            str(example).strip()
                            for example in raw_description_examples
                            if str(example).strip()
                        ][:8]
                        if bucket == "journey_triggers"
                        else [],
                        "target_node_id": str(
                            it.get("target_node_id") or it.get("node_id") or it.get("target") or ""
                        ).strip(),
                    }
                )
            elif isinstance(it, str) and it.strip():
                out[bucket].append({"content": it.strip()[:300], "source": "", "evidence": "", "target_node_id": ""})
    return out


def _quota_with_confirmed_seed_floor(
    quota_config: Dict[str, Any], refined_sop: Any
) -> Dict[str, Any]:
    """Confirmed API3 rule seeds must survive value-based soft pruning."""
    protected_count = len(_routing_map_of(refined_sop)["global_rule_seeds"])
    if protected_count <= 0:
        return dict(quota_config or {})
    result = dict(quota_config or {})
    soft_cap = int(result.get("soft_cap", 0) or 0)
    floor = protected_count if soft_cap <= 0 else min(protected_count, soft_cap)
    result["minimum_keep"] = max(int(result.get("minimum_keep", 0) or 0), floor)
    result["confirmed_seed_floor"] = floor
    return result


def _preserve_confirmed_seed_guidelines(
    selected: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    refined_sop: Any,
    *,
    soft_cap: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Keep the concrete candidate that best covers each confirmed rule seed."""
    seeds = _routing_map_of(refined_sop)["global_rule_seeds"]

    def item_key(item: Dict[str, Any]) -> str:
        guideline_id = str(item.get("guideline_id") or item.get("id") or "").strip()
        if guideline_id:
            return f"id:{guideline_id}"
        return "text:" + "|".join(
            str(item.get(key) or "").strip()
            for key in ("condition", "action", "description")
        )

    protected: List[Dict[str, Any]] = []
    protected_keys: set[str] = set()
    covered_seed_count = 0
    for seed in seeds:
        seed_ngrams = text_ngrams(str(seed.get("content") or ""))
        if not seed_ngrams:
            continue
        best_item: Optional[Dict[str, Any]] = None
        best_score = 0.0
        for item in candidates:
            if not isinstance(item, dict):
                continue
            blob = " ".join(
                str(item.get(key) or "")
                for key in ("condition", "action", "description")
            )
            score = containment(seed_ngrams, text_ngrams(blob))
            if score > best_score:
                best_item = item
                best_score = score
        if best_item is None or best_score < 0.35:
            continue
        covered_seed_count += 1
        key = item_key(best_item)
        if key not in protected_keys:
            protected.append(dict(best_item))
            protected_keys.add(key)

    merged = list(protected)
    seen = set(protected_keys)
    for item in selected:
        if not isinstance(item, dict):
            continue
        key = item_key(item)
        if key in seen:
            continue
        seen.add(key)
        merged.append(item)
    cap = int(soft_cap or 0)
    if cap > 0:
        merged = merged[:cap]
    return merged, {
        "confirmed_seed_count": len(seeds),
        "covered_seed_count": covered_seed_count,
        "protected_guideline_count": len(protected),
    }


async def _run_legacy_four_sop_debate(
    *,
    global_agent: Any,
    coordinator_agent: Any,
    agent_ctx: Dict[str, Any],
    business_desc: str,
    scenario_block: str,
    main_sop_markdown: str,
    clarification_json: str,
    deep_research_text: str,
    locked_topology: bool,
) -> Dict[str, Any]:
    """兼容旧四次辩论；默认不再使用。"""
    scope_block = (
        "【评审边界】当前 SOP 拓扑已冻结。只能建议完善 instruction、固定话术、"
        "可观测 transition.condition、exit_condition 或全局规则；禁止建议新增、删除、"
        "合并、重排节点或改变任何边目标。发现业务元数据与 SOP 原文冲突时写入 input_conflicts，"
        "不得据此改造 SOP。\n"
        if locked_topology
        else ""
    )
    expert_prompt = (
        "你是资深流程专家。请基于业务描述、主SOP与澄清问答，提出主SOP优化建议。\n"
        + scope_block
        + "仅输出JSON对象：{\"focus\":[],\"risks\":[],\"input_conflicts\":[],\"proposed_node_changes\":[],\"notes\":\"\"}\n\n"
        f"业务描述: {business_desc}\n"
        f"{scenario_block}\n"
        f"主SOP:\n{main_sop_markdown}\n"
        f"澄清问答:\n{clarification_json}\n"
        f"DeepResearch:\n{str(deep_research_text or '')[:3000]}"
    )
    user_prompt = (
        "你是客户体验倡导者。请从用户理解成本、接受度、对话顺滑度出发，给出主SOP优化建议。\n"
        + scope_block
        + "仅输出JSON对象：{\"focus\":[],\"pain_points\":[],\"input_conflicts\":[],\"proposed_node_changes\":[],\"notes\":\"\"}\n\n"
        f"业务描述: {business_desc}\n"
        f"{scenario_block}\n"
        f"主SOP:\n{main_sop_markdown}\n"
        f"澄清问答:\n{clarification_json}\n"
        f"DeepResearch:\n{str(deep_research_text or '')[:3000]}"
    )
    compliance_prompt = (
        "你是合规与风险控制专家。请从监管、误导风险、可执行性出发，给出主SOP优化建议。\n"
        + scope_block
        + "仅输出JSON对象：{\"focus\":[],\"risk_controls\":[],\"input_conflicts\":[],\"proposed_node_changes\":[],\"notes\":\"\"}\n\n"
        f"业务描述: {business_desc}\n"
        f"{scenario_block}\n"
        f"主SOP:\n{main_sop_markdown}\n"
        f"澄清问答:\n{clarification_json}\n"
        f"DeepResearch:\n{str(deep_research_text or '')[:3000]}"
    )
    expert_text, user_text = await asyncio.gather(
        global_agent.call_llm(expert_prompt, agent_ctx),
        coordinator_agent.call_llm(user_prompt, agent_ctx),
    )
    compliance_text = await global_agent.call_llm(compliance_prompt, agent_ctx)
    payload = empty_debate_payload(mode="legacy_four", reason="legacy_four")
    payload["expert_view"] = _extract_json_obj_from_text(str(expert_text or ""))
    payload["user_advocate_view"] = _extract_json_obj_from_text(str(user_text or ""))
    payload["compliance_view"] = _extract_json_obj_from_text(str(compliance_text or ""))
    consensus_prompt = (
        "请作为辩论主持人，综合三方意见形成可执行共识。\n"
        + scope_block
        + (
            "共识仅用于冻结拓扑后的非结构语义补全，不得用于重生成或改造执行图。\n"
            if locked_topology
            else "共识用于完善主SOP规划。优先输出可执行 patches。\n"
        )
        + "仅输出JSON对象：{\"must_keep\":[],\"must_change\":[],\"input_conflicts\":[],"
        "\"node_level_requirements\":[],\"global_constraints\":[],\"patches\":[],\"forbidden\":[]}\n\n"
        f"专家观点: {json.dumps(payload['expert_view'], ensure_ascii=False)}\n"
        f"用户视角: {json.dumps(payload['user_advocate_view'], ensure_ascii=False)}\n"
        f"合规视角: {json.dumps(payload['compliance_view'], ensure_ascii=False)}\n"
    )
    consensus_text = await coordinator_agent.call_llm(consensus_prompt, agent_ctx)
    consensus = _extract_json_obj_from_text(str(consensus_text or ""))
    normalized = normalize_flat_debate_payload(consensus, mode="legacy_four")
    normalized["expert_view"] = payload["expert_view"]
    normalized["user_advocate_view"] = payload["user_advocate_view"]
    normalized["compliance_view"] = payload["compliance_view"]
    normalized["llm_calls"] = 4
    return normalized


def _routing_seeds_block(seeds: List[Dict[str, str]], *, max_items: int = 30, with_target: bool = False) -> str:
    """把种子列表渲染为 prompt 文本块（无种子时返回空串）。"""
    if not seeds:
        return ""
    lines: List[str] = []
    for s in seeds[:max_items]:
        tgt = f" → {s['target_node_id']}" if with_target and s.get("target_node_id") else ""
        src = s.get("source") or "input"
        ev = s.get("evidence") or "—"
        lines.append(f"- [{src}]{tgt} {s['content']}（依据：{ev}）")
    return "\n".join(lines)


async def _ensure_semantic_routing_map(
    refined_sop: Dict[str, Any],
    *,
    orchestrator: Any,
    context: Dict[str, Any],
    main_sop_markdown: str,
    clarification_answers_flat: Dict[str, str],
    agent_ctx: Dict[str, Any],
) -> Dict[str, List[Dict[str, str]]]:
    """骨架采用后兜底：路由种子关键桶缺失时，用一次轻量 LLM 调用专项抽取 semantic_routing_map。

    单独抽取比在主规划 prompt 中附带输出更可靠：JSON 小、焦点单一、node_id 已定稿。
    仅在规则种子双空或 journey_triggers 缺失时触发；抽取结果整体写回 refined_sop。
    """
    existing = _routing_map_of(refined_sop)
    if (existing["global_rule_seeds"] or existing["journey_rule_seeds"]) and existing["journey_triggers"]:
        logger.info(
            "Step3 语义路由 map 齐备(规划直出): triggers={} global_seeds={} journey_seeds={} canned_seeds={}",
            len(existing["journey_triggers"]),
            len(existing["global_rule_seeds"]),
            len(existing["journey_rule_seeds"]),
            len(existing["canned_response_seeds"]),
        )
        return existing
    agent = None
    agents = getattr(orchestrator, "agents", None)
    if isinstance(agents, dict):
        agent = agents.get("GlobalRulesAgent") or agents.get("CoordinatorAgent")
    if agent is None or not hasattr(agent, "call_llm"):
        return existing
    nodes = [n for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)]
    node_lines = "\n".join(f"- {n.get('node_id')}: {n.get('node_name')}" for n in nodes[:20]) or "（无节点）"
    logger.info(
        "Step3 语义路由 map 关键桶缺失(triggers={} global={} journey={})，启动专项抽取",
        len(existing["journey_triggers"]),
        len(existing["global_rule_seeds"]),
        len(existing["journey_rule_seeds"]),
    )
    prompt = render_mining_prompt(
        "journey/semantic_routing_prompt.txt",
        node_lines=node_lines,
        industry=context.get("industry", ""),
        industry_desc=context.get("industry_desc", ""),
        use_case=context.get("use_case", ""),
        use_case_desc=context.get("use_case_desc", ""),
        scenario_block=scenario_block_markdown(str(context.get("business_scenario") or "")),
        main_sop_markdown=main_sop_markdown,
        clarification_json=json.dumps(clarification_answers_flat, ensure_ascii=False),
    )
    try:
        text = await agent.call_llm(prompt, agent_ctx)
        obj = repair_json(str(text or "").strip(), return_objects=True)
    except Exception as e:
        logger.warning("Step3 语义路由专项抽取 LLM 失败: {}", e)
        return existing
    if isinstance(obj, dict) and isinstance(obj.get("semantic_routing_map"), dict):
        refined_sop["semantic_routing_map"] = obj["semantic_routing_map"]
        extracted = _routing_map_of(refined_sop)
        logger.info(
            "Step3 语义路由专项抽取完成: triggers={} global_seeds={} journey_seeds={} canned_seeds={}",
            len(extracted["journey_triggers"]),
            len(extracted["global_rule_seeds"]),
            len(extracted["journey_rule_seeds"]),
            len(extracted["canned_response_seeds"]),
        )
        return extracted
    logger.warning("Step3 语义路由专项抽取返回格式无效，保留原 routing map")
    return existing


_SOP_STAGE_ANCHOR_RE = re.compile(r"([一-鿿A-Za-z0-9・]{2,12})节点")
_SOP_MD_HEADING_ANCHOR_RE = re.compile(
    r"^#{2,6}\s*(?:\d+(?:\.\d+)*\.?\s+)?(.+?)\s*$", re.MULTILINE
)
_SOP_NODE_NAME_ANCHOR_RE = re.compile(
    r"^-\s*node_name\s*:\s*(?:\d+(?:\.\d+)*\s+)?(.+?)\s*$", re.MULTILINE | re.IGNORECASE
)
_SOP_ANCHOR_STOPWORDS = {
    "该",
    "本",
    "此",
    "对应",
    "相应",
    "各",
    "的",
    "独立",
    "下一",
    "当前",
    "主SOP",
    "LLM",
    "语义骨架",
    "API",
    "注入文本解析",
    "业务确认续跑",
    "Procedure",
}
_SOP_QUOTED_SCRIPT_RE = re.compile(r"[“\"「『]([^”\"」』\n]{4,80})[”\"」』]")
_SOP_OBJECTION_PRE_RE = re.compile(r"(如|例如|针对|异议|顾虑|质疑|婉拒|拒绝|硬拒|担心|示例)")
_INSTRUCTION_MAX_CHARS = 180
_GENERIC_TRANSITION_CONDITION_RE = re.compile(
    r"(安全收尾|进入下一阶段|当前节点目标已完成|同意继续|需要结束|需要安全收尾|"
    r"渠道合规|渠道不合规|符合准入|不符合准入|已完成|办理完成)"
)
_OBSERVABLE_CONDITION_SIGNAL_RE = re.compile(
    r"(客户|用户|访客|系统|检索|匹配|选择|表示|要求|坚持|拒绝|同意|自报|称|说|"
    r"提供|缺失|齐全|未满|超过|命中|未命中|网页|柜台|邮寄|账户)"
)
def _independent_branch_anchor_patterns(context_text: str = ""):
    """独立分流锚点：全部来自 system_config.independent_branch_anchors。"""
    from ..utils.journey_quality_config import independent_branch_anchor_patterns

    return independent_branch_anchor_patterns(context_text=context_text)


def _branch_anchor_context(context: Dict[str, Any]) -> str:
    """只用调用方声明的行业/场景决定专项锚点是否生效。"""
    return "\n".join(
        str(context.get(key) or "")
        for key in (
            "industry",
            "industry_desc",
            "business_desc",
            "use_case",
            "use_case_desc",
            "business_scenario",
        )
    )


_TEMPLATE_SAFETY_CONDITION_RE = re.compile(
    r"(当前对话需要(结束或)?安全收尾|需要安全收尾或结束|安全收尾或结束)"
)


def _normalize_stage_anchor_label(raw: str) -> str:
    name = " ".join(str(raw or "").split()).strip(" `\"'，,。；;")
    name = re.sub(r"^(?:\d+(?:\.\d+)*\.?\s+)", "", name).strip()
    if name.endswith("节点") and len(name) > 2:
        name = name[:-2].strip()
    return name


def _extract_sop_stage_anchors(
    sop_text: str,
    *,
    context_text: str = "",
) -> List[str]:
    """抽取阶段锚点（去重保序）：「X节点」+ markdown 标题 + node_name 短标签。"""
    anchors: List[str] = []
    seen: set = set()

    def _add(raw: str) -> None:
        name = _normalize_stage_anchor_label(raw)
        if len(name) < 2 or len(name) > 36:
            return
        if name in _SOP_ANCHOR_STOPWORDS or name.lower() in {x.lower() for x in _SOP_ANCHOR_STOPWORDS}:
            return
        if any(x in name for x in ("Referance", "Reference", "Step1", "主SOP（")):
            return
        key = name.casefold()
        if key in seen:
            return
        seen.add(key)
        anchors.append(name)

    text = sop_text or ""
    for m in _SOP_STAGE_ANCHOR_RE.finditer(text):
        _add(m.group(1) or "")
    for m in _SOP_MD_HEADING_ANCHOR_RE.finditer(text):
        _add(m.group(1) or "")
    for m in _SOP_NODE_NAME_ANCHOR_RE.finditer(text):
        _add(m.group(1) or "")
    for label in _extract_independent_branch_anchors(text, context_text=context_text):
        _add(label)
    return anchors


def _is_generic_transition_condition(condition: str) -> bool:
    """空泛 condition：模板安全收尾句，或黑盒词且缺少可观测信号。"""
    cond = " ".join(str(condition or "").split()).strip()
    if not cond:
        return True
    if _TEMPLATE_SAFETY_CONDITION_RE.search(cond):
        return True
    if not _GENERIC_TRANSITION_CONDITION_RE.search(cond):
        return False
    return not _OBSERVABLE_CONDITION_SIGNAL_RE.search(cond)


def _extract_independent_branch_anchors(
    sop_text: str,
    *,
    context_text: str = "",
) -> List[str]:
    """从 SOP 正文强制抽取独立分流锚点（配置驱动）。"""
    text = sop_text or ""
    out: List[str] = []
    seen: set = set()
    for pat, label in _independent_branch_anchor_patterns(context_text):
        if pat.search(text):
            key = label.casefold()
            if key not in seen:
                seen.add(key)
                out.append(label)
    return out


def _missing_independent_branch_anchors(
    sop_text: str,
    nodes: List[Dict[str, Any]],
    *,
    context_text: str = "",
) -> List[str]:
    """SOP 含独立分流语义但无独立节点名覆盖时返回缺失锚点。

    仅看 node_name/state_name（不看 instruction）：避免「合进邻节点 instruction」蒙混过关。
    """
    from ..utils.journey_quality_config import independent_branch_core_tokens

    required = _extract_independent_branch_anchors(
        sop_text,
        context_text=context_text,
    )
    if not required:
        return []
    name_blob = " ".join(
        f"{n.get('node_name') or ''} {n.get('state_name') or ''}"
        for n in (nodes or [])
        if isinstance(n, dict)
    )
    token_map = independent_branch_core_tokens()
    missing: List[str] = []
    for label in required:
        tokens = token_map.get(label) or (label[:4],)
        if any(tok and tok in name_blob for tok in tokens):
            continue
        missing.append(label)
    return missing


def _collect_generic_transition_nodes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    bad: List[Dict[str, Any]] = []
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        for tr in n.get("transitions") or []:
            if not isinstance(tr, dict):
                continue
            if _is_generic_transition_condition(str(tr.get("condition") or "")):
                bad.append(n)
                break
    return bad


def _guard_refined_main_sop_node_count(
    refined_sop: Dict[str, Any],
    *,
    seed_backbone: Dict[str, Any],
    expected_count: int,
) -> Dict[str, Any]:
    """防止异常规划破坏来源节点，同时禁止按列表顺序静默截断。

    明显过少时仍回退到来源 seed；明显过多时完整保留并写入审计诊断，
    交给后续来源契约与 Gate 判断。按顺序截取会优先丢掉 SOP 尾部收口，
    无法证明业务安全。
    """
    if not isinstance(refined_sop, dict) or expected_count <= 0:
        return refined_sop
    nodes = refined_sop.get("main_sop_nodes")
    if not isinstance(nodes, list):
        return refined_sop
    min_reasonable = max(2, (expected_count + 1) // 2)
    max_reasonable = max(12, expected_count * 2)
    if len(nodes) < min_reasonable:
        logger.warning(
            "Step3 重生成主SOP节点数={} 明显过少(<{})，回退使用 seed backbone",
            len(nodes),
            min_reasonable,
        )
        refined_sop["main_sop_nodes"] = list(
            seed_backbone.get("main_sop_nodes") or []
        )
        return refined_sop
    if len(nodes) > max_reasonable:
        logger.warning(
            "Step3 重生成主SOP节点数={} 超过建议范围(>{})，完整保留并交由来源契约审计",
            len(nodes),
            max_reasonable,
        )
        diagnostics = list(refined_sop.get("semantic_diagnostics") or [])
        diagnostics.append(
            {
                "code": "NODE_COUNT_ABOVE_HEURISTIC_RANGE",
                "severity": "advisory",
                "expected_count": expected_count,
                "actual_count": len(nodes),
                "recommended_max": max_reasonable,
                "message": "节点数超过启发式建议范围；为避免丢失尾部业务出口，未执行顺序截断。",
            }
        )
        refined_sop["semantic_diagnostics"] = diagnostics
        notes = list(refined_sop.get("assembly_notes") or [])
        notes.append("node_count_guard:retained_overflow_for_source_audit")
        refined_sop["assembly_notes"] = notes
    elif len(nodes) != expected_count:
        logger.info(
            "Step3 主SOP节点数按 LLM 规划保留: {} (seed={})",
            len(nodes),
            expected_count,
        )
    return refined_sop


def _collect_overlong_instruction_nodes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    from ..utils.sop_hierarchy_semantics import extract_fixed_scripts

    bad: List[Dict[str, Any]] = []
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        instr = " ".join(str(n.get("instruction") or "").split()).strip()
        action_text = instr
        for script in extract_fixed_scripts(instr):
            action_text = action_text.replace(script, "", 1)
        if len(action_text) > _INSTRUCTION_MAX_CHARS:
            bad.append(n)
    return bad


def _backfill_fixed_scripts_from_sop(refined_sop: Dict[str, Any], sop_text: str) -> int:
    """确定性固定话术回填兜底：把 SOP 引号话术按"原文位置最近节点"分配到 node_key_info。

    与审计同基准：在 `_main_sop_procedure_text` 抽取的正文上做 bigram 模糊对位
    （source_evidence 允许含省略号/微改写，精确 find 会失配）；客户异议示例类引号
    （前文出现 如/针对/拒绝 等）跳过，由 condition/guideline 覆盖。返回写入话术的条数。
    """
    if not isinstance(refined_sop, dict) or not (sop_text or "").strip():
        return 0
    nodes = [n for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)]
    if not nodes:
        return 0
    proc = _main_sop_procedure_text(sop_text)
    if not proc.strip():
        proc = sop_text or ""
    # step1 markdown 会把 SOP 单句切成多个 "## N. <片段>" 标题行并夹带 seed 字段行，
    # 证据跨片段时滑窗对位会失配；剥掉标题前缀/字段行后用逗号连成连续正文再对位。
    cleaned_lines: List[str] = []
    for ln in proc.split("\n"):
        ln = ln.strip()
        if not ln:
            continue
        if re.match(r"^[-*]?\s*(node_id|node_name|node_key_info|instruction|exit_condition|transitions|source_evidence|sop_id|sop_type|sop_title|sop_description)\s*[:：]", ln):
            continue
        ln = re.sub(r"^#{1,6}\s*\d*\.?\s*", "", ln).strip(" ，,、：:")
        if ln:
            cleaned_lines.append(ln)
    proc = "，".join(cleaned_lines)
    if not proc:
        return 0

    def _pos_of(ev: str) -> int:
        """source_evidence 在 proc 中的最佳模糊对位偏移（滑动窗口 bigram 包含度）。"""
        en = text_ngrams(ev)
        if not en:
            return -1
        win = min(len(proc), max(len(ev), 12) + 6)
        step = max(2, len(ev) // 8)
        best_pos, best_c = -1, 0.0
        pos = 0
        while pos <= max(0, len(proc) - win):
            c = containment(en, text_ngrams(proc[pos : pos + win]))
            if c > best_c:
                best_pos, best_c = pos, c
            pos += step
        if best_c < 0.6:
            return -1
        # 窗口起点可能略早于证据真实起点，用窗口内首个证据四gram粗调
        return best_pos

    anchors_pos: List[tuple] = []
    for n in nodes:
        ev = str(n.get("source_evidence") or "").strip()
        pos = _pos_of(ev) if ev else -1
        if pos >= 0:
            anchors_pos.append((pos, n))
    if not anchors_pos:
        return 0
    anchors_pos.sort(key=lambda x: x[0])
    filled = 0
    seen_quotes: set = set()
    for m in _SOP_QUOTED_SCRIPT_RE.finditer(proc):
        quote = (m.group(1) or "").strip()
        if len(quote) < 4 or quote in seen_quotes:
            continue
        seen_quotes.add(quote)
        pre = proc[max(0, m.start() - 12) : m.start()]
        if _SOP_OBJECTION_PRE_RE.search(pre):
            continue
        target = None
        for pos, node in anchors_pos:
            if pos <= m.start():
                target = node
            else:
                break
        if target is None:
            target = anchors_pos[0][1]
        kinfo = str(target.get("node_key_info") or "")
        if quote in kinfo:
            continue
        target["node_key_info"] = (kinfo + "；" if kinfo else "") + f"固定话术：“{quote}”"
        filled += 1
    return filled
from ..utils.language_utils import (
    build_final_sop_language_instruction,
    filter_items_wrong_language,
    guidelines_predominantly_wrong_language,
)
from ..utils.question_confirm_context import is_question_confirm_quality_path
from ..utils.context_signal_catalog import (
    apply_target_node_ids_from_catalog,
    apply_context_signal_quality_pass_via_llm,
    derive_context_signal_catalog_via_llm,
    ensure_context_signal_catalog_via_llm,
    load_mining_prompt,
    render_mining_prompt,
    observations_payload_from_catalog,
    refine_observation_remarks_as_context_filters,
)
from ..utils.child_journey_blueprint import (
    CHILD_JOURNEY_BLUEPRINT_FILENAME,
    generate_and_write_child_journey_blueprint,
)
from ..utils.context_element_blueprint import (
    CONTEXT_ELEMENT_BLUEPRINT_FILENAME,
    generate_and_write_context_element_blueprint,
    load_context_element_blueprint,
    normalize_context_element_blueprint,
)
from ..utils.child_sop_generation_pipeline import extract_use_case_script_hints
from ..utils.parlant_element_policy import (
    generate_agent_observations_enabled,
    generate_tools_glossary_variables_enabled,
    generate_variables_enabled,
    strip_observation_links_from_guidelines,
)
from ..utils.pipeline_steps import is_child_journey_pipeline_enabled, is_step_enabled
_MACHINE_TOKEN_PATTERNS = [
    re.compile(r"\bAND\b", re.IGNORECASE),
    re.compile(r"\bOR\b", re.IGNORECASE),
    re.compile(r"\bIN\s*\(", re.IGNORECASE),
    re.compile(r"\bIS\s+NOT\s+NULL\b", re.IGNORECASE),
    re.compile(r"=\s*(true|false)\b", re.IGNORECASE),
]


def _ensure_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _contains_machine_tokens(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    return any(p.search(t) for p in _MACHINE_TOKEN_PATTERNS)


def _is_machine_guideline_condition(condition: str) -> bool:
    """Detect code-like guideline conditions without rejecting natural-language English 'and/or'."""
    t = (condition or "").strip()
    if not t:
        return False
    if re.search(r"&&|\|\||==|!=", t):
        return True
    if re.search(r"\bcustomer_[a-z0-9_]+\b", t, re.I):
        return True
    if re.search(r"\breason_[a-z0-9_]+\b", t, re.I):
        return True
    if re.search(r"\btransition_to_state\b|\bexecute_[a-z0-9_]+\b|\bask_[a-z0-9_]+\b", t, re.I):
        return True
    if re.search(r"[a-z]+_[a-z]+\s*[=<>]", t, re.I):
        return True
    if re.search(r"\bIN\s*\(|\bIS\s+NOT\s+NULL\b", t, re.I):
        return True
    return False


_NODE_TOPIC_STOPWORDS = {
    "用户",
    "客户",
    "阶段",
    "当前",
    "关键",
    "结果",
    "服务",
    "操作",
    "信息",
    "完成",
    "确认",
}


def _derive_node_semantic_phrases(node: Dict[str, Any], *, limit: int = 3) -> list[str]:
    """从节点自身语义抽取短语，作为 LLM/DR 失败时的结构性锚点。"""
    text = "，".join(
        str(node.get(k) or "").strip()
        for k in ("node_name", "node_key_info", "exit_condition", "instruction")
        if str(node.get(k) or "").strip()
    )
    if not text:
        return []

    raw_parts = re.split(r"[@。；;，,、\n]|(?:以及)|(?:并)|(?:或)|(?:和)", text)
    phrases: list[str] = []
    for raw in raw_parts:
        part = re.sub(r"\s+", "", str(raw or ""))
        part = part.strip("：:（）()[]【】 ")
        if len(part) < 2:
            continue
        if part in _NODE_TOPIC_STOPWORDS:
            continue
        if any(part == existing or part in existing for existing in phrases):
            continue
        if len(part) > 28:
            part = part[:28]
        phrases.append(part)
        if len(phrases) >= limit:
            break
    return phrases


def _build_node_contract(
    node: Dict[str, Any],
    idx: int,
    total: int,
    *,
    prev_node: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    node_name = str(node.get("node_name") or f"节点{idx+1}")
    node_key_info = str(node.get("node_key_info") or "").strip()
    exit_condition = str(node.get("exit_condition") or "").strip()
    is_first = idx == 0
    is_last = idx == (total - 1)

    goal = node_key_info or f"在[{node_name}]阶段完成核心业务动作并确保可核验。"
    entry_signals = ["用户进入当前主流程阶段，且上一阶段已完成。"]
    if is_first:
        entry_signals.append("用户已表达与本服务相关的初始诉求，并允许继续必要沟通。")
    if not is_first and isinstance(prev_node, dict):
        prev_exit = str(prev_node.get("exit_condition") or "").strip()
        prev_name = str(prev_node.get("node_name") or prev_node.get("node_id") or "").strip()
        if prev_exit:
            entry_signals.append(
                f"上一节点「{prev_name or '前序节点'}」退出条件已满足，且与本节点「{node_name}」业务目标衔接。"
            )
            entry_signals.append(f"可核验的入态依据：{prev_exit[:120]}")
        else:
            entry_signals.append("系统记录显示已满足上一节点退出条件。")
    elif not is_first:
        entry_signals.append("系统记录显示已满足上一节点退出条件。")
    exit_signals = [exit_condition or "已满足本节点可核验完成条件，并可安全流转。"]
    risk_triggers = [
        f"[{node_name}]阶段的必要信息缺失、互相冲突或无法核验。",
        "系统状态、权限、规则或用户确认状态不满足当前节点继续条件。",
    ]
    if is_last:
        risk_triggers.append("结束语缺失或结果记录不完整，可能引发后续争议。")
    must_not_do = ["不得跳过必要告知、用户确认与关键记录。", "不得在缺少可核验依据时执行或承诺结果。"]
    feedback_routes = [
        {
            "condition": str(edge.get("condition") or "").strip(),
            "target_state_id": str(edge.get("target_state_id") or "").strip(),
            "source": str(edge.get("source") or "").strip(),
        }
        for edge in (node.get("transitions") or [])
        if isinstance(edge, dict)
        and str(edge.get("condition") or "").strip()
        and str(edge.get("target_state_id") or "").strip()
    ]

    return {
        "goal": goal,
        "entry_signals": entry_signals,
        "exit_signals": exit_signals,
        "risk_triggers": risk_triggers,
        "must_not_do": must_not_do,
        "fixed_scripts": list(node.get("fixed_scripts") or []),
        "feedback_routes": feedback_routes,
        "materialization_reason": (
            "fixed_script"
            if node.get("fixed_scripts")
            else "feedback_router"
            if len(feedback_routes) > 1
            else "explicit_action"
        ),
    }


def _build_child_generation_anchor(node: Dict[str, Any]) -> Dict[str, Any]:
    node_id = str(node.get("node_id") or "").strip()
    node_name = str(node.get("node_name") or "").strip()
    key = str(node.get("node_key_info") or "").strip()

    topics = _derive_node_semantic_phrases(node, limit=3)
    if len(topics) < 2:
        topics.extend(["节点内必要信息澄清", "节点完成条件核验"])
    topics = topics[:3]

    return {
        "branch_focus": key or f"围绕[{node_name}]阶段的关键目标构造可执行分支。",
        "candidate_child_topics": topics,
        "success_signal": f"已满足[{node_name}]阶段的完成条件，并且关键字段、规则与用户确认状态一致。",
        "failure_signal": f"[{node_name}]阶段存在信息缺失、规则不满足、系统异常或用户确认状态不成立。",
    }


def _enrich_refined_main_sop(
    refined_sop: Dict[str, Any],
    *,
    include_child_anchors: bool = True,
) -> Dict[str, Any]:
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    if not isinstance(nodes, list):
        return refined_sop
    total = len(nodes)
    new_nodes = []
    for idx, raw in enumerate(nodes):
        node = dict(raw) if isinstance(raw, dict) else {}
        prev_node = nodes[idx - 1] if idx > 0 and isinstance(nodes[idx - 1], dict) else None
        node["node_contract"] = _build_node_contract(node, idx, total, prev_node=prev_node)
        if include_child_anchors:
            node["child_generation_anchor"] = _build_child_generation_anchor(node)
        else:
            node.pop("child_generation_anchor", None)
        new_nodes.append(node)
    out = dict(refined_sop or {})
    out["main_sop_nodes"] = new_nodes
    return out


def _step3_state_machine_preflight(nodes: Any) -> Dict[str, Any]:
    """Compute graph validity independently from the model's self-reported audit."""
    items = [node for node in (nodes or []) if isinstance(node, dict)]
    ids = [str(node.get("node_id") or "").strip() for node in items]
    issues: List[str] = []
    if not items:
        return {"passed": False, "issues": ["empty_nodes"], "unreachable": []}
    if "" in ids:
        issues.append("empty_node_id")
    if len(ids) != len(set(ids)):
        issues.append("duplicate_node_id")
    valid_ids = {node_id for node_id in ids if node_id}
    adjacency: Dict[str, List[str]] = {node_id: [] for node_id in valid_ids}
    inbound: Dict[str, int] = {node_id: 0 for node_id in valid_ids}
    missing_outbound: List[str] = []
    dangling_targets: List[str] = []
    terminal_with_outbound: List[str] = []
    empty_conditions: List[str] = []
    self_loops: List[str] = []
    edge_count = 0
    for node in items:
        node_id = str(node.get("node_id") or "").strip()
        transitions = [
            transition
            for transition in (node.get("transitions") or [])
            if isinstance(transition, dict)
        ]
        explicit_terminal = node.get("is_end_state") is True or str(
            node.get("control_type") or ""
        ).strip().lower() in {"terminal", "handoff"}
        if explicit_terminal and transitions:
            terminal_with_outbound.append(node_id)
        if not explicit_terminal and not transitions:
            missing_outbound.append(node_id)
        for transition in transitions:
            target = str(
                transition.get("target_state_id")
                or transition.get("target")
                or transition.get("to")
                or ""
            ).strip()
            condition = str(transition.get("condition") or "").strip()
            if not condition:
                empty_conditions.append(f"{node_id}->{target or '<empty>'}")
            if not target or target not in valid_ids:
                dangling_targets.append(f"{node_id}->{target or '<empty>'}")
                continue
            if target == node_id:
                self_loops.append(node_id)
                continue
            adjacency.setdefault(node_id, []).append(target)
            inbound[target] = inbound.get(target, 0) + 1
            edge_count += 1
    entry = ids[0] if ids else ""
    if entry and inbound.get(entry, 0):
        issues.append(f"entry_has_inbound:{entry}")
    visited = set()
    stack = [entry] if entry else []
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        stack.extend(adjacency.get(current, []))
    unreachable = [node_id for node_id in ids if node_id and node_id not in visited]
    for code, values in (
        ("missing_outbound", missing_outbound),
        ("dangling_targets", dangling_targets),
        ("terminal_with_outbound", terminal_with_outbound),
        ("empty_conditions", empty_conditions),
        ("self_loops", self_loops),
        ("unreachable", unreachable),
    ):
        if values:
            issues.append(f"{code}:{','.join(values[:16])}")
    return {
        "passed": not issues,
        "issues": issues,
        "node_count": len(items),
        "edge_count": edge_count,
        "entry_node_id": entry,
        "missing_outbound": missing_outbound,
        "dangling_targets": dangling_targets,
        "terminal_with_outbound": terminal_with_outbound,
        "empty_conditions": empty_conditions,
        "self_loops": self_loops,
        "unreachable": unreachable,
    }


def _validate_step3_refined_main_sop_quality(
    refined_sop: Dict[str, Any],
    *,
    require_child_anchors: bool = True,
    strict_state_machine: bool = False,
    inline_flow_mode: bool = False,
) -> Dict[str, Any]:
    issues = []
    score = 100
    from ..utils.step3_graph_completion import (
        redundant_same_target_sequence_defects,
    )

    for defect in redundant_same_target_sequence_defects(refined_sop):
        issues.append(
            {
                "severity": "error",
                "node_id": defect["node_id"],
                "message": (
                    "同一目标同时存在具体业务边和冗余 source_sequence_contract 边: "
                    f"{defect['target_state_id']}"
                ),
            }
        )
        score -= 10
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    if not isinstance(nodes, list) or not nodes:
        return {"passed": False, "score": 0, "issues": [{"severity": "error", "message": "main_sop_nodes 为空"}]}

    for n in nodes:
        if not isinstance(n, dict):
            continue
        node_id = str(n.get("node_id") or "").strip()
        for field in ("instruction", "exit_condition", "node_key_info"):
            val = str(n.get(field) or "").strip()
            if not val:
                issues.append({"severity": "error", "node_id": node_id, "message": f"{field} 为空"})
                score -= 10
            elif _contains_machine_tokens(val):
                issues.append({"severity": "error", "node_id": node_id, "message": f"{field} 含机器表达式"})
                score -= 10
        contract = n.get("node_contract") or {}
        anchor = n.get("child_generation_anchor") or {}
        if not isinstance(contract, dict) or not contract.get("goal"):
            issues.append({"severity": "error", "node_id": node_id, "message": "缺少 node_contract.goal"})
            score -= 8
        if require_child_anchors and node_id in {"node_002", "node_003", "node_004"}:
            topics = anchor.get("candidate_child_topics") if isinstance(anchor, dict) else []
            if not isinstance(topics, list) or len(topics) < 2:
                issues.append({"severity": "error", "node_id": node_id, "message": "缺少有效 child_generation_anchor"})
                score -= 8

    # inline_flow 的执行顺序由有向图定义，列表相邻项通常是互斥兄弟分支，不能按相邻主干审计。
    if not inline_flow_mode:
        backbone_ok, backbone_issues = validate_adjacent_backbone_semantics(nodes)
        if not backbone_ok:
            for gap in backbone_issues:
                issues.append(
                    {
                        "severity": "warning",
                        "message": f"相邻节点因果不衔接: {gap}（上一节点成功出口与下一节点职责冲突，建议调整流转或节点职责）",
                    }
                )
                score -= 6

    # 方案A：非终态节点应有规划 transitions（仅 warning，避免触发 lock-to-seed 丢掉规划边）
    from ..utils.business_text_utils import normalize_planned_transitions

    valid_ids = {str(n.get("node_id") or "").strip() for n in nodes if isinstance(n, dict)}
    raw_ids = [str(n.get("node_id") or "").strip() for n in nodes if isinstance(n, dict)]
    if strict_state_machine and ("" in raw_ids or len(raw_ids) != len(set(raw_ids))):
        issues.append(
            {
                "severity": "error",
                "message": "状态机节点 ID 为空或重复",
            }
        )
        score -= 20
    adjacency: Dict[str, List[str]] = {node_id: [] for node_id in valid_ids if node_id}
    inbound: Dict[str, int] = {node_id: 0 for node_id in valid_ids if node_id}
    for idx, n in enumerate(nodes):
        if not isinstance(n, dict):
            continue
        node_id = str(n.get("node_id") or "").strip()
        raw_transitions = [t for t in (n.get("transitions") or []) if isinstance(t, dict)]
        if strict_state_machine:
            for transition in raw_transitions:
                target = str(
                    transition.get("target_state_id")
                    or transition.get("target")
                    or transition.get("to")
                    or ""
                ).strip()
                condition = str(transition.get("condition") or "").strip()
                if not target or target not in valid_ids:
                    issues.append(
                        {
                            "severity": "error",
                            "node_id": node_id,
                            "message": f"transition 目标不存在: {target or '<empty>'}",
                        }
                    )
                    score -= 12
                    continue
                if target == node_id:
                    issues.append(
                        {
                            "severity": "error",
                            "node_id": node_id,
                            "message": "存在未由来源明确声明的自环 transition",
                        }
                    )
                    score -= 12
                    continue
                if not condition:
                    issues.append(
                        {
                            "severity": "error",
                            "node_id": node_id,
                            "message": f"指向 {target} 的 transition.condition 为空",
                        }
                    )
                    score -= 8
                adjacency.setdefault(node_id, []).append(target)
                inbound[target] = inbound.get(target, 0) + 1
        planned = normalize_planned_transitions(
            n.get("transitions"), valid_ids=valid_ids, self_id=node_id
        )
        explicit_terminal = n.get("is_end_state") is True or str(
            n.get("control_type") or ""
        ).strip().lower() in {"terminal", "handoff"}
        if explicit_terminal and planned and strict_state_machine:
            issues.append(
                {
                    "severity": "error",
                    "node_id": node_id,
                    "message": "终态或 handoff 节点存在出边",
                }
            )
            score -= 15
        elif not explicit_terminal and not planned and idx < len(nodes) - 1:
            issues.append(
                {
                    "severity": "error" if strict_state_machine else "warning",
                    "node_id": node_id,
                    "message": "非终态节点缺少 transitions 规划出边（应由 branch_conditions 落地）",
                }
            )
            score -= 12 if strict_state_machine else 4

    state_machine_audit: Dict[str, Any] = {}
    if strict_state_machine:
        state_machine_audit = _step3_state_machine_preflight(nodes)
        existing_messages = {str(issue.get("message") or "") for issue in issues}
        for graph_issue in state_machine_audit.get("issues") or []:
            message = f"状态机预检失败: {graph_issue}"
            if message in existing_messages:
                continue
            issues.append({"severity": "error", "message": message})
            score -= 10

    has_error = any(i.get("severity") == "error" for i in issues)
    return {
        "passed": (not has_error) and score >= 80,
        "score": max(score, 0),
        "issues": issues,
        "state_machine_audit": state_machine_audit,
    }


def _merge_refined_main_sop_nodes_fieldwise(
    seed_backbone: Dict[str, Any],
    refined_sop: Dict[str, Any],
    *,
    lock_node_name: bool = True,
) -> List[Dict[str, Any]]:
    from ..utils.business_text_utils import (
        apply_short_node_names_preserving_semantics,
        merge_main_sop_node_fieldwise,
    )

    seed_nodes = (seed_backbone or {}).get("main_sop_nodes") or []
    refined_nodes = (refined_sop or {}).get("main_sop_nodes") or []
    if not isinstance(seed_nodes, list) or not seed_nodes:
        raw = refined_nodes if isinstance(refined_nodes, list) else []
        return apply_short_node_names_preserving_semantics(
            [n for n in raw if isinstance(n, dict)]
        )
    if not isinstance(refined_nodes, list):
        refined_nodes = []
    merged: List[Dict[str, Any]] = []
    for idx, seed_node in enumerate(seed_nodes):
        seed_node = seed_node if isinstance(seed_node, dict) else {}
        refined_node = (
            refined_nodes[idx] if idx < len(refined_nodes) and isinstance(refined_nodes[idx], dict) else {}
        )
        merged.append(
            merge_main_sop_node_fieldwise(seed_node, refined_node, lock_node_name=lock_node_name)
        )
    # LLM 规划超出 seed 数量的节点保留为新规划节点：node_id 顺延补齐、不与 seed 冲突
    if len(refined_nodes) > len(seed_nodes):
        used_ids = {str(n.get("node_id") or "").strip() for n in merged if isinstance(n, dict)}
        next_seq = len(merged) + 1
        for extra in refined_nodes[len(seed_nodes):]:
            if not isinstance(extra, dict):
                continue
            node = dict(extra)
            node_id = str(node.get("node_id") or "").strip()
            if not node_id or node_id in used_ids:
                while True:
                    candidate = f"node_{next_seq:03d}"
                    next_seq += 1
                    if candidate not in used_ids:
                        node_id = candidate
                        break
                node["node_id"] = node_id
            used_ids.add(node_id)
            if not str(node.get("node_name") or "").strip():
                node["node_name"] = str(node.get("node_key_info") or "").strip() or node_id
            merged.append(node)
    # lock 也可能带回 raw SOP 长句；短名化并把长文回填 instruction/key_info
    return apply_short_node_names_preserving_semantics(merged)


def _normalize_refined_main_sop_nodes(refined_sop: Dict[str, Any]) -> Dict[str, Any]:
    """规范化 LLM 重组后的主SOP骨架：node_id 去重补齐、node_name 兜底。

    与 `_merge_refined_main_sop_nodes_fieldwise` 的按位合并不同，本函数保留
    LLM 规划的整体结构（允许重组/合并/删除种子节点），仅做机器可读性修正。
    """
    from ..utils.business_text_utils import (
        apply_short_node_names_preserving_semantics,
        materialize_transitions_from_branch_conditions,
    )

    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    if not isinstance(nodes, list):
        return refined_sop
    out = dict(refined_sop or {})
    used: set = set()
    new_nodes: List[Dict[str, Any]] = []
    for idx, raw in enumerate(nodes, start=1):
        node = dict(raw) if isinstance(raw, dict) else {}
        node_id = str(node.get("node_id") or "").strip()
        if not node_id or node_id in used:
            seq = idx
            while True:
                candidate = f"node_{seq:03d}"
                seq += 1
                if candidate not in used:
                    node_id = candidate
                    break
        node["node_id"] = node_id
        used.add(node_id)
        if not str(node.get("node_name") or "").strip():
            node["node_name"] = str(node.get("node_key_info") or "").strip() or node_id
        new_nodes.append(node)
    out["main_sop_nodes"] = apply_short_node_names_preserving_semantics(new_nodes)
    # 方案A：规范化节点 transitions，并用 branch_conditions 补齐缺失出边
    return materialize_transitions_from_branch_conditions(out)


def _lock_refined_main_sop_to_seed(
    refined_sop: Dict[str, Any],
    seed_backbone: Dict[str, Any],
    *,
    lock_node_name: bool = True,
) -> Dict[str, Any]:
    """锁定主SOP：node_id/顺序对齐 seed；语义字段 field-wise 合并（G3）。"""
    from ..utils.business_text_utils import materialize_transitions_from_branch_conditions

    seed_nodes = (seed_backbone or {}).get("main_sop_nodes") or []
    if not isinstance(seed_nodes, list) or not seed_nodes:
        return refined_sop

    locked = dict(refined_sop or {})
    locked["main_sop_nodes"] = _merge_refined_main_sop_nodes_fieldwise(
        seed_backbone, refined_sop, lock_node_name=lock_node_name
    )
    # 合并后仍尝试用 branch_conditions 补齐规划出边
    if isinstance(refined_sop.get("sop_semantic_map"), dict):
        locked["sop_semantic_map"] = refined_sop["sop_semantic_map"]
    return materialize_transitions_from_branch_conditions(locked)


_INTERNAL_API_SEMANTIC_DRIFT_TOKENS = (
    "api注入",
    "api 注入",
    "api_injection",
    "apiパラメータ",
    "api参数",
    "api服務健全性",
    "api服务健康",
    "api健康",
    "api service health",
    "api credentials",
    "apiクレデンシャル",
    "クレデンシャル",
    "rate limit",
    "レート制限",
    "session validity",
    "セッション有効性",
    "data injection",
    "データ注入",
    "数据注入",
    "identity verification and api",
)


_API_BUSINESS_ALLOW_TOKENS = (
    "api服务",
    "api 服务",
    "接口服务",
    "开放平台",
    "开发者",
    "软件接口",
    "系统集成",
    "api integration",
    "developer api",
)


def _business_allows_api_semantics(*values: Any) -> bool:
    text = "\n".join(str(v or "") for v in values).lower()
    return any(token.lower() in text for token in _API_BUSINESS_ALLOW_TOKENS)


def _refined_sop_has_internal_api_drift(refined_sop: Dict[str, Any], *, business_text: str = "") -> bool:
    if _business_allows_api_semantics(business_text):
        return False
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    chunks: List[str] = []
    for node in nodes if isinstance(nodes, list) else []:
        if not isinstance(node, dict):
            continue
        for field in ("sop_id", "node_name", "node_key_info", "instruction", "exit_condition"):
            chunks.append(str(node.get(field) or ""))
        for field in ("node_contract", "child_generation_anchor"):
            value = node.get(field)
            if isinstance(value, (dict, list)):
                chunks.append(json.dumps(value, ensure_ascii=False))
    text = "\n".join(chunks).lower()
    return any(token.lower() in text for token in _INTERNAL_API_SEMANTIC_DRIFT_TOKENS)


async def _retry_global_rules_via_llm(
    *,
    context: Dict[str, Any],
    llm_agent: Any | None,
    business_desc: str,
    business_scenario: str,
    language: str,
    failure_reason: str,
    deep_research_text: str = "",
) -> Dict[str, Any] | None:
    """Agent 主路径失败时用 LLM+prompt 重试，禁止 template_fill_mode。"""
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return None
    system = load_mining_prompt("step3_global_rules_retry_system.txt")
    user_tpl = load_mining_prompt("step3_global_rules_retry_user.txt")
    if not system or not user_tpl:
        return None
    source_text = "\n".join(
        [
            str(context.get("business_desc") or business_desc or ""),
            str(context.get("business_scenario") or business_scenario or ""),
            str(deep_research_text or ""),
        ]
    )[:10000]
    lang_instr = str(context.get("final_sop_language_instruction") or "").strip()
    if not lang_instr:
        lang_instr = build_final_sop_language_instruction(
            language,
            list(context.get("supported_languages") or [language]),
        )
    user = (
        user_tpl.replace("{failure_reason}", str(failure_reason or "")[:500])
        .replace("{industry}", str(context.get("industry") or ""))
        .replace("{use_case}", str(context.get("use_case") or ""))
        .replace("{business_desc}", str(business_desc or ""))
        .replace("{scenario_block}", scenario_block_markdown(business_scenario))
        .replace("{source_text}", source_text)
        .replace("{language}", language)
        .replace("{language_instruction}", lang_instr)
    )
    try:
        from ..utils.api3_prompt_optimization import constrained_call_context

        call_context = constrained_call_context(
            context,
            purpose="api3.step3.global_rules.retry",
            timeout_key="global_rules",
        )
        response = await llm_agent.call_llm(f"{system}\n\n{user}", call_context)
        obj = _extract_json_obj_from_text(str(response or ""))
    except Exception as e:
        logger.warning("Step3 global rules LLM retry failed: {}", e)
        return None
    if isinstance(obj.get("global_rules"), dict):
        obj = obj["global_rules"]
    gl = obj.get("agent_guidelines") or obj.get("guidelines")
    if isinstance(gl, list) and gl:
        return obj if "agent_guidelines" in obj else {"agent_guidelines": gl}
    return None


def _extract_json_obj_from_text(text: str) -> Dict[str, Any]:
    if not (text or "").strip():
        return {}
    try:
        obj = repair_json(text, return_objects=True)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {}


def _build_relation_mapping_prompt(
    *,
    business_desc: str,
    business_scenario: str,
    refined_sop: Dict[str, Any],
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    canned_payload: Dict[str, Any],
) -> str:
    system = load_mining_prompt("relation_mapping_system.txt")
    user_tpl = load_mining_prompt("relation_mapping_user.txt")
    if not system or not user_tpl:
        return ""
    user = (
        user_tpl.replace("{business_desc}", str(business_desc or ""))
        .replace("{business_scenario_block}", scenario_block_markdown(business_scenario))
        .replace("{refined_sop_json}", json.dumps(refined_sop, ensure_ascii=False)[:8000])
        .replace("{guidelines_json}", json.dumps(guidelines_payload, ensure_ascii=False)[:8000])
        .replace("{observations_json}", json.dumps(observations_payload, ensure_ascii=False)[:6000])
        .replace(
            "{canned_json}",
            json.dumps(canned_payload if isinstance(canned_payload, dict) else {}, ensure_ascii=False)[:4000],
        )
    )
    return f"{system}\n\n{user}"


def _apply_strong_one_to_one_relations(
    *,
    relation_obj: Dict[str, Any],
    refined_sop: Dict[str, Any],
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    canned_payload: Dict[str, Any],
    min_strength: float = 0.80,
) -> Dict[str, Any]:
    guidelines = list((guidelines_payload or {}).get("agent_guidelines") or [])
    observations = list((observations_payload or {}).get("agent_observations") or [])
    canned_list = list((canned_payload or {}).get("agent_canned_responses") or [])
    node_ids = {str((n or {}).get("node_id") or "") for n in ((refined_sop or {}).get("main_sop_nodes") or []) if isinstance(n, dict)}
    guideline_ids = {str((g or {}).get("guideline_id") or "") for g in guidelines if isinstance(g, dict)}
    observation_ids = {str((o or {}).get("observation_id") or "") for o in observations if isinstance(o, dict)}
    canned_ids = {str((c or {}).get("canned_response_id") or "") for c in canned_list if isinstance(c, dict)}

    raw_rel = (relation_obj or {}).get("guideline_relations") or []
    if not isinstance(raw_rel, list):
        raw_rel = []

    # 1) 基础过滤：ID有效 + 强关系阈值
    candidates = []
    for r in raw_rel:
        if not isinstance(r, dict):
            continue
        gid = str(r.get("guideline_id") or "").strip()
        if gid not in guideline_ids:
            continue
        try:
            strength = float(r.get("strength", 0.0))
        except Exception:
            strength = 0.0
        if strength < min_strength:
            continue
        nid = str(r.get("target_node_id") or "").strip()
        oid = str(r.get("dependency_observation_id") or "").strip()
        cid = str(r.get("bind_canned_response_id") or "").strip()
        nid = nid if nid in node_ids else ""
        oid = oid if oid in observation_ids else ""
        cid = cid if cid in canned_ids else ""
        # 全局 guideline 必须具备可观测前置条件；canned 绑定按需，不强制每条都有。
        if not oid:
            continue
        candidates.append(
            {
                "guideline_id": gid,
                "target_node_id": nid,
                "dependency_observation_id": oid,
                "bind_canned_response_id": cid,
                "strength": strength,
                "reason": str(r.get("reason") or "").strip(),
            }
        )

    # 关系建模 LLM 可能漏选，但 GlobalRulesAgent 自身已在同一语义包中给出有效关系。
    # 这类关系来自全局生成阶段，不是验证阶段补字段，可作为强关系候选保留。
    existing_candidate_gids = {str(x.get("guideline_id") or "").strip() for x in candidates}
    for g in guidelines:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id") or "").strip()
        if not gid or gid in existing_candidate_gids:
            continue
        deps = [str(x).strip() for x in (g.get("dependencies") or g.get("bind_observation_ids") or []) if str(x).strip() in observation_ids]
        crs = [str(x).strip() for x in (g.get("bind_canned_response_ids") or []) if str(x).strip() in canned_ids]
        nodes = [str(x).strip() for x in (g.get("target_node_ids") or []) if str(x).strip() in node_ids]
        if not deps:
            continue
        candidates.append(
            {
                "guideline_id": gid,
                "target_node_id": nodes[0] if nodes else "",
                "dependency_observation_id": deps[0],
                "bind_canned_response_id": crs[0] if crs else "",
                "strength": min_strength,
                "reason": "保留 GlobalRulesAgent 同一语义包中已声明的有效 observation/canned 关系",
            }
        )

    # 2) 每个 guideline 只保留最强一条
    best_by_guideline: Dict[str, Dict[str, Any]] = {}
    for r in candidates:
        prev = best_by_guideline.get(r["guideline_id"])
        if prev is None or float(r["strength"]) > float(prev["strength"]):
            best_by_guideline[r["guideline_id"]] = r
    selected = list(best_by_guideline.values())

    # 3) 一对一冲突消解（target 也不能重复）
    def _dedupe_target(relations: list, target_key: str) -> list:
        grouped: Dict[str, list] = {}
        for item in relations:
            tid = str(item.get(target_key) or "").strip()
            if not tid:
                continue
            grouped.setdefault(tid, []).append(item)
        keep_ids = set()
        for tid, items in grouped.items():
            items_sorted = sorted(items, key=lambda x: float(x.get("strength", 0.0)), reverse=True)
            keep_ids.add(id(items_sorted[0]))
        out = []
        for item in relations:
            tid = str(item.get(target_key) or "").strip()
            if not tid:
                out.append(item)
            elif id(item) in keep_ids:
                out.append(item)
            else:
                item = dict(item)
                item[target_key] = ""
                out.append(item)
        return out

    selected = _dedupe_target(selected, "target_node_id")
    selected = _dedupe_target(selected, "dependency_observation_id")
    selected = _dedupe_target(selected, "bind_canned_response_id")

    # 去重后可能把某条记录的三类目标都清空，这类记录不再视为强关系，直接丢弃
    selected = [
        r
        for r in selected
        if str(r.get("target_node_id") or "").strip()
        or str(r.get("dependency_observation_id") or "").strip()
        or str(r.get("bind_canned_response_id") or "").strip()
    ]

    relation_by_gid = {r["guideline_id"]: r for r in selected}

    # 4) 回填到 guideline；无关系的 guideline 视为孤儿并清理
    # 先剥离 Agent 产出的旧 dependencies/exclusions 等，避免弱关系或脏引用残留
    _STRIP_REL_KEYS = (
        "dependencies",
        "exclusions",
        "bind_canned_response_ids",
        "target_node_ids",
        "relation_strength",
        "relation_reason",
    )
    updated_guidelines = []
    orphan_guideline_ids = []
    for g in guidelines:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("guideline_id") or "").strip()
        rel = relation_by_gid.get(gid)
        if not rel:
            orphan_guideline_ids.append(gid)
            continue
        gg = {k: v for k, v in g.items() if k not in _STRIP_REL_KEYS}
        gg["target_node_ids"] = [rel["target_node_id"]] if rel.get("target_node_id") else []
        # 仅保留强关系：至多 1 个 observation id（Parlant dependency 语义）
        gg["dependencies"] = [rel["dependency_observation_id"]] if rel.get("dependency_observation_id") else []
        gg["bind_observation_ids"] = [rel["dependency_observation_id"]] if rel.get("dependency_observation_id") else []
        gg["bind_canned_response_ids"] = [rel["bind_canned_response_id"]] if rel.get("bind_canned_response_id") else []
        gg["relation_strength"] = float(rel.get("strength", 0.0))
        gg["relation_reason"] = rel.get("reason", "")
        updated_guidelines.append(gg)

    used_obs = {str((g or {}).get("dependencies", [""])[0] or "") for g in updated_guidelines if (g or {}).get("dependencies")}
    used_obs.discard("")
    updated_observations = []
    for o in observations:
        if not isinstance(o, dict):
            continue
        oid = str(o.get("observation_id") or "").strip()
        if oid in used_obs:
            oo = dict(o)
            bind_guideline_ids = [
                str(g.get("guideline_id"))
                for g in updated_guidelines
                if oid in (g.get("dependencies") or []) or oid in (g.get("bind_observation_ids") or [])
            ]
            oo["bind_guideline_ids"] = bind_guideline_ids
            updated_observations.append(oo)

    updated_canned = []
    for c in canned_list:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("canned_response_id") or "").strip()
        cc = dict(c)
        cc["bind_guideline_ids"] = [
            str(g.get("guideline_id"))
            for g in updated_guidelines
            if cid in (g.get("bind_canned_response_ids") or [])
        ]
        updated_canned.append(cc)

    # 若强关系映射后没有任何 guideline，用最高优先级 guideline 自身语义构造最小闭环。
    # 这是 Step3 全局生成阶段的语义兜底，而不是 Step8 验证阶段补字段。
    if not updated_guidelines:
        logger.warning(
            "关系映射后 guideline 为空（min_strength={}），使用最高优先级 guideline 构造最小全局语义闭环",
            min_strength,
        )
        fallback_guideline = None
        sorted_guidelines = sorted(
            [g for g in guidelines if isinstance(g, dict)],
            key=lambda g: normalize_guideline_priority(g.get("priority"), default=99),
        )
        for candidate in sorted_guidelines:
            if str(candidate.get("guideline_id") or "").strip() and str(candidate.get("condition") or "").strip() and str(candidate.get("action") or "").strip():
                fallback_guideline = dict(candidate)
                break
        if fallback_guideline:
            gid = str(fallback_guideline.get("guideline_id") or "global_guideline_001").strip()
            obs_id = f"{gid}_obs_001"
            cr_id = f"{gid}_cr_001"
            target_nodes = [
                str(x).strip()
                for x in _ensure_list(fallback_guideline.get("target_node_ids"))
                if str(x).strip() in node_ids
            ]
            gg = {k: v for k, v in fallback_guideline.items() if k not in _STRIP_REL_KEYS}
            gg["target_node_ids"] = target_nodes
            gg["dependencies"] = [obs_id]
            gg["bind_observation_ids"] = [obs_id]
            gg["bind_canned_response_ids"] = []  # 兜底不强制创建 canned_response
            gg["relation_strength"] = min_strength
            gg["relation_reason"] = "Step3 全局语义兜底：由 guideline condition/action 构造最小 observation 闭环（canned 按需绑定）"
            oo = {
                "observation_id": obs_id,
                "condition": str(fallback_guideline.get("condition") or "").strip(),
                "remark": f"由全局 guideline `{gid}` 的 condition 构造，用作该 guideline 的可观测前置条件",
                "bind_guideline_ids": [gid],
            }
            return {
                "guidelines_payload": {**(guidelines_payload or {}), "agent_guidelines": [gg]},
                "observations_payload": {**(observations_payload or {}), "agent_observations": [oo]},
                "canned_payload": ({**(canned_payload or {}), "agent_canned_responses": []} if isinstance(canned_payload, dict) else {"agent_canned_responses": []}),
                "relation_audit": {
                    "min_strength": min_strength,
                    "fallback_minimal_semantic_package": True,
                    "input_relations": len(raw_rel),
                    "selected_relations": 0,
                    "orphan_guidelines_removed": len([x for x in orphan_guideline_ids if x]),
                    "remaining_guidelines": 1,
                    "remaining_observations": 1,
                    "remaining_canned_responses": 0,
                },
            }
        return {
            "guidelines_payload": {**(guidelines_payload or {}), "agent_guidelines": []},
            "observations_payload": {**(observations_payload or {}), "agent_observations": []},
            "canned_payload": ({**(canned_payload or {}), "agent_canned_responses": []} if isinstance(canned_payload, dict) else {}),
            "relation_audit": {
                "min_strength": min_strength,
                "reverted_empty_mapping": False,
                "input_relations": len(raw_rel),
                "selected_relations": 0,
                "orphan_guidelines_removed": len([x for x in orphan_guideline_ids if x]),
                "remaining_guidelines": 0,
                "remaining_observations": 0,
                "remaining_canned_responses": 0,
            },
        }

    return {
        "guidelines_payload": {**(guidelines_payload or {}), "agent_guidelines": updated_guidelines},
        "observations_payload": {**(observations_payload or {}), "agent_observations": updated_observations},
        "canned_payload": ({**(canned_payload or {}), "agent_canned_responses": updated_canned} if isinstance(canned_payload, dict) else {}),
        "relation_audit": {
            "min_strength": min_strength,
            "input_relations": len(raw_rel),
            "selected_relations": len(selected),
            "orphan_guidelines_removed": len([x for x in orphan_guideline_ids if x]),
            "remaining_guidelines": len(updated_guidelines),
            "remaining_observations": len(updated_observations),
            "remaining_canned_responses": len(updated_canned),
        },
    }


def _extract_agent_canned_payload(*, result: Dict[str, Any] | None, context_canned: Any) -> Dict[str, Any]:
    """优先使用 GlobalRulesAgent 统一语义包中的 canned responses，兜底使用上下文传入话术。"""
    gr = (result or {}).get("global_rules") if isinstance(result, dict) else {}
    gr = gr if isinstance(gr, dict) else {}
    raw_canned = gr.get("agent_canned_responses")
    if raw_canned is None and isinstance(result, dict):
        raw_canned = result.get("agent_canned_responses")
    if isinstance(raw_canned, dict) and isinstance(raw_canned.get("agent_canned_responses"), list):
        return raw_canned
    if isinstance(raw_canned, list) and raw_canned:
        return {
            "agent_id": str(gr.get("agent_id") or (result or {}).get("agent_id") or "agent_001"),
            "remark": str(gr.get("remark") or "GlobalRulesAgent 生成的全局 canned responses"),
            "agent_canned_responses": raw_canned,
        }
    if isinstance(context_canned, dict):
        if isinstance(context_canned.get("agent_canned_responses"), list):
            return context_canned
        if isinstance(context_canned.get("canned_responses"), list):
            return {
                "agent_id": str(context_canned.get("agent_id") or "agent_001"),
                "remark": str(context_canned.get("remark") or "上下文传入的全局 canned responses"),
                "agent_canned_responses": context_canned.get("canned_responses") or [],
            }
    return {}


def _reject_template_fallback(context: Dict[str, Any], detail: str) -> None:
    """禁止 template_fill_mode / mock_mode 空壳兜底，生成失败即终止。"""
    raise RuntimeError(f"[step3_no_template_fallback] {detail}")


class _SkipContextElementBlueprint(Exception):
    """内部控制流：Tools/Variables 元素下线时跳过 context_element_blueprint 生成。"""


def _resolve_guardrail_mode(context: Dict[str, Any] | None, section: str) -> str:
    ctx = context if isinstance(context, dict) else {}
    config = ctx.get("config", {}) if isinstance(ctx.get("config"), dict) else {}
    section_cfg = config.get(section, {}) if isinstance(config.get(section), dict) else {}
    policy_cfg = config.get("dehardcode_policy", {}) if isinstance(config.get("dehardcode_policy"), dict) else {}
    mode = str(
        section_cfg.get("guardrail_mode")
        or policy_cfg.get("guardrail_mode")
        or "off"
    ).strip().lower()
    if mode not in {"off", "fill_missing_only", "legacy_industry_templates"}:
        mode = "off"
    return mode


def _build_scene_catalog_lines(
    refined_sop: Dict[str, Any] | None,
    *,
    max_nodes: int = 12,
    include_child_topics: bool = True,
) -> str:
    """Summarize main SOP nodes as a Scene Catalog for global rule repair prompts."""
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    if not isinstance(nodes, list) or not nodes:
        return "（无主 SOP 节点；按 business_desc / useCase 推断场景）"
    lines: list[str] = []
    for idx, node in enumerate(nodes[:max_nodes]):
        if not isinstance(node, dict):
            continue
        nid = str(node.get("node_id") or f"node_{idx + 1:03d}")
        name = str(node.get("node_name") or "")
        key = str(node.get("node_key_info") or "")[:120]
        exit_c = str(node.get("exit_condition") or "")[:100]
        anchor = node.get("child_generation_anchor") if isinstance(node.get("child_generation_anchor"), dict) else {}
        topics = [str(t).strip() for t in _ensure_list(anchor.get("candidate_child_topics")) if str(t).strip()][:3]
        lines.append(f"- {nid} [{name}] 关键: {key or '—'} | 完成: {exit_c or '—'}")
        if include_child_topics and topics:
            lines.append(f"  分支候选主题: {', '.join(topics)}")
    return "\n".join(lines) if lines else "（无主 SOP 节点；按 business_desc / useCase 推断场景）"


def _build_opening_greet_constraints(
    refined_sop: Dict[str, Any] | None,
    *,
    business_scenario: str = "",
    use_case_desc: str = "",
) -> str:
    """Opening/greet-specific constraints tied to node_001 and useCase script hints."""
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    first = nodes[0] if nodes and isinstance(nodes[0], dict) else {}
    node_id = str(first.get("node_id") or "node_001")
    node_name = str(first.get("node_name") or "开场")
    node_key = str(first.get("node_key_info") or "").strip()
    hints = extract_use_case_script_hints(f"{use_case_desc}\n{business_scenario}")
    lines = [
        f"- 首节点 {node_id} / {node_name}：{node_key or '完成外呼开场与身份说明'}",
        "- 问候类 guideline/canned 必须体现：客服身份 + 本 useCase 具体目的（禁止泛化「您好，这里是客服中心」而不提业务）",
        "- condition 示例：当外呼接通且客户首次应答时 / When the outbound call connects and the customer responds",
    ]
    if hints and hints not in {"（无）", ""}:
        lines.append(f"- useCase Opening 参考方向:\n{hints}")
    return "\n".join(lines)


def _build_branch_semantic_anchors_json(refined_sop: Dict[str, Any] | None) -> str:
    """Per-node branch semantic anchors for global↔branch alignment in repair prompts."""
    nodes = (refined_sop or {}).get("main_sop_nodes") or []
    anchors: list[dict] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        nid = str(node.get("node_id") or "").strip()
        if not nid:
            continue
        anchor = (
            node.get("child_generation_anchor")
            if isinstance(node.get("child_generation_anchor"), dict)
            else _build_child_generation_anchor(node)
        )
        anchors.append(
            {
                "node_id": nid,
                "node_name": str(node.get("node_name") or ""),
                "branch_focus": str(anchor.get("branch_focus") or "")[:240],
                "candidate_child_topics": [
                    str(t).strip() for t in _ensure_list(anchor.get("candidate_child_topics")) if str(t).strip()
                ][:3],
                "success_signal": str(anchor.get("success_signal") or "")[:200],
                "failure_signal": str(anchor.get("failure_signal") or "")[:200],
            }
        )
    return json.dumps(anchors[:12], ensure_ascii=False, indent=2)[:4000]


def _iter_clarification_qa_pairs(clarification_doc: Dict[str, Any] | None) -> List[tuple[str, str]]:
    pairs: List[tuple[str, str]] = []
    if not isinstance(clarification_doc, dict):
        return pairs
    for item in _ensure_list(clarification_doc.get("questions")):
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        answer = str(item.get("answer") or "").strip()
        if question and answer:
            pairs.append((question, answer))
    return pairs


def _inject_clarification_policy_guidelines(
    *,
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    clarification_doc: Dict[str, Any] | None,
    language: str = "zh-CN",
) -> Dict[str, Any]:
    """将 Step2 澄清问答中的关键政策沉淀为可观测的全局 guideline（补缺，不重复）。"""
    gp = dict(guidelines_payload or {})
    op = dict(observations_payload or {})
    guidelines = [dict(x) for x in _ensure_list(gp.get("agent_guidelines")) if isinstance(x, dict)]
    observations = [dict(x) for x in _ensure_list(op.get("agent_observations")) if isinstance(x, dict)]
    existing_conditions = {str(g.get("condition") or "").strip() for g in guidelines}

    policy_specs: List[dict] = []
    for question, answer in _iter_clarification_qa_pairs(clarification_doc):
        q, a = question, answer
        if any(k in q for k in ("电话", "来源", "渠道", "有我电话")) and any(k in a for k in ("模糊", "不便透露", "无法告知")):
            policy_specs.append(
                {
                    "guideline_id": "gl_clarify_phone_source_policy",
                    "condition": "客户追问外呼号码来源或个人信息获取渠道",
                    "action": "礼貌说明无法透露具体来源渠道并转入业务说明",
                    "description": f"澄清问答沉淀：{q} → {a}。不得直接披露名单来源或第三方渠道细节。",
                    "target_node_ids": ["node_001"],
                    "bind_observation_ids": ["obs_ctx_opening"],
                    "priority": 2,
                }
            )
        if any(k in q for k in ("查不到", "历史投保", "系统故障", "系统")) and any(k in a for k in ("如实", "告知")):
            policy_specs.append(
                {
                    "guideline_id": "gl_clarify_policy_lookup_failure",
                    "condition": "系统暂无法查询到客户历史投保记录",
                    "action": "如实告知系统查询失败并改由客户口述现有保障情况",
                    "description": f"澄清问答沉淀：{q} → {a}。禁止编造保单记录。",
                    "target_node_ids": ["node_002"],
                    "bind_observation_ids": ["obs_ctx_cooperative"],
                    "priority": 2,
                }
            )
        if any(k in q for k in ("收益率", "预期收益", "保证收益", "回报")):
            policy_specs.append(
                {
                    "guideline_id": "gl_clarify_no_guaranteed_return",
                    "condition": "客户询问产品收益率、预期回报或保证收益",
                    "action": "明确说明不保证投资收益并仅介绍保障范围与条款",
                    "description": (
                        f"澄清问答沉淀：{q} → {a}。"
                        "合规优先：无论业务答案如何表述，对外不得承诺具体收益率或保证回报。"
                    ),
                    "target_node_ids": ["node_003"],
                    "bind_observation_ids": ["obs_ctx_commitment_ready"],
                    "priority": 1,
                }
            )

    obs_by_id = {str(o.get("observation_id") or "").strip(): o for o in observations if str(o.get("observation_id") or "").strip()}
    for spec in policy_specs:
        cond = str(spec.get("condition") or "").strip()
        if not cond or cond in existing_conditions:
            continue
        gid = str(spec.get("guideline_id") or "").strip()
        if any(str(g.get("guideline_id") or "") == gid for g in guidelines):
            continue
        rule = {
            "guideline_id": gid,
            "scope": "Global",
            "composition_mode": "FLUID",
            "condition": cond,
            "action": str(spec.get("action") or "").strip(),
            "description": str(spec.get("description") or "").strip(),
            "priority": int(spec.get("priority") or 2),
            "target_node_ids": list(spec.get("target_node_ids") or []),
            "source": "clarification_policy",
            "evidence": "step2_clarification_qa",
        }
        rule = ensure_guideline_description(rule)
        deps = [str(x).strip() for x in _ensure_list(spec.get("bind_observation_ids")) if str(x).strip() in obs_by_id]
        if deps:
            rule["dependencies"] = deps
            rule["bind_observation_ids"] = deps
        guidelines.append(rule)
        existing_conditions.add(cond)
        logger.info("Step3 injected clarification policy guideline: {}", gid)

    gp["agent_guidelines"] = guidelines
    return gp


async def _derive_business_global_rule_package(
    *,
    context: Dict[str, Any],
    clarification_answers_flat: Dict[str, str],
    language: str,
    llm_agent: Any | None = None,
    existing_guidelines: list[dict] | None = None,
    deep_research_text: str = "",
    refined_sop: Dict[str, Any] | None = None,
    context_signal_catalog: Dict[str, Any] | None = None,
    language_instruction: str = "",
    failure_hint: str = "",
) -> tuple[list[dict], list[dict], list[dict]]:
    """Use the model to repair a thin global package without injecting fixed industry templates."""
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return [], [], []

    source_text = "\n".join(
        [
            str(context.get("industry") or ""),
            str(context.get("industry_desc") or ""),
            str(context.get("use_case") or ""),
            str(context.get("use_case_desc") or ""),
            str(context.get("business_desc") or ""),
            str(context.get("business_scenario") or ""),
            str(context.get("main_sop_markdown") or ""),
            json.dumps(context.get("main_sop_backbone") or {}, ensure_ascii=False),
            json.dumps(clarification_answers_flat or {}, ensure_ascii=False),
            str(deep_research_text or ""),
        ]
    )
    existing_json = json.dumps(existing_guidelines or [], ensure_ascii=False)[:6000]
    business_scenario = str(context.get("business_scenario") or "")
    use_case_desc = str(context.get("use_case_desc") or "")
    child_enabled = bool(context.get("child_journey_pipeline_enabled"))
    scene_catalog = _build_scene_catalog_lines(refined_sop, include_child_topics=child_enabled)
    opening_constraints = _build_opening_greet_constraints(
        refined_sop,
        business_scenario=business_scenario,
        use_case_desc=use_case_desc,
    )
    branch_anchors = _build_branch_semantic_anchors_json(refined_sop) if child_enabled else ""
    scenario_block = scenario_block_markdown(business_scenario)
    catalog = dict(context_signal_catalog or {})
    catalog_obs = [dict(x) for x in _ensure_list(catalog.get("agent_observations")) if isinstance(x, dict)]
    catalog_obs_ids = {str(x.get("observation_id") or "").strip() for x in catalog_obs if str(x.get("observation_id") or "").strip()}
    catalog_topics = catalog.get("guideline_topics_required") or []
    catalog_block = ""
    if catalog_obs or catalog_topics:
        catalog_block = (
            "## 已完成的上下文门控分析（observation 门控已确定，勿重复生成镜像 observation）\n"
            f"场景分析: {catalog.get('scene_analysis') or ''}\n"
            f"门控目录:\n{json.dumps(catalog, ensure_ascii=False, indent=2)[:7000]}\n\n"
            "【硬性要求】\n"
            "- agent_observations 通常应为 []（门控已在目录中）；仅当目录明显缺失且业务有证据时才补 1 条\n"
            "- 只为 guideline_topics_required 中有 evidence 的主题生成 guideline\n"
            "- 每条 guideline 必须 dependencies 引用目录中的 observation_id\n"
            "- guideline.condition 须比 observation **更窄**，描述本回合单一动作触发\n"
            "- 无业务证据的主题不要生成 guideline\n\n"
        )
    system = load_mining_prompt("business_global_rule_repair_system.txt")
    user_tpl = load_mining_prompt("business_global_rule_repair_user.txt")
    if not system or not user_tpl:
        return [], [], []
    _g_seeds_block = _routing_seeds_block(_routing_map_of(refined_sop or {})["global_rule_seeds"])
    rule_seeds_block = (
        "## 全局规则种子（step3 语义路由产出，每条必须落地为 ≥1 条 guideline；禁止与节点级细节重叠）\n"
        + _g_seeds_block
        + "\n\n"
        if _g_seeds_block
        else ""
    )
    # §24 B2：canned_response_seeds 注入全局包修复 prompt（话术种子→canned 落地）
    _c_seeds_block = _routing_seeds_block(_routing_map_of(refined_sop or {})["canned_response_seeds"])
    canned_seeds_block = (
        "## 话术种子（step3 语义路由产出，每条必须落地为 ≥1 条 agent_canned_responses）\n"
        + _c_seeds_block
        + "\n\n"
        if _c_seeds_block
        else ""
    )
    user = (
        user_tpl.replace("{catalog_block}", catalog_block)
        .replace("{rule_seeds_block}", rule_seeds_block)
        .replace("{canned_seeds_block}", canned_seeds_block)
        .replace("{scene_catalog}", scene_catalog)
        .replace("{opening_constraints}", opening_constraints)
        .replace("{branch_anchors}", branch_anchors)
        .replace("{language}", language)
        .replace("{language_instruction}", str(language_instruction or build_final_sop_language_instruction(language, [language])))
        .replace("{existing_json}", existing_json)
        .replace("{industry}", str(context.get("industry") or ""))
        .replace("{use_case}", str(context.get("use_case") or ""))
        .replace("{business_desc}", str(context.get("business_desc") or ""))
        .replace("{scenario_block}", scenario_block)
        .replace("{source_text}", source_text[:10000])
    )
    prompt = f"{system}\n\n{user}"
    if failure_hint:
        prompt += f"\n\n## 上次生成失败原因\n{str(failure_hint).strip()}\n"

    try:
        response = await llm_agent.call_llm(prompt, context)
        obj = _extract_json_obj_from_text(str(response or ""))
    except Exception as e:
        logger.warning("Step3 LLM business global package repair failed: {}", e)
        return [], [], []

    if isinstance(obj.get("global_rules"), dict):
        obj = obj["global_rules"]

    raw_rules = [dict(x) for x in _ensure_list(obj.get("agent_guidelines") or obj.get("guidelines")) if isinstance(x, dict)]
    raw_obs = [dict(x) for x in _ensure_list(obj.get("agent_observations") or obj.get("observations")) if isinstance(x, dict)]
    raw_canned = [dict(x) for x in _ensure_list(obj.get("agent_canned_responses") or obj.get("canned_responses")) if isinstance(x, dict)]
    if not raw_rules:
        return [], [], []

    source_lower = source_text.lower()
    contamination_terms = tuple(lexicon_contamination_terms())
    industry_blob = " ".join(
        [
            str(context.get("industry") or ""),
            str(context.get("industry_desc") or ""),
            str(context.get("use_case") or ""),
            str(context.get("use_case_desc") or ""),
            str(context.get("business_desc") or ""),
            str(context.get("business_scenario") or ""),
            source_lower,
        ]
    ).lower()
    industry_allowed: set[str] = set()
    for detect_tokens, allow_tokens in lexicon_industry_allow_rules():
        if any(k in industry_blob for k in detect_tokens):
            industry_allowed.update(allow_tokens)
    industry_allowed = {str(x).lower() for x in industry_allowed}

    def _contaminated(item: dict) -> bool:
        text = json.dumps(item, ensure_ascii=False).lower()
        for term in contamination_terms:
            token = term.lower()
            if token in text and token not in source_lower and token not in industry_allowed:
                return True
        return False

    obs_by_id = {str(x.get("observation_id") or "").strip(): x for x in raw_obs if str(x.get("observation_id") or "").strip()}
    cr_by_id = {str(x.get("canned_response_id") or "").strip(): x for x in raw_canned if str(x.get("canned_response_id") or "").strip()}
    rules: list[dict] = []
    observations: list[dict] = []
    canned: list[dict] = []

    # 上限 20：配合全局规则库 ~20 条目标，repair 需要足够的补充空间
    for idx, raw in enumerate(raw_rules[:20], start=1):
        if _contaminated(raw):
            logger.warning("Step3 dropped LLM repair guideline due to cross-domain terms: {}", raw.get("guideline_id"))
            continue
        condition = str(raw.get("condition") or "").strip()
        action = str(raw.get("action") or "").strip()
        if not condition or not action:
            continue
        if is_vague_condition(condition) or _is_machine_guideline_condition(condition):
            logger.warning(
                "Step3 dropped LLM repair guideline due to vague/machine condition: {}",
                raw.get("guideline_id"),
            )
            continue
        gid = str(raw.get("guideline_id") or raw.get("id") or f"biz_llm_guideline_{idx:03d}").strip()
        deps = [
            str(x).strip()
            for x in _ensure_list(raw.get("bind_observation_ids") or raw.get("dependencies"))
            if str(x).strip() in obs_by_id or str(x).strip() in catalog_obs_ids
        ]
        oid = deps[0] if deps else ""
        cid = ""
        for candidate_id in _ensure_list(raw.get("bind_canned_response_ids")):
            token = str(candidate_id or "").strip()
            if not token or token not in cr_by_id:
                continue
            if str(cr_by_id[token].get("content") or "").strip():
                cid = token
                break
        if not oid:
            if catalog_obs_ids:
                logger.warning("Step3 dropped repair guideline without catalog observation dep: {}", gid)
                continue
            oid = f"biz_llm_obs_{idx:03d}"

        rule = dict(raw)
        rule.update(
            {
                "guideline_id": gid,
                "scope": str(rule.get("scope") or "agent_global"),
                "condition": condition,
                "action": action,
                "description": str(rule.get("description") or "").strip(),
                "priority": normalize_guideline_priority(rule.get("priority"), default=2),
                "composition_mode": normalize_composition_mode(rule.get("composition_mode")),
                "dependencies": deps if deps else [oid],
                "bind_observation_ids": deps if deps else [oid],
                "bind_canned_response_ids": [cid] if cid else [],
                "source": "llm_business_repair",
            }
        )
        rule = ensure_guideline_description(rule, language=language)

        existing_obs = next((o for o in observations if str(o.get("observation_id") or "") == oid), None)
        if existing_obs:
            binds = [str(x) for x in _ensure_list(existing_obs.get("bind_guideline_ids")) if str(x).strip()]
            if gid not in binds:
                binds.append(gid)
            existing_obs["bind_guideline_ids"] = binds
            obs = existing_obs
        else:
            obs = dict(obs_by_id.get(oid) or {})
            obs.update(
                {
                    "observation_id": oid,
                    "condition": str(obs.get("condition") or f"对话中出现与 {condition[:30]} 相关的可观测信号").strip(),
                    "remark": str(obs.get("remark") or "全局观测：检测对话状态以门控 guideline/tool").strip(),
                    "bind_guideline_ids": [gid],
                }
            )

        if cid:
            cr = dict(cr_by_id.get(cid) or {})
            cr.update(
                {
                    "canned_response_id": cid,
                    "content": _normalize_canned_content(rule, str(cr.get("content") or action).strip(), cid),
                    "language": str(cr.get("language") or language),
                    "bind_guideline_ids": [gid],
                }
            )
            if _contaminated(obs) or _contaminated(cr):
                logger.warning("Step3 dropped LLM repair package due to cross-domain observation/canned terms: {}", gid)
                continue
            canned.append(cr)
        elif _contaminated(obs):
            logger.warning("Step3 dropped LLM repair observation due to cross-domain terms: {}", gid)
            continue
        rules.append(rule)
        if existing_obs is None:
            observations.append(obs)

    # 多对多：收集所有依赖每个 observation 的 guideline
    obs_to_guidelines: dict[str, list[str]] = {}
    for r in rules:
        for dep_oid in _ensure_list(r.get("dependencies") or r.get("bind_observation_ids")):
            dep_oid = str(dep_oid).strip()
            if dep_oid:
                obs_to_guidelines.setdefault(dep_oid, [])
                rid = str(r.get("guideline_id") or "").strip()
                if rid and rid not in obs_to_guidelines[dep_oid]:
                    obs_to_guidelines[dep_oid].append(rid)
    for obs in observations:
        oid = str(obs.get("observation_id") or "").strip()
        obs["bind_guideline_ids"] = obs_to_guidelines.get(oid, [str(obs.get("bind_guideline_ids", [""])[0] or "")])

    if catalog_obs_ids:
        return rules, [], canned

    return rules, observations, canned


async def _topup_global_guidelines_to_target(
    *,
    guidelines_payload: Dict[str, Any],
    context: Dict[str, Any],
    llm_agent: Any | None,
    primary_language: str,
    refined_sop: Dict[str, Any] | None,
    clarification_answers_flat: Dict[str, str],
    target_min: int = 3,
    target_ideal: int = 3,
    max_rounds: int = 2,
) -> Dict[str, Any]:
    """仅在规则不足下限时检查有证据支撑的必要规则缺口。

    与 business repair 的泛化补齐不同，这里只做"增量补充"：已有规则清单作为禁重列表，
    新规则须通过模糊条件过滤 + 与已有规则的语义去重（阈值 0.55）后才并入。
    """
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return guidelines_payload
    payload = guidelines_payload if isinstance(guidelines_payload, dict) else {}
    existing = [dict(g) for g in (payload.get("agent_guidelines") or []) if isinstance(g, dict)]
    if len(existing) >= target_min:
        return guidelines_payload

    system_tpl = load_mining_prompt("global_guideline_topup_system.txt")
    user_tpl = load_mining_prompt("global_guideline_topup_user.txt")
    if not system_tpl or not user_tpl:
        return guidelines_payload

    nodes = _ensure_list((refined_sop or {}).get("main_sop_nodes"))
    sop_digest = json.dumps(
        [
            {
                "node_id": str(n.get("node_id") or ""),
                "node_name": str(n.get("node_name") or "")[:60],
            }
            for n in nodes
            if isinstance(n, dict)
        ][:15],
        ensure_ascii=False,
    )
    clarifications = json.dumps(clarification_answers_flat or {}, ensure_ascii=False)[:3000]
    business_desc = str(context.get("business_desc") or "")[:1200]
    business_scenario = str(context.get("business_scenario") or "")[:600]

    seen_gids = {str(g.get("guideline_id") or "").strip() for g in existing}
    for round_idx in range(max_rounds):
        need = target_ideal - len(existing)
        if need <= 0:
            break
        existing_digest = json.dumps(
            [
                {
                    "guideline_id": str(g.get("guideline_id") or ""),
                    "condition": str(g.get("condition") or "")[:140],
                }
                for g in existing
            ],
            ensure_ascii=False,
            indent=1,
        )[:7000]
        # 未覆盖规则种子定向补齐：种子 content n-gram 与现有规则 blob 命中率 <0.5 视为未覆盖
        _g_seeds = _routing_map_of(refined_sop or {})["global_rule_seeds"]
        _uncovered_lines: List[str] = []
        if _g_seeds:
            _gl_blob = " ".join(
                " ".join(
                    [
                        str(g.get("condition") or ""),
                        str(g.get("action") or ""),
                        str(g.get("description") or ""),
                    ]
                )
                for g in existing
            )
            _gl_ngrams = text_ngrams(_gl_blob)
            for _s in _g_seeds:
                _s_ng = text_ngrams(_s.get("content") or "")
                if not _s_ng:
                    continue
                _hit = len(_s_ng & _gl_ngrams) / max(1, len(_s_ng))
                if _hit < 0.5:
                    _uncovered_lines.append(f"- [{_s.get('source') or 'input'}] {_s['content']}")
        uncovered_seeds_block = (
            "【未覆盖规则种子（step3 语义路由产出，必须优先逐条补齐为全新 guideline；禁止与已有规则重复）】\n"
            + "\n".join(_uncovered_lines[:15])
            + "\n\n"
            if _uncovered_lines
            else ""
        )
        system = (
            system_tpl.replace("{existing_count}", str(len(existing)))
            .replace("{need_count}", str(need))
            .replace("{language}", primary_language)
        )
        user = (
            user_tpl.replace("{business_desc}", business_desc)
            .replace("{business_scenario}", business_scenario)
            .replace("{sop_digest}", sop_digest)
            .replace("{clarifications}", clarifications)
            .replace("{uncovered_seeds_block}", uncovered_seeds_block)
            .replace("{existing_json}", existing_digest)
            .replace("{need_count}", str(need))
        )
        try:
            response = await llm_agent.call_llm(f"{system}\n\n{user}", context)
        except Exception as e:
            logger.warning("Step3 guideline top-up LLM failed round={}: {}", round_idx, e)
            break
        obj = _extract_json_obj_from_text(str(response or ""))
        raw_new = obj.get("agent_guidelines") or []
        if not isinstance(raw_new, list) or not raw_new:
            logger.warning("Step3 guideline top-up round={}: LLM 未返回有效规则", round_idx)
            break

        added = 0
        for raw in raw_new:
            if not isinstance(raw, dict):
                continue
            cond = str(raw.get("condition") or "").strip()
            act = str(raw.get("action") or "").strip()
            if len(cond) < 8 or len(act) < 6:
                continue
            if is_vague_condition(cond) or _is_machine_guideline_condition(cond):
                continue
            gid = str(raw.get("guideline_id") or "").strip()
            if not gid or gid in seen_gids:
                gid = f"gl_topup_{round_idx + 1}_{added + 1:02d}"
            try:
                prio = int(raw.get("priority"))
            except Exception:
                prio = 8
            composition = str(raw.get("composition_mode") or "FLUID").strip().upper()
            if composition not in {"FLUID", "STRICT", "COMPOSITED"}:
                composition = "FLUID"
            candidate = {
                "guideline_id": gid,
                "scope": "agent_global",
                "condition": cond[:400],
                "action": act[:400],
                "description": str(raw.get("description") or "").strip(),
                "priority": max(1, min(15, prio)),
                "composition_mode": composition,
            }
            candidate = ensure_guideline_description(
                candidate, language=primary_language
            )
            # 与已有规则（含本轮新增）语义重合则丢弃
            if any(guideline_similarity(candidate, g) >= 0.55 for g in existing):
                continue
            seen_gids.add(gid)
            existing.append(candidate)
            added += 1
            if len(existing) >= target_ideal:
                break
        logger.info(
            "Step3 guideline top-up round={} added={} total={} (target={})",
            round_idx,
            added,
            len(existing),
            target_ideal,
        )
        if added == 0:
            break

    payload["agent_guidelines"] = existing
    return payload


def _ensure_global_rule_closed_loop(
    *,
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    canned_payload: Dict[str, Any],
    business_desc: str,
    language: str = "zh-CN",
    guardrail_mode: str = "off",
    observations_enabled: bool = True,
    quality_path: bool = False,
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """Ensure agent-level guideline/observation/canned links are internally valid."""
    gp = dict(guidelines_payload or {})
    op = dict(observations_payload or {})
    cp = dict(canned_payload or {})
    agent_id = str(
        gp.get("agent_id")
        or op.get("agent_id")
        or cp.get("agent_id")
        or "agent_001"
    )
    gp.setdefault("agent_id", agent_id)
    op.setdefault("agent_id", agent_id)
    cp.setdefault("agent_id", agent_id)
    gp.setdefault("remark", "Step3 全局 guidelines")
    op.setdefault("remark", "Step3 全局 observations")
    cp.setdefault("remark", "Step3 全局 canned responses")
    guidelines = [dict(x) for x in _ensure_list(gp.get("agent_guidelines")) if isinstance(x, dict)]
    observations = [dict(x) for x in _ensure_list(op.get("agent_observations")) if isinstance(x, dict)]
    canned = [dict(x) for x in _ensure_list(cp.get("agent_canned_responses")) if isinstance(x, dict)]

    gp["guardrail_mode"] = guardrail_mode
    op["guardrail_mode"] = guardrail_mode
    cp["guardrail_mode"] = guardrail_mode

    if not observations_enabled:
        strip_observation_links_from_guidelines(guidelines)
        gp["agent_guidelines"] = guidelines
        op["agent_observations"] = []
        cp["agent_canned_responses"] = canned
        return gp, op, cp

    obs_ids = {str(x.get("observation_id") or "").strip() for x in observations if str(x.get("observation_id") or "").strip()}
    cr_ids = {str(x.get("canned_response_id") or "").strip() for x in canned if str(x.get("canned_response_id") or "").strip()}
    for g in guidelines:
        gid = str(g.get("guideline_id") or "").strip()
        if not gid:
            continue
        deps = [str(x).strip() for x in _ensure_list(g.get("dependencies") or g.get("bind_observation_ids")) if str(x).strip() in obs_ids]
        if not deps:
            if not deps and not quality_path:
                obs_id = f"{gid}_obs_001"
                observations.append(
                    {
                        "observation_id": obs_id,
                        "condition": str(g.get("condition") or f"触发全局规则 {gid} 的可观测上下文"),
                        "remark": f"由全局 guideline {gid} 自动补齐 observation 依赖。",
                        "bind_guideline_ids": [gid],
                    }
                )
                obs_ids.add(obs_id)
                deps = [obs_id]
        if deps:
            g["dependencies"] = deps
            g["bind_observation_ids"] = deps
        elif quality_path:
            g.pop("dependencies", None)
            g.pop("bind_observation_ids", None)
        else:
            g["dependencies"] = deps
            g["bind_observation_ids"] = deps

        bound_crs = [str(x).strip() for x in _ensure_list(g.get("bind_canned_response_ids")) if str(x).strip() in cr_ids]
        # 不强制创建 canned_response：LLM 关系映射未指定时留空，由 Step7 按需组装
        g["bind_canned_response_ids"] = bound_crs

    guideline_ids = {str(x.get("guideline_id") or "").strip() for x in guidelines if str(x.get("guideline_id") or "").strip()}
    for o in observations:
        binds = [str(x).strip() for x in _ensure_list(o.get("bind_guideline_ids")) if str(x).strip() in guideline_ids]
        if not binds:
            for g in guidelines:
                if str(o.get("observation_id") or "").strip() in _ensure_list(g.get("dependencies")):
                    binds.append(str(g.get("guideline_id")))
                    break
        o["bind_guideline_ids"] = [x for x in binds if x]
    for c in canned:
        binds = [str(x).strip() for x in _ensure_list(c.get("bind_guideline_ids")) if str(x).strip() in guideline_ids]
        if not binds:
            for g in guidelines:
                if str(c.get("canned_response_id") or "").strip() in _ensure_list(g.get("bind_canned_response_ids")):
                    binds.append(str(g.get("guideline_id")))
                    break
        c["bind_guideline_ids"] = [x for x in binds if x]

    gp["agent_guidelines"] = guidelines
    op["agent_observations"] = observations
    cp["agent_canned_responses"] = canned
    return gp, op, cp


def _merge_business_global_packages(
    *,
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    canned_payload: Dict[str, Any],
    business_rules: List[dict],
    business_observations: List[dict],
    business_canned: List[dict],
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    gp = dict(guidelines_payload or {})
    op = dict(observations_payload or {})
    cp = dict(canned_payload or {})
    gl = [dict(x) for x in _ensure_list(gp.get("agent_guidelines")) if isinstance(x, dict)]
    obs = [dict(x) for x in _ensure_list(op.get("agent_observations")) if isinstance(x, dict)]
    cr = [dict(x) for x in _ensure_list(cp.get("agent_canned_responses")) if isinstance(x, dict)]
    for item in business_rules:
        gid = str(item.get("guideline_id") or "")
        if not gid:
            continue
        replaced = False
        for idx, existing in enumerate(gl):
            if str(existing.get("guideline_id") or "") == gid:
                gl[idx] = item
                replaced = True
                break
        if not replaced:
            gl.append(item)
    for item in business_observations:
        oid = str(item.get("observation_id") or "")
        if not oid:
            continue
        replaced = False
        for idx, existing in enumerate(obs):
            if str(existing.get("observation_id") or "") == oid:
                obs[idx] = item
                replaced = True
                break
        if not replaced:
            obs.append(item)
    for item in business_canned:
        cid = str(item.get("canned_response_id") or "")
        if not cid:
            continue
        replaced = False
        for idx, existing in enumerate(cr):
            if str(existing.get("canned_response_id") or "") == cid:
                cr[idx] = item
                replaced = True
                break
        if not replaced:
            cr.append(item)

    gp["agent_guidelines"] = gl
    op["agent_observations"] = obs
    cp["agent_canned_responses"] = cr
    return gp, op, cp


def _derive_step3_agent_id_from_context(context: Dict[str, Any]) -> str:
    """与全局规则包一致的 agent_id 推导（agent_package_name / industry → slug_001）。"""

    def _slug(text: str) -> str:
        import re as _re

        raw = str(text or "").strip().lower()
        raw = _re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", raw)
        raw = _re.sub(r"_+", "_", raw).strip("_")
        return raw or "agent"

    agent_name = str(context.get("agent_package_name") or context.get("industry") or "agent")
    return f"{_slug(agent_name)}_001"


def _normalize_step3_glossary_payload(
    glossary_payload: Any,
    *,
    context: Dict[str, Any],
) -> Dict[str, Any]:
    """写入 step3_glossary_master.json 前归一化：包装数组、补齐 agent_id / remark，满足合规契约。"""
    if isinstance(glossary_payload, list):
        glossary_payload = {"terms": glossary_payload}
    if not isinstance(glossary_payload, dict):
        return {}
    out: Dict[str, Any] = dict(glossary_payload)
    terms = out.get("terms")
    if terms is None:
        out["terms"] = []
    elif not isinstance(terms, list):
        out["terms"] = _ensure_list(terms)
    agent_id = str(out.get("agent_id") or "").strip()
    if not agent_id:
        out["agent_id"] = _derive_step3_agent_id_from_context(context)
    remark = str(out.get("remark") or "").strip()
    primary_language = str(context.get("primary_language") or "zh-CN").strip() or "zh-CN"
    if not remark:
        from ..utils.language_utils import english_safe_business_anchor, is_english_language

        if is_english_language(primary_language):
            anchor = english_safe_business_anchor(
                str(context.get("agent_name") or "").replace("_", " "),
                fallback="insurance outbound telemarketing",
            )
            out["remark"] = f"Glossary for {anchor} (Step3 glossary_master)"
        else:
            scene_label = " / ".join(
                [
                    str(context.get("industry") or "").strip(),
                    str(context.get("industry_desc") or "").strip(),
                    str(context.get("use_case") or "").strip(),
                    str(context.get("use_case_desc") or "").strip(),
                ]
            ).strip(" /")
            out["remark"] = (
                f"{scene_label or str(context.get('business_desc') or '当前业务')} · Step3 全局术语库（glossary_master）"
            )
    return out


def _normalize_global_package_identity(
    *,
    context: Dict[str, Any],
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    canned_payload: Dict[str, Any],
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    agent_id = _derive_step3_agent_id_from_context(context)
    scene_label = " / ".join(
        [
            str(context.get("industry") or "").strip(),
            str(context.get("industry_desc") or "").strip(),
            str(context.get("use_case") or "").strip(),
            str(context.get("use_case_desc") or "").strip(),
        ]
    ).strip(" /")
    remark = f"{scene_label or str(context.get('business_desc') or '当前业务')} Agent 全局规则包"

    gp = dict(guidelines_payload or {})
    op = dict(observations_payload or {})
    cp = dict(canned_payload or {})
    gp["agent_id"] = agent_id
    op["agent_id"] = agent_id
    cp["agent_id"] = agent_id
    gp["remark"] = remark
    op["remark"] = remark
    cp["remark"] = remark
    gp.pop("agent_name", None)
    return gp, op, cp


async def step3_global_guidelines_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 3(v2): generating global guidelines (agent-level)")
    repair_request = (
        context.get("step3_repair_request")
        if isinstance(context.get("step3_repair_request"), dict)
        else {}
    )
    repair_mode = bool(context.get("repair_mode") and repair_request)
    previous_shadow: Dict[str, Any] = {}
    previous_draft: Dict[str, Any] = {}
    step3_repair_audit: Dict[str, Any] = {}
    if repair_mode:
        previous_shadow = context.get("main_journey_shadow") or {}
        previous_draft = (
            previous_shadow.get("main_journey_draft")
            if isinstance(previous_shadow, dict)
            else {}
        ) or {}
        actual_hash = str(
            previous_shadow.get("journey_graph_hash")
            if isinstance(previous_shadow, dict)
            else ""
        ) or journey_graph_hash(previous_draft)
        expected_hash = str(repair_request.get("base_graph_hash") or "")
        if expected_hash and actual_hash != expected_hash:
            raise RuntimeError(
                "Step3 repair baseline hash mismatch: "
                f"expected={expected_hash} actual={actual_hash}"
            )
        logger.info(
            "Step3 repair mode: round={} issues={} allowed_states={} invalidates={}",
            repair_request.get("repair_round"),
            len(repair_request.get("issues") or []),
            repair_request.get("allowed_state_ids") or [],
            repair_request.get("invalidate_downstream") or [],
        )
    mock_mode = bool(context.get("mock_mode", True))
    primary_language = context.get("primary_language", "zh-CN")
    supported_languages = context.get("supported_languages", [primary_language])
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
    final_sop_language_instruction = build_final_sop_language_instruction(primary_language, supported_languages)
    child_pipeline_enabled = is_child_journey_pipeline_enabled(sys_cfg)
    context["child_journey_pipeline_enabled"] = child_pipeline_enabled
    # fast_path 仅由显式 question_confirm_fast_path 或子流程管道关闭触发；
    # 接口3 quality 路径仍会走主 SOP / guideline 的 LLM+DeepResearch，但不规划子 journey。
    fast_path = bool(context.get("question_confirm_fast_path")) or not child_pipeline_enabled
    if is_question_confirm_quality_path(context):
        fast_path = False
    if fast_path:
        logger.info("Step3 fast path enabled: main SOP/global guidelines only; child/edge planning is skipped")
    else:
        logger.info(
            "Step3 full path: global guidelines/glossary generated via LLM+DeepResearch (question_confirm_quality={})",
            is_question_confirm_quality_path(context),
        )

    # 回填 Step1（主 SOP）与 Step2（需求澄清）产物
    output_base_dir = Path(context.get("output_base_dir", Path(context.get("output_dir", "./output")).parent))
    main_sop_dir = output_base_dir / "step1_objective_alignment_main_sop"
    clar_dir = output_base_dir / "step2_requirement_clarification"
    step2_dr_text = ""
    # source 是保真权威；Flat planned skeleton 仅作生成草稿，禁止替代原始 SOP。
    planned_main_sop_markdown = str(
        context.get("planned_main_sop_markdown")
        or context.get("main_sop_markdown")
        or ""
    ).strip()
    main_sop_markdown = str(
        context.get("source_main_sop_markdown")
        or context.get("raw_main_sop_text")
        or context.get("main_sop_markdown")
        or ""
    ).strip()
    clarification_answers_flat: Dict[str, str] = clarification_payload_to_flat_map(
        context.get("clarification_answers")
        if isinstance(context.get("clarification_answers"), dict)
        else {}
    )

    def _merge_step_result(path: Path) -> None:
        if not path.exists():
            return
        try:
            data = repair_json(path.read_text(encoding="utf-8"), return_objects=True)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        context.setdefault("global_objective", data.get("global_objective", ""))
        context.setdefault("core_goal", (data.get("business_objectives") or {}).get("core_goal", ""))
        context.setdefault("main_sop_backbone", data.get("main_sop_backbone", {}))
        context.setdefault("structured_requirements", data.get("structured_requirements", {}))
        context.setdefault("step2_canned_responses", data.get("step2_canned_responses", {}))

    _merge_step_result(main_sop_dir / "result.json")
    _merge_step_result(clar_dir / "result.json")

    # 兜底优先读取不可变 source；旧任务才回退 generation main_sop.md。
    for main_sop_md_path in (
        main_sop_dir / "main_sop.source.md",
        main_sop_dir / "main_sop.md",
    ):
        if main_sop_markdown or not main_sop_md_path.exists():
            continue
        try:
            main_sop_markdown = main_sop_md_path.read_text(encoding="utf-8").strip()
            if main_sop_markdown:
                logger.info(f"Step3 注入 Step1 SOP source: {main_sop_md_path}")
        except Exception as e:
            logger.warning(f"Step3 读取 SOP source 失败: {e}")

    # 兜底读取 Step2 人工澄清答案 json（仅当上下文未注入时）
    answers_path = clar_dir / "step2_clarification_answers.json"
    if (not clarification_answers_flat) and answers_path.exists():
        try:
            answers_payload = repair_json(answers_path.read_text(encoding="utf-8"), return_objects=True)
            clarification_answers_flat = clarification_payload_to_flat_map(answers_payload if isinstance(answers_payload, dict) else {})
            logger.info(
                "Step3 注入 Step2 clarification answers: {} (valid={})",
                answers_path,
                len(clarification_answers_flat),
            )
        except Exception as e:
            logger.warning(f"Step3 解析澄清答案失败: {e}")

    dr_candidates = [
        main_sop_dir / "deep_research_results.md",
        clar_dir / "deep_research_results.md",
    ]
    dr_path = next((p for p in dr_candidates if p.exists()), None)
    if dr_path is not None:
        try:
            step2_dr_text = dr_path.read_text(encoding="utf-8")
        except Exception:
            step2_dr_text = ""

    # Step3 再执行一次 Deep Research（明确满足 Step3 注入要求）
    step3_dr_text = ""
    reuse_step2_dr = bool(sys_cfg.get("step3_reuse_step2_deep_research", True)) if isinstance(sys_cfg, dict) else True
    rework_dr_text = str(context.get("step3_deep_research_results") or "").strip()
    rework_dr_on_topic = bool(
        context.get("rework_counts")
        and rework_dr_text
        and deep_research_matches_business(
            rework_dr_text,
            business_desc=str(context.get("business_desc") or ""),
            business_scenario=str(context.get("business_scenario") or ""),
            industry=str(context.get("industry") or ""),
        )
    )
    step2_dr_on_topic = bool(
        step2_dr_text
        and deep_research_matches_business(
            step2_dr_text,
            business_desc=str(context.get("business_desc") or ""),
            business_scenario=str(context.get("business_scenario") or ""),
            industry=str(context.get("industry") or ""),
        )
    )
    deep_research_tool = (
        orchestrator.get_tool("deep_research")
        if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
        else None
    )
    if repair_mode:
        step3_dr_text = str(
            rework_dr_text
            or context.get("deep_research_results")
            or step2_dr_text
            or ""
        ).strip()
        logger.info("Step3 repair mode skips Deep Research and reuses frozen evidence")
    elif rework_dr_on_topic:
        step3_dr_text = rework_dr_text
        logger.info("Step3 rework reuse previous Deep Research (skip repeated search)")
    elif reuse_step2_dr and step2_dr_on_topic:
        logger.info("Step3 reuse Step2 Deep Research (skip second search)")
    elif deep_research_tool is not None and not fast_path:
        try:
            business_desc_for_query = " ".join((context.get("business_desc", "") or "").split())
            query = (
                "请研究该业务在客服对话流程中，如何基于已确认主SOP与澄清答案设计全局规则与流程约束。"
                f"业务描述={business_desc_for_query}; "
                f"主SOP摘要={main_sop_markdown[:500] if main_sop_markdown else 'N/A'}; "
                f"澄清答案摘要={json.dumps(clarification_answers_flat, ensure_ascii=False)[:500] if clarification_answers_flat else 'N/A'}"
            )
            step3_dr_text = await deep_research_tool.search(
                query,
                audit_output_dir=str(output_base_dir / "step3_global_rules_and_glossary"),
                caller_agent="Step3_GlobalGuidelines",
                query_tag="step3_injected_knowledge",
            )
        except Exception as e:
            logger.warning(f"Step3 Deep Research 调用失败（将使用 Step1/Step2 预取内容）: {e}")

    output_dir = Path(context.get("output_dir", "./output/step3_global_rules_and_glossary"))
    output_dir.mkdir(parents=True, exist_ok=True)
    # 供后续 Step（主 journey 激活 reuse_step3）复用，避免装配阶段二次搜索
    _dr_for_pipeline = str(step3_dr_text or step2_dr_text or context.get("deep_research_results") or "").strip()
    if _dr_for_pipeline:
        try:
            (output_dir / "deep_research_results.md").write_text(_dr_for_pipeline, encoding="utf-8")
        except Exception as e:
            logger.warning(f"Step3 落盘 deep_research_results.md 失败: {e}")
        context["deep_research_results"] = _dr_for_pipeline
        context["step3_deep_research_results"] = _dr_for_pipeline

    legacy_elements_on = generate_tools_glossary_variables_enabled(sys_cfg)
    variables_element_on = generate_variables_enabled(sys_cfg)

    # Glossary 已从接口3产物中下线。仅在兼容开关启用时初始化，避免把
    # GlossaryAgent 借作其它辩论角色并产生无效的术语生成调用。
    await orchestrator.initialize_agent(agent_type="GlobalRulesAgent", agent_name="GlobalRulesAgent")
    if legacy_elements_on:
        await orchestrator.initialize_agent(agent_type="GlossaryAgent", agent_name="GlossaryAgent")
    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="CoordinatorAgent")
    except Exception:
        pass

    agent_ctx = {
        "task_id": str(context.get("task_id") or ""),
        "business_desc": context.get("business_desc", ""),
        "business_scenario": context.get("business_scenario", "") or "",
        "industry": context.get("industry", ""),
        "industry_desc": context.get("industry_desc", ""),
        "use_case": context.get("use_case", ""),
        "use_case_desc": context.get("use_case_desc", ""),
        "structured_requirements": context.get("structured_requirements", {}),
        "step1_structured_requirements": context.get("structured_requirements", {}),
        "core_goal": context.get("core_goal", context.get("business_desc", "")[:200]),
        "industry_label": context.get("industry", "通用"),
        "global_objective": context.get("global_objective", ""),
        "main_sop_backbone": context.get("main_sop_backbone", {}),
        "main_sop_markdown": main_sop_markdown,
        "clarification_answers": clarification_answers_flat,
        "clarification_answers_full": context.get("clarification_answers", {}),
        "mock_mode": context.get("mock_mode", True),
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        # 兼容旧字段：本步骤不再依赖 step3_guidelines/workflow_output_files
        "step3_guidelines": [],
        "workflow_output_files": [],
        "primary_language": primary_language,
        "supported_languages": supported_languages,
        # Step2 已落盘的检索正文：供 GlobalRules 直连 LLM，避免 ReAct 重复工具调用
        "deep_research_results": step3_dr_text or step2_dr_text or context.get("deep_research_results", "") or "",
        "final_sop_language_instruction": final_sop_language_instruction,
    }

    glossary_policy_early = resolve_glossary_policy_cfg(context)
    step3_max_terms_cfg = int(glossary_policy_early.get("step3_max_terms") or 8)

    glossary_ctx = {
        "business_desc": context.get("business_desc", ""),
        "business_scenario": context.get("business_scenario", "") or "",
        "industry": context.get("industry", ""),
        "industry_desc": context.get("industry_desc", ""),
        "use_case": context.get("use_case", ""),
        "use_case_desc": context.get("use_case_desc", ""),
        "step2_atomic_tasks": context.get("atomic_tasks", context.get("step2_atomic_tasks", [])) or [],
        "atomic_tasks": context.get("atomic_tasks", []) or [],
        "step1_structured_requirements": context.get("structured_requirements", {}),
        "structured_requirements": context.get("structured_requirements", {}),
        "core_goal": context.get("core_goal", context.get("business_desc", "")[:200]),
        "industry_label": context.get("industry", "通用"),
        "mock_mode": context.get("mock_mode", True),
        "glossary_name": "master",
        "step3_max_terms": step3_max_terms_cfg,
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        "primary_language": primary_language,
        "supported_languages": supported_languages,
        "deep_research_results": (
            (step3_dr_text if deep_research_matches_business(
                step3_dr_text,
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
                industry=str(context.get("industry") or ""),
            ) else "")
            or (step2_dr_text if deep_research_matches_business(
                step2_dr_text,
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
                industry=str(context.get("industry") or ""),
            ) else "")
            or ""
        ),
        "main_sop_markdown": main_sop_markdown,
        "clarification_answers": clarification_answers_flat,
        "clarification_answers_full": context.get("clarification_answers", {}),
        "final_sop_language_instruction": final_sop_language_instruction,
    }

    # 可选并行：GlobalRulesAgent ‖ GlossaryAgent
    concurrency_cfg = ((context.get("config") or {}).get("concurrency") or getattr(orchestrator, "config", {}).get("system_config", {}).get("concurrency", {}) or {})
    enable_parallel = bool(concurrency_cfg.get("enable_step3_globalrules_glossary_parallel", False))

    business_desc = context.get("business_desc", "")
    guidelines_fallback_used = False
    glossary_fallback_used = False
    result = None
    glossary_result = None
    _previous_guidelines_payload = context.get("agent_guidelines")
    _reuse_previous_global_rules = bool(
        context.get("rework_counts")
        and not legacy_elements_on
        and isinstance(_previous_guidelines_payload, dict)
        and (_previous_guidelines_payload.get("agent_guidelines") or [])
    )
    if fast_path:
        logger.info("Step3 fast path: skip GlobalRulesAgent/GlossaryAgent execution and use deterministic main-only package")
    elif _reuse_previous_global_rules:
        result = {
            "global_rules": json.loads(
                json.dumps(_previous_guidelines_payload, ensure_ascii=False)
            )
        }
        logger.info(
            "Step3 rework reuse previous global rules package: guidelines={}",
            len(_previous_guidelines_payload.get("agent_guidelines") or []),
        )
    elif not legacy_elements_on:
        logger.info("Step3: Glossary disabled; skip GlossaryAgent initialization, execution, debate reuse, and validation")
        try:
            result = await orchestrator.execute_agent(
                agent_name="GlobalRulesAgent",
                task="基于业务描述、主SOP与澄清问答生成全局 Guideline（Parlant 语义），可结合 Deep Research 结果",
                context=agent_ctx,
            )
            glossary_result = None
        except Exception as e:
            logger.warning(f"Step3 GlobalRulesAgent 执行失败: {e}")
            result = None
            glossary_result = None
    else:
        try:
            if enable_parallel:
                logger.info("Step3: running GlobalRulesAgent and GlossaryAgent in parallel (config enabled)")
                result, glossary_result = await asyncio.gather(
                    orchestrator.execute_agent(
                        agent_name="GlobalRulesAgent",
                        task="?????????????????? Guideline?Parlant??????? Deep Research ??",
                        context=agent_ctx,
                    ),
                    orchestrator.execute_agent(
                        agent_name="GlossaryAgent",
                        task="???????????????????Parlant Glossary ??????? Deep Research ??",
                        context=glossary_ctx,
                    ),
                )
            else:
                result = await orchestrator.execute_agent(
                    agent_name="GlobalRulesAgent",
                    task="?????????????????? Guideline?Parlant??????? Deep Research ??",
                    context=agent_ctx,
                )
                glossary_result = await orchestrator.execute_agent(
                    agent_name="GlossaryAgent",
                    task="???????????????????Parlant Glossary ??????? Deep Research ??",
                    context=glossary_ctx,
                )
        except Exception as e:
            logger.warning(f"Step3 Agent????: {e}???fallback??")
            result = None
            glossary_result = None
    global_rules = (result or {}).get("global_rules", {})
    # 兼容：agent 可能直接返回 dict（少一层包装）
    if isinstance(global_rules, dict) and ("agent_guidelines" in global_rules or "agent_id" in global_rules):
        guidelines_payload = global_rules
    else:
        guidelines_payload = result.get("global_rules", global_rules) if isinstance(result, dict) else {}

    llm_retry_agent = orchestrator.agents.get("GlobalRulesAgent") if orchestrator else None
    dr_retry_text = str(agent_ctx.get("deep_research_results") or "")

    if not guidelines_payload or not isinstance(guidelines_payload, dict) or not guidelines_payload.get("agent_guidelines"):
        fail_reason = (
            "GlobalRulesAgent 未返回有效全局规则"
            if not guidelines_payload or not isinstance(guidelines_payload, dict)
            else "GlobalRulesAgent 返回的全局规则缺少 agent_guidelines"
        )
        retried = await _retry_global_rules_via_llm(
            context=context,
            llm_agent=llm_retry_agent,
            business_desc=business_desc,
            business_scenario=str(context.get("business_scenario") or ""),
            language=primary_language,
            failure_reason=fail_reason,
            deep_research_text=dr_retry_text,
        )
        if isinstance(retried, dict) and retried.get("agent_guidelines"):
            guidelines_payload = retried
            logger.info("Step3 global rules recovered via LLM retry")
        else:
            _reject_template_fallback(context, fail_reason)

    # 先修复可自动纠正的模糊 condition，再过滤（避免 ja-JP 等语言在 LLM 产出后被误杀）
    raw_global_guidelines = guidelines_payload.get("agent_guidelines", []) or []
    raw_global_guidelines, early_vague_repair_notes = repair_vague_guideline_conditions(
        raw_global_guidelines,
        policy=guideline_quality_policy,
    )
    if early_vague_repair_notes:
        logger.warning(
            "Step3 全局 guideline 早期修复模糊 condition: count={} samples={}",
            len(early_vague_repair_notes),
            early_vague_repair_notes[:3],
        )
    filtered_global_guidelines, removed_vague_guidelines = filter_vague_guidelines(
        raw_global_guidelines,
        policy=guideline_quality_policy,
    )
    if removed_vague_guidelines:
        logger.warning(
            "Step3过滤模糊condition全局guideline: removed={}",
            len(removed_vague_guidelines),
        )
    if len(filtered_global_guidelines) == 0:
        removed_n = len(removed_vague_guidelines)
        wrong_lang = guidelines_predominantly_wrong_language(
            raw_global_guidelines, primary_language
        )
        fail_reason = "全局 guideline 经质量过滤后为空"
        if wrong_lang:
            fail_reason = f"{fail_reason}（语言与 {primary_language} 不一致）"
            retried_pkg = await _retry_global_rules_via_llm(
                context=context,
                llm_agent=llm_retry_agent,
                business_desc=business_desc,
                business_scenario=str(context.get("business_scenario") or ""),
                language=primary_language,
                failure_reason=fail_reason,
                deep_research_text=dr_retry_text,
            )
            if isinstance(retried_pkg, dict) and retried_pkg.get("agent_guidelines"):
                guidelines_payload = {**guidelines_payload, **retried_pkg}
                raw_global_guidelines = list(retried_pkg.get("agent_guidelines") or [])
                raw_global_guidelines, _ = repair_vague_guideline_conditions(
                    raw_global_guidelines,
                    policy=guideline_quality_policy,
                )
                filtered_global_guidelines, removed_vague_guidelines = filter_vague_guidelines(
                    raw_global_guidelines,
                    policy=guideline_quality_policy,
                )
        if len(filtered_global_guidelines) == 0:
            logger.warning(
                "Step3 全局 guideline 质量过滤后为空(removed={})，继续走 business repair",
                removed_n,
            )
            filtered_global_guidelines = []
    soft_quota_policy = (sys_cfg.get("soft_quota_policy", {}) or {})
    quota_refined_sop = context.get("main_sop_backbone") or {}
    if not isinstance(quota_refined_sop, dict):
        quota_refined_sop = {}
    quota_cfg = _quota_with_confirmed_seed_floor(
        get_quota_config(soft_quota_policy, "global_guidelines"),
        quota_refined_sop,
    )
    if quota_cfg.get("enabled"):
        quota_candidates = list(filtered_global_guidelines)
        filtered_global_guidelines, quota_audit = apply_soft_cap_with_backstop(
            filtered_global_guidelines,
            quota_cfg,
        )
        filtered_global_guidelines, protected_quota_audit = (
            _preserve_confirmed_seed_guidelines(
                filtered_global_guidelines,
                quota_candidates,
                quota_refined_sop,
                soft_cap=int(quota_cfg.get("soft_cap", 0) or 0),
            )
        )
        quota_audit["confirmed_seed_preservation"] = protected_quota_audit
        logger.info("Step3全局guideline软阈值裁剪: {}", quota_audit)
    else:
        # 兼容关闭软配额的场景：仍执行统一硬上限。
        max_guidelines = (guideline_quality_policy or {}).get("max_global_guidelines", 20)
        if len(filtered_global_guidelines) > max_guidelines:
            logger.warning("Step3全局guideline数量={}，已截断为{}", len(filtered_global_guidelines), max_guidelines)
            filtered_global_guidelines = filtered_global_guidelines[:max_guidelines]
    filtered_global_guidelines, composition_audits = normalize_guidelines_composition_modes(
        filtered_global_guidelines
    )
    filtered_global_guidelines, priority_audits = normalize_guidelines_priorities(
        filtered_global_guidelines
    )
    if composition_audits:
        logger.warning(
            "Step3 修正非法 composition_mode: count={} samples={}",
            len(composition_audits),
            composition_audits[:3],
        )
    if priority_audits:
        logger.warning(
            "Step3 修正非法 priority: count={} samples={}",
            len(priority_audits),
            priority_audits[:3],
        )
    guidelines_payload["agent_guidelines"] = filtered_global_guidelines

    if guidelines_fallback_used:
        logger.warning("【FALLBACK】Step3全局规则使用了fallback模板")

    guidelines_file = output_dir / "agent_guidelines.json"

    # Step2 → Step3：可选的全局 canned responses（随全局 guideline 一并输出）
    canned_payload = _extract_agent_canned_payload(
        result=result if isinstance(result, dict) else None,
        context_canned=(context.get("step2_canned_responses") or context.get("canned_responses") or {}),
    )
    canned_file = output_dir / "agent_canned_responses.json"
    # canned 在关系映射后统一落盘，避免与强关系绑定不一致

    # 保留空文件只为兼容仍读取该路径的历史步骤；禁用时不执行术语校验，
    # 也不把预期的空术语库记录成 fallback。
    if not legacy_elements_on:
        glossary_payload = {"terms": []}
    else:
        glossary_raw = (glossary_result or {}).get(
            "glossary_terms", (glossary_result or {}).get("glossary", {})
        )
        if isinstance(glossary_raw, list):
            glossary_payload = {"terms": glossary_raw}
        elif isinstance(glossary_raw, dict):
            glossary_payload = glossary_raw
        else:
            glossary_payload = {}

        if not glossary_payload or not glossary_payload.get("terms"):
            logger.warning(
                "GlossaryAgent 未返回有效术语库，使用空术语库继续（不中断 question-confirm）"
            )
            glossary_payload = {"terms": []}
            glossary_fallback_used = True

        glossary_payload = _normalize_step3_glossary_payload(glossary_payload, context=context)
        if not glossary_terms_match_business(
            glossary_payload,
            business_desc=business_desc,
            business_scenario=str(context.get("business_scenario") or ""),
            industry=str(context.get("industry") or ""),
        ):
            logger.warning("【DOMAIN_GUARD】Step3 术语表与业务域可能不一致，仅打标不替换模板")
            glossary_payload = coerce_glossary_for_business(
                glossary_payload,
                business_desc=business_desc,
                business_scenario=str(context.get("business_scenario") or ""),
                industry=str(context.get("industry") or ""),
                use_case=str(context.get("use_case") or ""),
                agent_id=_derive_step3_agent_id_from_context(context),
                language=primary_language,
            )

        glossary_policy = resolve_glossary_policy_cfg(context)
        step3_max_terms = int(glossary_policy.get("step3_max_terms") or 0)
        if step3_max_terms > 0:
            terms = _ensure_list((glossary_payload or {}).get("terms"))
            if len(terms) > step3_max_terms:
                glossary_payload["terms"] = terms[:step3_max_terms]
                logger.info(
                    "Step3 glossary trimmed to {} terms (glossary.step3_max_terms)",
                    step3_max_terms,
                )

        if glossary_fallback_used:
            logger.warning("【FALLBACK】Step3术语库使用了fallback模板")

        from ..utils.language_utils import sanitize_glossary_payload_for_primary

        glossary_payload = sanitize_glossary_payload_for_primary(
            glossary_payload, primary_language
        )

    glossary_master_file = output_dir / "step3_glossary_master.json"
    glossary_master_file.write_text(json.dumps(glossary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    generate_agent_obs = generate_agent_observations_enabled(sys_cfg)

    # 生成全局 observation（用于建立规则依赖关系）
    observations_payload = None
    observations_fallback_used = False

    if not generate_agent_obs:
        logger.info("parlant_output.generate_agent_observations=false，跳过全局 observation 规划")
        observations_payload = {
            "agent_id": _derive_step3_agent_id_from_context(context),
            "remark": "全局 observation 已关闭（parlant_output.generate_agent_observations=false）",
            "agent_observations": [],
        }
        if isinstance(guidelines_payload, dict):
            guidelines_payload.pop("agent_observations", None)
            strip_observation_links_from_guidelines(
                guidelines_payload.get("agent_guidelines"),
            )
    else:
        # 尝试从 agent 结果中提取 observations（模型常输出 agent_observations 为**数组**，须包装为落盘对象）
        if result and isinstance(result, dict):
            gr = result.get("global_rules") or {}
            raw_obs = gr.get("agent_observations")
            if raw_obs is None:
                raw_obs = result.get("agent_observations")
            if isinstance(raw_obs, list) and len(raw_obs) > 0:
                observations_payload = {
                    "agent_id": gr.get("agent_id", "agent_001"),
                    "remark": gr.get("remark", "全局观测，用于规则依赖"),
                    "agent_observations": raw_obs,
                }
            elif isinstance(raw_obs, dict) and raw_obs.get("agent_observations"):
                observations_payload = raw_obs

        # 如果 agent 没有生成 observations，使用 fallback（质量路径由 closed-loop / business repair 补齐）
        if not observations_payload or not isinstance(observations_payload, dict):
            logger.warning("Step3全局observation为空，交由 context_signal_catalog / business repair 补齐")
            observations_payload = {
                "agent_id": _derive_step3_agent_id_from_context(context),
                "remark": "全局 observation 待 LLM 门控目录或业务修复补齐",
                "agent_observations": [],
            }

        if observations_fallback_used:
            logger.warning("【FALLBACK】Step3全局observation使用了fallback模板")

    observations_file = output_dir / "agent_observations.json"
    # observations 在关系映射后统一落盘（dependencies 一对一强关系）

    # 辩论延后到拓扑模式判定之后：锁定拓扑不空跑 4 次 LLM。
    debate_file = output_dir / "step3_sop_debate.json"
    debate_payload: Dict[str, Any] = empty_debate_payload(mode="pending")

    # 生成 Step3 重生成 SOP（Parlant 主SOP骨架格式）
    refined_sop_seed = context.get("main_sop_backbone") or {}
    if not isinstance(refined_sop_seed, dict):
        refined_sop_seed = {}
    refined_sop = dict(refined_sop_seed)  # 先使用 seed 作为默认值；若LLM成功则覆盖
    sop_generation_succeeded = False
    expected_main_node_count = len((refined_sop_seed.get("main_sop_nodes") or []) if isinstance(refined_sop_seed, dict) else [])
    refined_sop_file = output_dir / "step3_refined_main_sop.json"
    refined_sop_md_file = output_dir / "step3_refined_main_sop.md"
    # 有格式层级：拓扑用确定性构图，不交给 Step3 LLM 改边（避免伪终态吸边）
    from ..utils.main_sop_hierarchy_graph import (
        apply_deterministic_hierarchy_transitions,
        is_hierarchical_main_sop,
    )
    from ..utils.business_text_utils import apply_short_node_names_preserving_semantics

    _seed_nodes_hier = [
        n for n in (refined_sop_seed.get("main_sop_nodes") or []) if isinstance(n, dict)
    ]
    _authoritative_structure_mode = str(
        context.get("main_sop_source_mode") or "auto"
    ).strip().lower()
    _inline_flow_topology_mode = str(
        context.get("main_sop_parse_mode") or ""
    ).strip().lower() == "inline_flow" or any(
        str(node.get("hierarchy_kind") or "").strip().lower().startswith(
            "inline_flow"
        )
        for node in _seed_nodes_hier
    )
    # inline_flow 虽然带展示树层级字段，但执行图允许交叉边，不能再走普通树形构图器。
    _hierarchy_topology_mode = (not _inline_flow_topology_mode) and is_hierarchical_main_sop(
        _seed_nodes_hier,
        structure_mode=_authoritative_structure_mode,
    )
    from ..utils.sop_flat_stage_compiler import has_flat_topology_lock

    _named_flat_lock = (
        (not _inline_flow_topology_mode)
        and (not _hierarchy_topology_mode)
        and has_flat_topology_lock(_seed_nodes_hier)
    )
    context["main_sop_hierarchy_mode"] = bool(_hierarchy_topology_mode)
    context["main_sop_inline_flow_mode"] = bool(_inline_flow_topology_mode)
    context["main_sop_named_flat_lock"] = bool(_named_flat_lock)
    _previous_refined_for_repair = context.get("refined_main_sop")
    _reuse_repair_refined = bool(
        repair_mode
        and isinstance(_previous_refined_for_repair, dict)
        and (_previous_refined_for_repair.get("main_sop_nodes") or [])
    )
    if _reuse_repair_refined:
        import copy as _copy

        refined_sop = _copy.deepcopy(_previous_refined_for_repair)
        sop_generation_succeeded = True
        logger.info(
            "Step3 repair mode reuses frozen refined_main_sop nodes={}",
            len(refined_sop.get("main_sop_nodes") or []),
        )
    if _inline_flow_topology_mode and not _reuse_repair_refined:
        import copy as _copy

        _prev_refined = context.get("refined_main_sop")
        _is_rework = bool(context.get("rework_counts"))
        if (
            _is_rework
            and isinstance(_prev_refined, dict)
            and (_prev_refined.get("main_sop_nodes") or [])
        ):
            refined_sop = _copy.deepcopy(_prev_refined)
            logger.info(
                "Step3 inline_flow rework: reuse previous refined_main_sop nodes={}",
                len(refined_sop.get("main_sop_nodes") or []),
            )
        else:
            refined_sop = _copy.deepcopy(refined_sop_seed)
            logger.info(
                "Step3 inline_flow topology mode: keep source units and transitions, nodes={}",
                len(refined_sop.get("main_sop_nodes") or []),
            )
        sop_generation_succeeded = True
    if _hierarchy_topology_mode and not _reuse_repair_refined:
        import copy as _copy

        refined_sop = _copy.deepcopy(refined_sop_seed)
        refined_sop["main_sop_nodes"] = apply_short_node_names_preserving_semantics(
            [dict(n) for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)],
            keep_section_path_prefix=False,
        )
        refined_sop = apply_deterministic_hierarchy_transitions(
            refined_sop,
            structure_mode=_authoritative_structure_mode,
        )
        sop_generation_succeeded = True
        logger.info(
            "Step3 hierarchy topology mode: skip LLM graph planning, nodes={}",
            len(refined_sop.get("main_sop_nodes") or []),
        )
    if _named_flat_lock and not _reuse_repair_refined:
        import copy as _copy

        refined_sop = _copy.deepcopy(refined_sop_seed)
        refined_sop["main_sop_nodes"] = apply_short_node_names_preserving_semantics(
            [dict(n) for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)],
            keep_section_path_prefix=False,
        )
        from ..utils.sop_flat_stage_compiler import attach_named_flat_negative_exits

        refined_sop["main_sop_nodes"] = attach_named_flat_negative_exits(
            [dict(n) for n in (refined_sop.get("main_sop_nodes") or []) if isinstance(n, dict)]
        )
        from ..utils.journey_exit_polarity import repair_exclusive_exits_and_continue_edges

        refined_sop, _exit_notes = repair_exclusive_exits_and_continue_edges(
            refined_sop, allow_sequential_continue=True
        )
        if _exit_notes:
            logger.info("Step3 named_flat exclusive-exit repair: {}", _exit_notes[:12])
        sop_generation_succeeded = True
        logger.info(
            "Step3 named_flat lock: keep explicit stages, skip LLM graph rewrite, nodes={}",
            len(refined_sop.get("main_sop_nodes") or []),
        )

    debate_run_mode = resolve_step3_debate_run_mode(
        sys_cfg,
        inline_flow=bool(_inline_flow_topology_mode),
        hierarchy=bool(_hierarchy_topology_mode),
        named_flat=bool(_named_flat_lock),
    )
    debate_cfg = (sys_cfg.get("step3_sop_debate") or {}) if isinstance(sys_cfg, dict) else {}
    debate_consume = str(debate_cfg.get("consume") or "enforce").strip().lower() != "skip"
    if mock_mode or fast_path:
        debate_payload = empty_debate_payload(mode="off", reason="mock_or_fast_path")
    elif debate_run_mode == "off":
        _skip_reason = (
            "locked_topology_inline_flow"
            if _inline_flow_topology_mode
            else (
                "locked_topology_hierarchy"
                if _hierarchy_topology_mode
                else ("locked_topology_named_flat" if _named_flat_lock else "disabled")
            )
        )
        debate_payload = empty_debate_payload(mode="off", reason=_skip_reason)
        logger.info("Step3 sop debate skipped: {} (quality checklist merged into enrich)", _skip_reason)
    else:
        try:
            _debate_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get(
                "CoordinatorAgent"
            )
            _coord_agent = orchestrator.agents.get("CoordinatorAgent") or _debate_agent
            if debate_run_mode == "legacy_four" and _debate_agent and _coord_agent:
                debate_payload = await _run_legacy_four_sop_debate(
                    global_agent=_debate_agent,
                    coordinator_agent=_coord_agent,
                    agent_ctx=agent_ctx,
                    business_desc=str(context.get("business_desc") or ""),
                    scenario_block=scenario_block_markdown(context.get("business_scenario") or ""),
                    main_sop_markdown=str(main_sop_markdown or ""),
                    clarification_json=json.dumps(clarification_answers_flat, ensure_ascii=False),
                    deep_research_text=str(step3_dr_text or step2_dr_text or ""),
                    locked_topology=bool(_inline_flow_topology_mode or _hierarchy_topology_mode),
                )
            elif _debate_agent:
                _debate_prompt = build_flat_debate_single_pass_prompt(
                    business_desc=str(context.get("business_desc") or ""),
                    scenario_block=scenario_block_markdown(context.get("business_scenario") or ""),
                    main_sop_markdown=str(main_sop_markdown or ""),
                    planned_skeleton=str(planned_main_sop_markdown or ""),
                    clarification_json=json.dumps(clarification_answers_flat, ensure_ascii=False),
                    rework_issues=extract_rework_graph_issues(context),
                )
                _debate_text = await _debate_agent.call_llm(_debate_prompt, agent_ctx)
                debate_payload = normalize_flat_debate_payload(
                    _extract_json_obj_from_text(str(_debate_text or "")),
                    mode="single_pass",
                )
            else:
                debate_payload = empty_debate_payload(mode="off", reason="no_agent")
            logger.info(
                "Step3 sop debate mode={} llm_calls={} patches={}",
                debate_payload.get("mode"),
                debate_payload.get("llm_calls"),
                len(debate_payload.get("patches") or []),
            )
        except Exception as e:
            logger.warning(f"Step3 主SOP辩论失败，将回退到直接生成: {e}")
            debate_payload = empty_debate_payload(mode=debate_run_mode, reason=f"error:{e}")
    debate_file.write_text(json.dumps(debate_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    context["step3_sop_debate"] = {
        "mode": debate_payload.get("mode"),
        "reason": debate_payload.get("reason"),
        "llm_calls": int(debate_payload.get("llm_calls") or 0),
        "patches": len(debate_payload.get("patches") or []),
        "consumed": bool(debate_consume and debate_payload.get("patches")),
    }

    try:
        global_agent = orchestrator.agents.get("GlobalRulesAgent")
        # 有格式与 inline_flow：拓扑已锁定 → 轻量 LLM 仅增强
        # trigger/instruction/话术/已有边 condition，禁止重画执行图。
        if (
            (_hierarchy_topology_mode or _inline_flow_topology_mode or _named_flat_lock)
            and global_agent
            and not mock_mode
            and not fast_path
            and not repair_mode
        ):
            try:
                from ..utils.hierarchy_semantics_enrich import enrich_hierarchy_semantics_via_llm

                _quality_feedback = json.dumps(
                    {
                        "rework_issues": extract_rework_graph_issues(context),
                        "preflight": _step3_state_machine_preflight(
                            refined_sop.get("main_sop_nodes") or []
                        ),
                    },
                    ensure_ascii=False,
                )
                _graph_completion_cfg = (
                    (sys_cfg.get("step3_graph_completion") or {}) if isinstance(sys_cfg, dict) else {}
                )
                _graph_completion_on = bool(_graph_completion_cfg.get("enabled", True))
                _g_will_run = _graph_completion_on and not (
                    _inline_flow_topology_mode and bool(_graph_completion_cfg.get("skip_inline_flow", True))
                )
                refined_sop, _enrich_meta = await enrich_hierarchy_semantics_via_llm(
                    refined_sop,
                    agent=global_agent,
                    sop_text=str(main_sop_markdown or ""),
                    business_desc=str(context.get("business_desc") or ""),
                    business_scenario=str(context.get("business_scenario") or ""),
                    clarification_answers=clarification_answers_flat,
                    context=agent_ctx,
                    quality_feedback=_quality_feedback,
                    update_conditions=not _g_will_run,
                    primary_language=primary_language,
                )
                # 普通 hierarchy 重放树拓扑；inline_flow 的增强器只允许修改已有边 condition，
                # target 集合由 payload 校验锁定，交叉边必须保留。
                # 图补全（G1）会在骨架定稿后跑，此处不再重放以免冲掉 enrich 条件。
                if _hierarchy_topology_mode and not _g_will_run:
                    refined_sop = apply_deterministic_hierarchy_transitions(
                        refined_sop,
                        structure_mode=_authoritative_structure_mode,
                    )
                context[
                    "inline_flow_semantics_enrich"
                    if _inline_flow_topology_mode
                    else "hierarchy_semantics_enrich"
                ] = _enrich_meta
                logger.info(
                    "Step3 locked-topology semantics enrich: {}",
                    json.dumps(
                        {k: _enrich_meta.get(k) for k in ("applied", "skipped", "reason", "nodes_enriched", "triggers")},
                        ensure_ascii=False,
                    ),
                )
                if _inline_flow_topology_mode:
                    from ..utils.step3_journey_graph_repair import (
                        repair_locked_journey_graph_via_llm,
                    )

                    _graph_audit = _step3_state_machine_preflight(
                        refined_sop.get("main_sop_nodes") or []
                    )
                    refined_sop["_computed_state_machine_audit"] = _graph_audit
                    if not _graph_audit.get("passed"):
                        refined_sop, _repair_meta = await repair_locked_journey_graph_via_llm(
                            refined_sop,
                            agent=global_agent,
                            sop_text=str(main_sop_markdown or ""),
                            graph_audit=_graph_audit,
                            rework_issues=extract_rework_graph_issues(context),
                            context=agent_ctx,
                        )
                        context["step3_journey_graph_repair"] = _repair_meta
                        refined_sop["_computed_state_machine_audit"] = (
                            _step3_state_machine_preflight(
                                refined_sop.get("main_sop_nodes") or []
                            )
                        )
                        logger.info(
                            "Step3 inline_flow graph repair: {}",
                            json.dumps(
                                {
                                    k: _repair_meta.get(k)
                                    for k in ("applied", "reason", "added")
                                },
                                ensure_ascii=False,
                            ),
                        )
            except Exception as _enrich_exc:
                logger.warning(
                    "Step3 hierarchy semantics enrich failed, keep topology-only: {}",
                    _enrich_exc,
                )
        if (
            global_agent
            and not mock_mode
            and not fast_path
            and not _hierarchy_topology_mode
            and not _inline_flow_topology_mode
            and not _named_flat_lock
        ):
            _ref_m = re.search(
                r"^\s*#\s*refer[ea]nce\s*file\b[^\n]*\n(?P<ref>[\s\S]+)$",
                main_sop_markdown or "",
                re.IGNORECASE | re.MULTILINE,
            )
            sop_reference_text = ((_ref_m.group("ref").strip() if _ref_m else "") or "")[:1500]
            business_context_block = (
                f"【业务描述】\n{str(context.get('business_desc') or '')[:800]}\n\n"
                f"【业务场景】\n行业={context.get('industry', '')}（{context.get('industry_desc', '')}）；"
                f"用例={context.get('use_case', '')}（{context.get('use_case_desc', '')}）\n"
                f"{scenario_block_markdown(context.get('business_scenario', '') or '')}\n\n"
            )
            reference_block = (
                f"【流程核心约束（Referance file 原文，必须遵守）】\n{sop_reference_text}\n\n"
                if sop_reference_text
                else ""
            )
            # 辩论补丁强制注入（忠实度治理）：只应用可执行 patches / 禁令 / 全局约束。
            debate_block = (
                build_consumed_debate_block(debate_payload)
                if debate_consume
                else ""
            )
            _rework_issues = extract_rework_graph_issues(context)
            rework_block = (
                "【上一轮 Step8/Step9 图缺陷（必须修到状态机 passed；优先补边而不是删节点）】\n"
                + json.dumps(_rework_issues, ensure_ascii=False)
                + "\n\n"
                if _rework_issues
                else ""
            )
            _requirement_manifest = (
                context.get("sop_requirement_manifest")
                if isinstance(context.get("sop_requirement_manifest"), dict)
                else {}
            )
            if not _requirement_manifest:
                _manifest_path = main_sop_dir / "sop_requirement_manifest.json"
                if _manifest_path.exists():
                    try:
                        _loaded_manifest = repair_json(
                            _manifest_path.read_text(encoding="utf-8"),
                            return_objects=True,
                        )
                        if isinstance(_loaded_manifest, dict):
                            _requirement_manifest = _loaded_manifest
                    except Exception:
                        _requirement_manifest = {}
            _hard_requirements = [
                item
                for item in (_requirement_manifest.get("requirements") or [])
                if isinstance(item, dict) and item.get("enforcement") == "block"
            ][:80]
            requirement_contract_block = (
                "【原始 SOP 高置信度需求契约（逐条必须满足，source_ref 仅供回溯）】\n"
                + json.dumps(_hard_requirements, ensure_ascii=False)
                + "\n\n"
                if _hard_requirements
                else ""
            )
            planned_skeleton_block = ""
            if (
                planned_main_sop_markdown
                and planned_main_sop_markdown.strip() != main_sop_markdown.strip()
            ):
                planned_skeleton_block = (
                    "【Flat 规划骨架草稿（非权威；与原始 SOP/需求契约冲突或漏项时必须修正）】\n"
                    f"{planned_main_sop_markdown}\n\n"
                )
            # Flat-only：强制注入截断后的原始 SOP；planned markdown 仅草稿，分流以原文为准。
            # Hierarchy 路径不进入本分支（上方 `_hierarchy_topology_mode` 已短路）。
            _raw_sop_for_flat = str(
                context.get("raw_main_sop_text")
                or context.get("source_main_sop_markdown")
                or main_sop_markdown
                or ""
            ).strip()
            _raw_sop_cap = 6000
            _raw_sop_truncated = _raw_sop_for_flat[:_raw_sop_cap]
            if len(_raw_sop_for_flat) > _raw_sop_cap:
                _raw_sop_truncated += "\n…(原文已截断，未展示部分仍须按业务完整性覆盖)…"
            flat_raw_authority_block = (
                "【Flat 原始 SOP 权威正文（最高优先级；planned 骨架仅为草稿）】\n"
                "分流条件、并列排查路径、终结方式必须以本段原文为准；"
                "若 planned 草稿与原文冲突或漏项，必须按原文修正，禁止用历史行业模板替代。\n"
                f"{_raw_sop_truncated}\n\n"
                if _raw_sop_truncated
                else ""
            )
            sop_prompt = render_mining_prompt(
                "journey/flat_plan_prompt.txt",
                instruction_max_chars=_INSTRUCTION_MAX_CHARS,
                final_sop_language_instruction=final_sop_language_instruction,
                business_context_block=business_context_block,
                reference_block=reference_block,
                requirement_contract_block=requirement_contract_block,
                flat_raw_authority_block=flat_raw_authority_block,
                main_sop_markdown=main_sop_markdown,
                planned_skeleton_block=planned_skeleton_block,
                clarification_json=json.dumps(clarification_answers_flat, ensure_ascii=False),
                rework_block=rework_block,
                debate_block=debate_block,
            )
            sop_text = await global_agent.call_llm(sop_prompt, agent_ctx)
            sop_obj = repair_json(str(sop_text or "").strip(), return_objects=True)
            if isinstance(sop_obj, dict) and isinstance(sop_obj.get("main_sop_nodes"), list):
                _fid_audit = _audit_refined_sop_source_evidence(sop_obj, main_sop_markdown)
                _fid_total = int(_fid_audit.get("total") or 0)
                _fid_valid = int(_fid_audit.get("valid") or 0)
                _fid_ratio = (_fid_valid / _fid_total) if _fid_total else 0.0
                sop_obj["_fidelity_audit"] = _fid_audit
                if _fid_total > 0 and _fid_ratio >= _SOURCE_EVIDENCE_MIN_VALID_RATIO:
                    refined_sop = sop_obj
                    sop_generation_succeeded = True
                    # P3 结构完整性守卫：阶段锚点覆盖不足或 fixed_scripts 缺失时，带缺陷反馈定向重试一次
                    _anchor_context = _branch_anchor_context(context)
                    _anchors = _extract_sop_stage_anchors(
                        main_sop_markdown,
                        context_text=_anchor_context,
                    )
                    _min_nodes = max(3, (4 * len(_anchors) + 4) // 5) if _anchors else 0  # ≥80% 锚点独立成节点
                    _nodes_now = refined_sop.get("main_sop_nodes") or []
                    _graph_audit = _step3_state_machine_preflight(_nodes_now)
                    refined_sop["_computed_state_machine_audit"] = _graph_audit
                    _sem_now = refined_sop.get("sop_semantic_map") or {}
                    _anchor_short = bool(_anchors) and len(_nodes_now) < _min_nodes
                    _scripts_missing = not _sem_fixed_scripts_by_node(_sem_now)
                    _routing_now = _routing_map_of(refined_sop)
                    _rule_seeds_missing = not (
                        _routing_now["global_rule_seeds"] or _routing_now["journey_rule_seeds"]
                    )
                    _triggers_missing = not _routing_now["journey_triggers"]
                    _instr_short = [
                        n
                        for n in _nodes_now
                        if isinstance(n, dict)
                        and (
                            len(str(n.get("instruction") or "").strip()) < 20
                            or looks_truncated_sentence(str(n.get("instruction") or ""))
                        )
                    ]
                    # §24 R2-F4：僵尸节点/来源注释泄漏检测（规划层结构问题，带缺陷反馈重试）
                    _meta_nodes = [
                        n
                        for n in _nodes_now
                        if isinstance(n, dict)
                        and (
                            META_ZOMBIE_INSTRUCTION_RE.search(str(n.get("instruction") or ""))
                            or META_SOURCE_ANNOTATION_RE.search(str(n.get("instruction") or ""))
                        )
                    ]
                    _valid_ids_p3 = {
                        str(n.get("node_id") or "").strip()
                        for n in _nodes_now
                        if isinstance(n, dict) and str(n.get("node_id") or "").strip()
                    }
                    from ..utils.business_text_utils import normalize_planned_transitions as _npt_p3

                    _nodes_missing_tr = [
                        n
                        for i, n in enumerate(_nodes_now)
                        if isinstance(n, dict)
                        and i < len(_nodes_now) - 1
                        and not _npt_p3(
                            n.get("transitions"),
                            valid_ids=_valid_ids_p3,
                            self_id=str(n.get("node_id") or "").strip(),
                        )
                    ]
                    _instr_overlong = _collect_overlong_instruction_nodes(
                        [n for n in _nodes_now if isinstance(n, dict)]
                    )
                    _generic_cond_nodes = _collect_generic_transition_nodes(
                        [n for n in _nodes_now if isinstance(n, dict)]
                    )
                    _missing_branch = _missing_independent_branch_anchors(
                        main_sop_markdown,
                        [n for n in _nodes_now if isinstance(n, dict)],
                        context_text=_anchor_context,
                    )
                    # Regenerating the full skeleton is the most expensive repair and can
                    # discard a source-grounded node set. Reserve it for missing topology;
                    # later passes repair wording, routing seeds and individual edges.
                    _needs_full_skeleton_retry = bool(
                        _anchor_short or _missing_branch
                    )
                    if _needs_full_skeleton_retry:
                        _defects: List[str] = []
                        if _anchor_short:
                            _defects.append(
                                f"节点过度合并：SOP 明示阶段锚点共{len(_anchors)}个"
                                f"{json.dumps(_anchors, ensure_ascii=False)}，上轮仅输出{len(_nodes_now)}个节点；"
                                "合并策略=默认可拆、慎合并、禁删独立分流："
                                "每个锚点命名阶段（含短标签/标题）必须各自独立成节点，允许再细分，禁止并入相邻节点"
                            )
                        if _missing_branch:
                            _defects.append(
                                "独立分流阶段缺失："
                                f"{json.dumps(_missing_branch, ensure_ascii=False)}；"
                                "SOP 正文已描述这些独立分流，必须各自成为独立节点（含可观测 transitions），"
                                "禁止并入「收集画像/校验渠道」等邻节点后只在 instruction 中一笔带过"
                            )
                        if _scripts_missing:
                            _defects.append(
                                "sop_semantic_map.fixed_scripts 缺失或为空：必须穷尽 SOP 全部带引号话术、"
                                "专有名称与变量标记逐项输出（每项含 quote 与归属 node_id），instruction_points 同样不得为空"
                            )
                        if _instr_short:
                            _names = "、".join(
                                str(n.get("node_id") or n.get("node_name") or "?")
                                for n in _instr_short[:6]
                            )
                            _defects.append(
                                f"instruction 过短/疑似截断：以下节点 instruction 少于20字或为半句截断（{_names}）；"
                                "每个节点 instruction 必须是完整句（主谓宾齐全、句号收尾、不少于20字），"
                                "只写坐席动作要点（instruction_points），细则进 node_key_info；"
                                "禁止截断短句与悬空枚举"
                            )
                        if _instr_overlong:
                            _onames = "、".join(
                                str(n.get("node_id") or n.get("node_name") or "?")
                                for n in _instr_overlong[:6]
                            )
                            _defects.append(
                                f"instruction 过长：以下节点（{_onames}）非原文话术部分超过 {_INSTRUCTION_MAX_CHARS} 字；"
                                "请压缩坐席动作说明，保留原文固定话术；把红线清单/字段列表/分流规则移到 "
                                "node_key_info 或 branch_conditions，禁止把政策全文堆进 instruction"
                            )
                        if _generic_cond_nodes:
                            _cnames = "、".join(
                                str(n.get("node_id") or n.get("node_name") or "?")
                                for n in _generic_cond_nodes[:6]
                            )
                            _defects.append(
                                f"transitions.condition 空泛：以下节点（{_cnames}）存在「安全收尾/渠道合规/已完成」等黑盒条件；"
                                "必须改写为可观测信号（客户选择/自报事实/字段状态/系统检索结果），"
                                "例如「客户明确选择原文中的分流条件 A」而非「渠道不合规」"
                            )
                        if _meta_nodes:
                            _mnames = "、".join(
                                str(n.get("node_id") or n.get("node_name") or "?")
                                for n in _meta_nodes[:6]
                            )
                            _defects.append(
                                f"僵尸节点/来源注释泄漏：以下节点（{_mnames}）的 instruction 含"
                                "“节点已被取消”式僵尸自述或“（澄清要点：…）”“根据多Agent辩论结论”式来源注释；"
                                "若某节点冗余必须直接从 main_sop_nodes 中删除该节点并把上下游 transitions 改接到相邻节点，"
                                "禁止保留自述取消的幽灵节点；instruction 只写坐席动作本身，"
                                "澄清答案/辩论结论的吸收是自然融入动作描述或路由为规则种子，禁止写来源标签"
                            )
                        if _rule_seeds_missing:
                            _defects.append(
                                "semantic_routing_map 规则种子缺失：global_rule_seeds 与 journey_rule_seeds 不得同时为空；"
                                "必须把澄清答案/行业描述/SOP 全局性约束中的规则信息按唯一主桶原则路由为种子（全局=跨节点通用、journey=节点级含 target_node_id，界限清晰不重复）"
                            )
                        if _triggers_missing:
                            _defects.append(
                                "semantic_routing_map.journey_triggers 缺失：必须基于 useCase/useCaseDesc/业务场景/SOP 首段目的句输出至少 1 条主 Journey 触发条件语义（含 content、source、evidence）"
                            )
                        if _nodes_missing_tr:
                            _tnames = "、".join(
                                str(n.get("node_id") or n.get("node_name") or "?")
                                for n in _nodes_missing_tr[:8]
                            )
                            _defects.append(
                                f"transitions 规划缺失（硬性）：以下非终态节点（{_tnames}）未输出 transitions；"
                                "必须 100% 覆盖每个非终态节点的出边："
                                "（1）分流节点：把 branch_conditions 逐条落成 transitions；"
                                "（2）叶子/收口节点：显式连到终态/礼貌收尾，condition 写完成语义；"
                                "禁止同级兄弟顺序串接；禁止空泛「同意继续进入下一阶段」；"
                                "禁止只写在 exit_condition 或 semantic_map 而不写入节点 transitions"
                            )
                        if not _graph_audit.get("passed"):
                            _defects.append(
                                "状态机连通性预检失败："
                                f"{json.dumps(_graph_audit, ensure_ascii=False)}；"
                                "必须按 main_sop_nodes 实际图修复全部缺陷：唯一入口、所有节点100%可达、"
                                "非终态有出边、终态无出边、目标存在且 condition 非空。"
                                "不得只修改 state_machine_audit 的自报结果"
                            )
                        _retry_prompt = (
                            sop_prompt
                            + "\n【上轮输出缺陷（必须全部修正后重新输出完整 JSON）】\n"
                            + "\n".join(f"{i + 1}) {d}" for i, d in enumerate(_defects))
                            + "\n"
                        )
                        try:
                            _retry_text = await global_agent.call_llm(_retry_prompt, agent_ctx)
                            _retry_obj = repair_json(str(_retry_text or "").strip(), return_objects=True)
                        except Exception as _re:
                            _retry_obj = None
                            logger.warning("Step3 结构完整性重试 LLM 调用失败: {}", _re)
                        if isinstance(_retry_obj, dict) and isinstance(_retry_obj.get("main_sop_nodes"), list):
                            _r_audit = _audit_refined_sop_source_evidence(_retry_obj, main_sop_markdown)
                            _r_total = int(_r_audit.get("total") or 0)
                            _r_valid = int(_r_audit.get("valid") or 0)
                            _r_ratio = (_r_valid / _r_total) if _r_total else 0.0
                            _r_nodes = _retry_obj.get("main_sop_nodes") or []
                            _r_graph_audit = _step3_state_machine_preflight(_r_nodes)
                            _r_sem = _retry_obj.get("sop_semantic_map") or {}
                            _r_instr_short = sum(
                                1
                                for n in _r_nodes
                                if isinstance(n, dict)
                                and (
                                    len(str(n.get("instruction") or "").strip()) < 20
                                    or looks_truncated_sentence(str(n.get("instruction") or ""))
                                )
                            )
                            _r_instr_overlong = len(
                                _collect_overlong_instruction_nodes(
                                    [n for n in _r_nodes if isinstance(n, dict)]
                                )
                            )
                            _r_generic_cond = len(
                                _collect_generic_transition_nodes(
                                    [n for n in _r_nodes if isinstance(n, dict)]
                                )
                            )
                            _r_meta_count = sum(
                                1
                                for n in _r_nodes
                                if isinstance(n, dict)
                                and (
                                    META_ZOMBIE_INSTRUCTION_RE.search(str(n.get("instruction") or ""))
                                    or META_SOURCE_ANNOTATION_RE.search(str(n.get("instruction") or ""))
                                )
                            )
                            _r_routing = _routing_map_of(_retry_obj)
                            _r_missing_branch = _missing_independent_branch_anchors(
                                main_sop_markdown,
                                [n for n in _r_nodes if isinstance(n, dict)],
                                context_text=_anchor_context,
                            )
                            _better = (
                                _r_ratio >= _SOURCE_EVIDENCE_MIN_VALID_RATIO
                                and _r_graph_audit.get("passed") is True
                                and (
                                len(_r_nodes) > len(_nodes_now)
                                or (bool(_sem_fixed_scripts_by_node(_r_sem)) and _scripts_missing)
                                or _r_instr_short < len(_instr_short)
                                or _r_instr_overlong < len(_instr_overlong)
                                or _r_generic_cond < len(_generic_cond_nodes)
                                or len(_r_missing_branch) < len(_missing_branch)
                                or _r_meta_count < len(_meta_nodes)
                                or (
                                    bool(_r_routing["global_rule_seeds"] or _r_routing["journey_rule_seeds"])
                                    and _rule_seeds_missing
                                )
                                or (bool(_r_routing["journey_triggers"]) and _triggers_missing)
                                or not _graph_audit.get("passed")
                                )
                            )
                            if _better:
                                _retry_obj["_fidelity_audit"] = _r_audit
                                _retry_obj["_computed_state_machine_audit"] = _r_graph_audit
                                refined_sop = _retry_obj
                                logger.info(
                                    "Step3 结构完整性重试通过并采用: nodes {}→{}, audit valid={}/{}",
                                    len(_nodes_now),
                                    len(_r_nodes),
                                    _r_valid,
                                    _r_total,
                                )
                            else:
                                logger.info(
                                    "Step3 结构完整性重试未更优，保留上轮骨架(retry nodes={}, ratio={:.2f})",
                                    len(_r_nodes),
                                    _r_ratio,
                                )
                    _kf_filled = _backfill_node_fields_from_semantic_map(refined_sop)
                    _kf_filled += _backfill_fixed_scripts_from_sop(refined_sop, main_sop_markdown)
                    _rn = refined_sop.get("main_sop_nodes") or []
                    logger.info(
                        "Step3 SOP source_evidence 审计通过: valid={}/{} invalid={}；key_info 回填条数={}；"
                        "节点 key_info 非空 {}/{}",
                        _fid_valid,
                        _fid_total,
                        _fid_audit["invalid_nodes"][:5],
                        _kf_filled,
                        sum(1 for n in _rn if str(n.get("node_key_info") or "").strip()),
                        len(_rn),
                    )
                else:
                    # 忠实度审计拦截：证据缺失或有效率不足时拒绝采用 LLM 骨架，
                    # 回退 seed（seed 由输入 SOP 确定性解析而来，100% 源自 SOP）。
                    logger.warning(
                        "Step3 重生成 SOP 忠实度审计未通过(valid={}/{}, ratio={:.2f}, 阈值={:.2f})，"
                        "拒绝采用 LLM 骨架并回退 seed",
                        _fid_valid,
                        _fid_total,
                        _fid_ratio,
                        _SOURCE_EVIDENCE_MIN_VALID_RATIO,
                    )
            else:
                logger.warning("Step3 重生成 SOP：LLM返回格式无效，将使用seed")
    except Exception as e:
        logger.warning(f"Step3 重生成 SOP LLM调用失败，将使用seed: {e}")

    if not sop_generation_succeeded and not refined_sop:
        refined_sop = {"sop_id": "main_sop_backbone_v2", "sop_type": "main", "main_sop_nodes": []}

    seed_backbone = (context.get("main_sop_backbone", {}) or {}) if isinstance(context.get("main_sop_backbone", {}), dict) else {}
    # 明显过少时回退来源 seed；超过启发式范围时保留全部节点并审计，
    # 禁止按列表顺序静默截断（尾部通常包含收口和异常出口）。
    refined_sop = _guard_refined_main_sop_node_count(
        refined_sop,
        seed_backbone=seed_backbone,
        expected_count=expected_main_node_count,
    )

    # 业务语义强相关锁定：node_name / node_id 固定为输入SOP（Step1 seed）定义，
    # 防止 Step3 重生成时将主流程语义改写成其它业务形态。
    if _refined_sop_has_internal_api_drift(
        refined_sop,
        business_text="\n".join(
            [
                str(context.get("business_desc") or ""),
                str(context.get("business_scenario") or ""),
                main_sop_markdown,
                json.dumps(clarification_answers_flat, ensure_ascii=False),
            ]
        ),
    ):
        logger.warning(
            "Step3 refined main SOP drifted to internal/API execution semantics; reverting to confirmed business seed"
        )
        refined_sop = dict(refined_sop_seed)
        sop_generation_succeeded = False

    # 采用策略：LLM 规划成功时直接采用其重组后的骨架（仅做规范化）；
    # 仅在 LLM 失败/漂移回退 seed 时，按位合并锁定到 seed 结构。
    if sop_generation_succeeded:
        refined_sop = _normalize_refined_main_sop_nodes(refined_sop)
    else:
        refined_sop = _lock_refined_main_sop_to_seed(refined_sop, seed_backbone)

    # 普通 hierarchy 规范化后重放树拓扑。inline_flow 的 hierarchy 字段仅用于展示，
    # 其执行图允许交叉边，禁止用树边覆盖完整 transitions。
    if context.get("main_sop_hierarchy_mode"):
        refined_sop = apply_deterministic_hierarchy_transitions(
            refined_sop,
            structure_mode=_authoritative_structure_mode,
        )

    if context.get("main_sop_hierarchy_mode") or context.get("main_sop_inline_flow_mode") or context.get("main_sop_named_flat_lock"):
        from ..utils.hierarchy_semantics_enrich import (
            apply_hierarchy_observable_exit_conditions,
        )

        refined_sop = apply_hierarchy_observable_exit_conditions(
            refined_sop,
            primary_language=primary_language,
        )

    refined_sop = _enrich_refined_main_sop(
        refined_sop,
        include_child_anchors=child_pipeline_enabled,
    )
    quality_report = _validate_step3_refined_main_sop_quality(
        refined_sop,
        require_child_anchors=child_pipeline_enabled,
        strict_state_machine=bool(
            context.get("main_sop_inline_flow_mode")
            or context.get("main_sop_named_flat_lock")
            or (
                not context.get("main_sop_hierarchy_mode")
                and not context.get("main_sop_named_flat_lock")
            )
        ),
        inline_flow_mode=bool(context.get("main_sop_inline_flow_mode")),
    )
    if not quality_report or not bool(quality_report.get("passed")):
        logger.warning("Step3 refined main SOP quality gate failed: {}", quality_report)
        lock_node_name = bool((sys_cfg.get("step3_refined_main_sop_quality", {}) or {}).get("lock_node_name", True))
        from ..utils.business_text_utils import materialize_transitions_from_branch_conditions

        if context.get("main_sop_inline_flow_mode"):
            # inline_flow 的来源节点和执行边是权威结构。质量失败只能保留图并补齐
            # 可由已有边推导的 exit_condition，禁止 fieldwise merge 或 branch materialize 改边。
            refined_sop = apply_hierarchy_observable_exit_conditions(
                refined_sop,
                primary_language=primary_language,
            )
        elif context.get("main_sop_named_flat_lock"):
            refined_sop = apply_hierarchy_observable_exit_conditions(
                refined_sop,
                primary_language=primary_language,
            )
        elif context.get("main_sop_hierarchy_mode"):
            # 有格式：禁止 fieldwise 回退到 seed 冲毁 enrich 的 instruction/话术/condition
            # 仅快照文案字段 → 补齐结构化字段 → 重锁拓扑 → 写回文案
            _enrich_snap: Dict[str, Dict[str, Any]] = {}
            for _n in refined_sop.get("main_sop_nodes") or []:
                if not isinstance(_n, dict):
                    continue
                _sid = str(_n.get("node_id") or "").strip()
                if not _sid:
                    continue
                _enrich_snap[_sid] = {
                    "instruction": _n.get("instruction"),
                    "node_key_info": _n.get("node_key_info"),
                    "transitions": _n.get("transitions"),
                }
            _routing_snap = refined_sop.get("semantic_routing_map")
            refined_sop["main_sop_nodes"] = _merge_refined_main_sop_nodes_fieldwise(
                seed_backbone, refined_sop, lock_node_name=lock_node_name
            )
            refined_sop = materialize_transitions_from_branch_conditions(refined_sop)
            # 写回语义增强字段（含 condition），再确定性锁 target
            _nodes_restored = []
            for _n in refined_sop.get("main_sop_nodes") or []:
                if not isinstance(_n, dict):
                    continue
                _n = dict(_n)
                _sid = str(_n.get("node_id") or "").strip()
                _prev = _enrich_snap.get(_sid) or {}
                if _prev.get("instruction"):
                    _n["instruction"] = _prev["instruction"]
                if _prev.get("node_key_info"):
                    _n["node_key_info"] = _prev["node_key_info"]
                if _prev.get("transitions"):
                    _n["transitions"] = _prev["transitions"]
                _nodes_restored.append(_n)
            refined_sop["main_sop_nodes"] = _nodes_restored
            if isinstance(_routing_snap, dict) and _routing_snap:
                refined_sop["semantic_routing_map"] = _routing_snap
            refined_sop = apply_deterministic_hierarchy_transitions(
                refined_sop,
                structure_mode=_authoritative_structure_mode,
            )
        else:
            refined_sop["main_sop_nodes"] = _merge_refined_main_sop_nodes_fieldwise(
                seed_backbone, refined_sop, lock_node_name=lock_node_name
            )
            refined_sop = materialize_transitions_from_branch_conditions(refined_sop)
        refined_sop = _enrich_refined_main_sop(
            refined_sop,
            include_child_anchors=child_pipeline_enabled,
        )
        if context.get("main_sop_hierarchy_mode") or context.get("main_sop_inline_flow_mode") or context.get("main_sop_named_flat_lock"):
            refined_sop = apply_hierarchy_observable_exit_conditions(
                refined_sop,
                primary_language=primary_language,
            )
        quality_report = _validate_step3_refined_main_sop_quality(
            refined_sop,
            require_child_anchors=child_pipeline_enabled,
            strict_state_machine=bool(
                context.get("main_sop_inline_flow_mode")
                or context.get("main_sop_named_flat_lock")
                or (
                    not context.get("main_sop_hierarchy_mode")
                    and not context.get("main_sop_named_flat_lock")
                )
            ),
            inline_flow_mode=bool(context.get("main_sop_inline_flow_mode")),
        )

    if (
        not context.get("main_sop_hierarchy_mode")
        and not context.get("main_sop_inline_flow_mode")
        and not context.get("main_sop_named_flat_lock")
    ):
        refined_sop, _excluded_llm_rule_nodes = _filter_rule_only_refined_nodes(
            refined_sop
        )
        if _excluded_llm_rule_nodes:
            logger.info(
                "Step3 removed rule-only Journey nodes after LLM rewrite: {}",
                [item.get("node_id") for item in _excluded_llm_rule_nodes],
            )

    # G1/G2/G3：锁定节点后补边/改条件；inline_flow 默认跳过。必须在最后一次 hierarchy 重放之后。
    _graph_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
    if not mock_mode and not fast_path and not repair_mode and _graph_agent:
        try:
            from ..utils.step3_graph_completion import complete_locked_journey_graph

            refined_sop, _graph_completion_meta = await complete_locked_journey_graph(
                refined_sop,
                agent=_graph_agent,
                sop_text=str(main_sop_markdown or ""),
                context=agent_ctx,
                inline_flow=bool(context.get("main_sop_inline_flow_mode")),
                primary_language=primary_language,
            )
            context["step3_graph_completion"] = _graph_completion_meta
            logger.info(
                "Step3 graph completion: {}",
                json.dumps(
                    {
                        k: _graph_completion_meta.get(k)
                        for k in ("applied", "skipped", "reason", "g1_applied", "g3_applied", "defects")
                    },
                    ensure_ascii=False,
                    default=str,
                )[:2000],
            )
        except Exception as _gc_exc:
            logger.warning("Step3 graph completion failed, keep locked skeleton: {}", _gc_exc)

    if not context.get("main_sop_inline_flow_mode"):
        from ..utils.journey_exit_polarity import repair_exclusive_exits_and_continue_edges

        refined_sop, _exit_notes = repair_exclusive_exits_and_continue_edges(
            refined_sop,
            allow_sequential_continue=not bool(context.get("main_sop_hierarchy_mode")),
        )
        if _exit_notes:
            logger.info("Step3 exclusive-exit repair: {}", _exit_notes[:12])

    _source_manifest_for_repair = (
        context.get("sop_requirement_manifest")
        if isinstance(context.get("sop_requirement_manifest"), dict)
        else {}
    )
    if _source_manifest_for_repair and not context.get("main_sop_inline_flow_mode"):
        from ..utils.sop_requirement_manifest import (
            apply_deterministic_journey_contract_repairs,
        )

        refined_sop, _source_contract_repairs = (
            apply_deterministic_journey_contract_repairs(
                refined_sop,
                _source_manifest_for_repair,
            )
        )
        context["step3_source_contract_repairs"] = _source_contract_repairs
        if _source_contract_repairs:
            logger.info(
                "Step3 deterministic source contract repairs: {}",
                _source_contract_repairs[:24],
            )

    from ..utils.step3_graph_completion import (
        prune_redundant_same_target_sequence_transitions,
    )

    refined_sop, _same_target_repairs = (
        prune_redundant_same_target_sequence_transitions(refined_sop)
    )
    context["step3_same_target_transition_repairs"] = _same_target_repairs
    if _same_target_repairs:
        logger.info(
            "Step3 pruned redundant same-target sequence transitions: {}",
            _same_target_repairs[:20],
        )

    # Re-evaluate the actual final Step3 graph.  The earlier report is produced
    # before graph completion and must not be used as the freeze/rework verdict.
    quality_report = _validate_step3_refined_main_sop_quality(
        refined_sop,
        require_child_anchors=child_pipeline_enabled,
        strict_state_machine=bool(
            context.get("main_sop_inline_flow_mode")
            or context.get("main_sop_named_flat_lock")
            or (
                not context.get("main_sop_hierarchy_mode")
                and not context.get("main_sop_named_flat_lock")
            )
        ),
        inline_flow_mode=bool(context.get("main_sop_inline_flow_mode")),
    )
    if (
        str(context.get("main_sop_source_mode") or "").strip().lower() == "flat"
        and not context.get("main_sop_inline_flow_mode")
    ):
        from ..utils.sop_llm_skeleton import evaluate_flat_skeleton_candidate

        _flat_source_acceptance = evaluate_flat_skeleton_candidate(
            str(
                context.get("raw_main_sop_text")
                or context.get("source_main_sop_markdown")
                or main_sop_markdown
                or ""
            ),
            [
                node
                for node in (refined_sop.get("main_sop_nodes") or [])
                if isinstance(node, dict)
            ],
        )
        context["step3_flat_source_acceptance"] = _flat_source_acceptance
        quality_report = dict(quality_report or {})
        quality_report["flat_source_acceptance"] = _flat_source_acceptance
        if not _flat_source_acceptance.get("passed"):
            quality_report["passed"] = False
            quality_report["score"] = min(
                int(quality_report.get("score") or 100), 69
            )
            quality_report.setdefault("issues", []).append(
                {
                    "severity": "error",
                    "message": "Flat SOP来源验收失败，禁止冻结为正式Journey",
                    "detail": _flat_source_acceptance,
                }
            )
            logger.warning(
                "Step3 final Flat source acceptance failed: {}",
                _flat_source_acceptance,
            )

    _source_manifest = (
        context.get("sop_requirement_manifest")
        if isinstance(context.get("sop_requirement_manifest"), dict)
        else {}
    )
    if _source_manifest:
        from ..utils.sop_requirement_manifest import (
            contract_result_to_quality_defects,
            validate_journey_contract,
        )

        _contract_quality = validate_journey_contract(
            {"sop_states": refined_sop.get("main_sop_nodes") or []},
            _source_manifest,
        )
        _contract_defects = contract_result_to_quality_defects(
            _contract_quality,
            owner="generation",
        )
        context["step3_journey_contract_quality"] = {
            "passed": not bool(_contract_quality.get("blockers")),
            "structural_defects": [],
            "source_contract_defects": _contract_defects,
            "advisories": [
                item for item in _contract_defects if item.get("severity") == "advisory"
            ],
            "remaining_blockers": [
                item for item in _contract_defects if item.get("severity") == "error"
            ],
        }
        if _contract_quality.get("blockers"):
            quality_report = dict(quality_report or {})
            quality_report["passed"] = False
            quality_report["score"] = min(
                int(quality_report.get("score") or 100),
                69,
            )
            quality_report["source_contract_defects"] = [
                item for item in _contract_defects if item.get("severity") == "error"
            ]

    # 语义路由兜底：骨架定稿后专项抽取缺失的 semantic_routing_map（轻量调用、焦点单一、node_id 已定）
    if not mock_mode and not fast_path and not repair_mode:
        await _ensure_semantic_routing_map(
            refined_sop,
            orchestrator=orchestrator,
            context=context,
            main_sop_markdown=main_sop_markdown,
            clarification_answers_flat=clarification_answers_flat,
            agent_ctx=agent_ctx,
        )
    _manifest_rule_seed_count = _merge_manifest_guideline_seeds(
        refined_sop,
        context.get("sop_requirement_manifest")
        if isinstance(context.get("sop_requirement_manifest"), dict)
        else {},
    )
    if _manifest_rule_seed_count:
        logger.info(
            "Step3 source guideline contracts merged into semantic routing: count={}",
            _manifest_rule_seed_count,
        )

    quality_path = is_question_confirm_quality_path(context)
    context_signal_catalog: Dict[str, Any] = {}
    context_signal_meta: Dict[str, Any] = {"enabled": False}
    _context_signal_cfg = (
        (sys_cfg.get("context_signal_quality_pass") or {})
        if isinstance(sys_cfg, dict)
        else {}
    )
    if quality_path and generate_agent_obs and not mock_mode and not fast_path:
        catalog_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
        _biz_scenario = str(context.get("business_scenario") or "")
        _use_case_desc = str(context.get("use_case_desc") or "")
        context_signal_catalog = await derive_context_signal_catalog_via_llm(
            context=context,
            llm_agent=catalog_agent,
            clarification_answers_flat=clarification_answers_flat,
            deep_research_text=step3_dr_text or step2_dr_text,
            scene_catalog=_build_scene_catalog_lines(
                refined_sop,
                include_child_topics=child_pipeline_enabled,
            ),
            opening_constraints=_build_opening_greet_constraints(
                refined_sop,
                business_scenario=_biz_scenario,
                use_case_desc=_use_case_desc,
            ),
            branch_anchors=(
                _build_branch_semantic_anchors_json(refined_sop)
                if child_pipeline_enabled
                else ""
            ),
            scenario_block=scenario_block_markdown(_biz_scenario),
            language=primary_language,
            language_instruction=final_sop_language_instruction,
        )
        if bool(_context_signal_cfg.get("retry_empty_catalog", False)):
            context_signal_catalog = await ensure_context_signal_catalog_via_llm(
                catalog=context_signal_catalog,
                context=context,
                llm_agent=catalog_agent,
                clarification_answers_flat=clarification_answers_flat,
                deep_research_text=step3_dr_text or step2_dr_text,
                scene_catalog=_build_scene_catalog_lines(
                    refined_sop,
                    include_child_topics=child_pipeline_enabled,
                ),
                opening_constraints=_build_opening_greet_constraints(
                    refined_sop,
                    business_scenario=_biz_scenario,
                    use_case_desc=str(context.get("use_case_desc") or ""),
                ),
                branch_anchors=(
                    _build_branch_semantic_anchors_json(refined_sop)
                    if child_pipeline_enabled
                    else ""
                ),
                scenario_block=scenario_block_markdown(_biz_scenario),
                language=primary_language,
            )
        if context_signal_catalog.get("agent_observations"):
            observations_payload = observations_payload_from_catalog(
                context_signal_catalog,
                agent_id=_derive_step3_agent_id_from_context(context),
            )
        context_signal_meta = {
            "enabled": True,
            "observation_count": len(context_signal_catalog.get("agent_observations") or []),
            "topic_count": len(context_signal_catalog.get("guideline_topics_required") or []),
            "scene_analysis": str(context_signal_catalog.get("scene_analysis") or "")[:240],
        }
        logger.info("Step3 context_signal_catalog: {}", context_signal_meta)

    # 基于 LLM 生成强关系（Parlant 语义），并回填到元素本身。
    relation_audit: Dict[str, Any] = {"enabled": False}
    try:
        relation_agent = orchestrator.agents.get("CoordinatorAgent") or orchestrator.agents.get("GlobalRulesAgent")
        if not generate_agent_obs:
            strip_observation_links_from_guidelines(
                (guidelines_payload or {}).get("agent_guidelines"),
            )
            relation_audit = {
                "enabled": False,
                "skipped": "generate_agent_observations=false",
            }
        elif (
            quality_path
            and _ensure_list(context_signal_catalog.get("agent_observations"))
        ):
            relation_audit = {
                "enabled": False,
                "skipped": "quality_path_context_signal_catalog",
                "observation_count": len(context_signal_catalog.get("agent_observations") or []),
            }
            logger.info("Step3 relation mapping skipped: context_signal_catalog drives observation gating")
        elif relation_agent and not mock_mode and not fast_path:
            relation_prompt = _build_relation_mapping_prompt(
                business_desc=str(context.get("business_desc", "") or ""),
                business_scenario=str(context.get("business_scenario", "") or ""),
                refined_sop=refined_sop,
                guidelines_payload=guidelines_payload,
                observations_payload=observations_payload,
                canned_payload=canned_payload if isinstance(canned_payload, dict) else {},
            )
            _rel_timeout = float((sys_cfg.get("step3_relation", {}) or {}).get("llm_timeout_sec", 180))
            relation_text = await asyncio.wait_for(
                relation_agent.call_llm(relation_prompt, agent_ctx),
                timeout=_rel_timeout,
            )
            relation_obj = _extract_json_obj_from_text(str(relation_text or ""))
            mapped = _apply_strong_one_to_one_relations(
                relation_obj=relation_obj,
                refined_sop=refined_sop,
                guidelines_payload=guidelines_payload,
                observations_payload=observations_payload,
                canned_payload=canned_payload if isinstance(canned_payload, dict) else {},
                min_strength=0.80,
            )
            guidelines_payload = mapped.get("guidelines_payload", guidelines_payload)
            observations_payload = mapped.get("observations_payload", observations_payload)
            if isinstance(canned_payload, dict):
                canned_payload = mapped.get("canned_payload", canned_payload)
            relation_audit = {"enabled": True, **(mapped.get("relation_audit") or {})}
    except Exception as e:
        relation_audit = {"enabled": True, "error": f"{type(e).__name__}: {e}"}
        logger.warning(f"Step3 关系建模失败，保留原始元素关系: {e}")

    current_guideline_count = len((guidelines_payload or {}).get("agent_guidelines", []) or [])
    current_obs_count = len((observations_payload or {}).get("agent_observations", []) or [])
    _topup_cfg = (sys_cfg.get("global_guideline_topup") or {}) if isinstance(sys_cfg, dict) else {}
    business_repair_succeeded = False
    need_business_repair = not fast_path and (
        current_guideline_count == 0
        or (
            quality_path
            and (
                # Observation/topic coverage, not an arbitrary guideline count, drives repair.
                (generate_agent_obs and current_obs_count < 3)
                or bool(context_signal_catalog.get("guideline_topics_required"))
            )
        )
    )
    if need_business_repair:
        logger.warning(
            "Step3 business repair: guidelines={} observations={} quality_path={}",
            current_guideline_count,
            current_obs_count,
            quality_path,
        )
        repair_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
        business_rules, business_obs, business_canned = await _derive_business_global_rule_package(
            context=context,
            clarification_answers_flat=clarification_answers_flat,
            language=primary_language,
            llm_agent=repair_agent,
            existing_guidelines=(guidelines_payload or {}).get("agent_guidelines", []) or [],
            deep_research_text=step3_dr_text or step2_dr_text,
            refined_sop=refined_sop,
            context_signal_catalog=context_signal_catalog,
            language_instruction=final_sop_language_instruction,
        )
        if business_rules and guidelines_predominantly_wrong_language(business_rules, primary_language):
            logger.warning(
                "Step3 business repair language mismatch ({}), retrying once",
                primary_language,
            )
            retry_rules, retry_obs, retry_canned = await _derive_business_global_rule_package(
                context=context,
                clarification_answers_flat=clarification_answers_flat,
                language=primary_language,
                llm_agent=repair_agent,
                existing_guidelines=(guidelines_payload or {}).get("agent_guidelines", []) or [],
                deep_research_text=step3_dr_text or step2_dr_text,
                refined_sop=refined_sop,
                context_signal_catalog=context_signal_catalog,
                language_instruction=final_sop_language_instruction,
                failure_hint=(
                    f"上次输出语言与 {primary_language} 不一致；"
                    f"所有 condition/action/description/canned content 必须使用 {primary_language}，"
                    "禁止从韩语/日语源材料直接复制。"
                ),
            )
            if retry_rules and not guidelines_predominantly_wrong_language(retry_rules, primary_language):
                business_rules, business_obs, business_canned = retry_rules, retry_obs, retry_canned
            else:
                business_rules, removed_lang_rules = filter_items_wrong_language(
                    business_rules,
                    primary_language,
                )
                if removed_lang_rules:
                    logger.warning(
                        "Step3 business repair pruned wrong-language guidelines: removed={}",
                        len(removed_lang_rules),
                    )
        if business_rules:
            guidelines_payload, observations_payload, canned_payload = _merge_business_global_packages(
                guidelines_payload=guidelines_payload,
                observations_payload=observations_payload,
                canned_payload=canned_payload if isinstance(canned_payload, dict) else {},
                business_rules=business_rules,
                business_observations=business_obs if generate_agent_obs else [],
                business_canned=business_canned,
            )
            business_repair_succeeded = True
        else:
            logger.warning("Step3 LLM business repair package unavailable; keeping neutral/schema fallbacks only")

    guidelines_payload = _inject_clarification_policy_guidelines(
        guidelines_payload=guidelines_payload,
        observations_payload=observations_payload if isinstance(observations_payload, dict) else {},
        clarification_doc=context.get("clarification_answers") if isinstance(context.get("clarification_answers"), dict) else {},
        language=primary_language,
    )

    guidelines_payload, observations_payload, canned_payload = _normalize_global_package_identity(
        context=context,
        guidelines_payload=guidelines_payload,
        observations_payload=observations_payload,
        canned_payload=canned_payload if isinstance(canned_payload, dict) else {},
    )

    step3_guardrail_mode = _resolve_guardrail_mode(context, "step3_global_guidelines")
    guidelines_payload, observations_payload, canned_payload = _ensure_global_rule_closed_loop(
        guidelines_payload=guidelines_payload,
        observations_payload=observations_payload,
        canned_payload=canned_payload if isinstance(canned_payload, dict) else {},
        business_desc=str(context.get("business_desc", "") or ""),
        language=primary_language,
        guardrail_mode=step3_guardrail_mode,
        observations_enabled=generate_agent_obs,
        quality_path=quality_path,
    )

    # 可选缺口检查；接口3默认关闭，禁止为了达到数量目标而补规则。
    if (
        not fast_path
        and quality_path
        and not mock_mode
        and not business_repair_succeeded
        and bool(_topup_cfg.get("enabled", False))
    ):
        guidelines_payload = await _topup_global_guidelines_to_target(
            guidelines_payload=guidelines_payload,
            context=context,
            llm_agent=orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent"),
            primary_language=primary_language,
            refined_sop=refined_sop,
            clarification_answers_flat=clarification_answers_flat,
            target_min=int(_topup_cfg.get("target_min") or 3),
            target_ideal=int(_topup_cfg.get("target_ideal") or 3),
            max_rounds=int(_topup_cfg.get("max_rounds") or 1),
        )

    if (
        quality_path
        and generate_agent_obs
        and bool(_context_signal_cfg.get("use_llm", False))
    ):
        refine_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
        guidelines_payload, observations_payload, csp_notes = await apply_context_signal_quality_pass_via_llm(
            guidelines_payload=guidelines_payload,
            observations_payload=observations_payload if isinstance(observations_payload, dict) else {},
            context_signal_catalog=context_signal_catalog,
            context=context,
            llm_agent=refine_agent,
            deep_research_text=step3_dr_text or step2_dr_text,
        )
        if csp_notes:
            logger.info("Step3 context_signal_quality_pass samples: {}", csp_notes[:12])
    elif quality_path and generate_agent_obs and context_signal_catalog:
        _guidelines = [
            dict(item)
            for item in _ensure_list((guidelines_payload or {}).get("agent_guidelines"))
            if isinstance(item, dict)
        ]
        guidelines_payload["agent_guidelines"] = apply_target_node_ids_from_catalog(
            _guidelines,
            context_signal_catalog,
        )
        _observations = [
            dict(item)
            for item in _ensure_list((observations_payload or {}).get("agent_observations"))
            if isinstance(item, dict)
        ]
        observations_payload["agent_observations"] = (
            refine_observation_remarks_as_context_filters(
                _observations,
                primary_language=primary_language,
            )
        )

    if not fast_path and isinstance(canned_payload, dict) and isinstance(guidelines_payload, dict):
        gl_list = [dict(x) for x in _ensure_list(guidelines_payload.get("agent_guidelines")) if isinstance(x, dict)]
        cr_list = [dict(x) for x in _ensure_list(canned_payload.get("agent_canned_responses")) if isinstance(x, dict)]
        if isinstance(refined_sop, dict):
            gl_list, cr_list, fs_pair_patches = ensure_fixed_script_canned_pairs(
                gl_list,
                cr_list,
                refined_sop,
            )
            if fs_pair_patches:
                logger.info("Step3 fixed_script canned pair preservation: {}", fs_pair_patches[:24])
        if gl_list:
            existing_ids = {str(c.get("canned_response_id") or "").strip() for c in cr_list}
            for candidate in build_canned_candidate_pool(gl_list):
                cid = str(candidate.get("canned_response_id") or "").strip()
                if cid and cid not in existing_ids:
                    cr_list.append(candidate)
                    existing_ids.add(cid)
            canned_payload["agent_canned_responses"] = cr_list
            guidelines_payload["agent_guidelines"] = gl_list

    if (
        not fast_path
        and isinstance(canned_payload, dict)
        and _ensure_list((canned_payload or {}).get("agent_canned_responses"))
        and isinstance(guidelines_payload, dict)
        and _ensure_list((guidelines_payload or {}).get("agent_guidelines"))
    ):
        bind_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
        guidelines_payload, canned_payload, canned_bind_meta = await apply_selective_canned_bindings(
            guidelines_payload=guidelines_payload,
            canned_payload=canned_payload,
            llm_agent=bind_agent if not mock_mode else None,
            context=context,
            business_desc=str(context.get("business_desc", "") or ""),
            business_scenario=str(context.get("business_scenario", "") or ""),
            refined_sop=refined_sop if isinstance(refined_sop, dict) else None,
        )
        logger.info("Step3 selective canned bindings: {}", json.dumps(canned_bind_meta, ensure_ascii=False))

    if isinstance(canned_payload, dict) and isinstance(guidelines_payload, dict):
        gl_list = _ensure_list(guidelines_payload.get("agent_guidelines"))
        cr_list = prune_unbound_canned_responses(
            gl_list,
            _ensure_list(canned_payload.get("agent_canned_responses")),
        )
        if cr_list:
            content_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
            if not fast_path and not mock_mode and content_agent:
                cr_list, canned_content_meta = await generate_bound_canned_contents_via_llm(
                    llm_agent=content_agent,
                    context=context,
                    guidelines=gl_list,
                    canned=cr_list,
                    business_desc=str(context.get("business_desc", "") or ""),
                    business_scenario=str(context.get("business_scenario", "") or ""),
                    language_instruction=final_sop_language_instruction,
                    refined_sop=refined_sop if isinstance(refined_sop, dict) else None,
                )
                logger.info(
                    "Step3 LLM canned contents: {}",
                    json.dumps(canned_content_meta, ensure_ascii=False),
                )
            else:
                # fast_path 无 LLM 撰写：先走 fixed_scripts 保真，再做规则规范化
                if isinstance(refined_sop, dict):
                    cr_list, _fs_patches = align_canned_with_fixed_scripts(gl_list, cr_list, refined_sop)
                    if _fs_patches:
                        logger.info("Step3 fast_path canned fixed_script adoption: {}", _fs_patches[:20])
                cr_list = refresh_canned_contents_from_guidelines(gl_list, cr_list)
            # 落盘前最终消毒：主题对齐 / 同文去重 / 参数接地（失败重写或解绑）
            grounded = "\n".join(
                [
                    str(context.get("business_desc", "") or ""),
                    str(context.get("business_scenario", "") or ""),
                    str(context.get("sop") or ""),
                    json.dumps(refined_sop or {}, ensure_ascii=False)[:8000],
                ]
            )
            gl_list, cr_list, sanitize_notes = sanitize_bound_canned_alignment(
                gl_list, cr_list, grounded_text=grounded
            )
            if sanitize_notes:
                logger.info("Step3 canned sanitize: {}", sanitize_notes[:24])
            cr_list = prune_unbound_canned_responses(gl_list, cr_list)
            guidelines_payload["agent_guidelines"] = gl_list
        canned_payload["agent_canned_responses"] = cr_list

    final_gl = list((guidelines_payload or {}).get("agent_guidelines") or [])
    final_gl, vague_repair_notes = repair_vague_guideline_conditions(
        final_gl,
        policy=guideline_quality_policy,
    )
    if vague_repair_notes:
        logger.warning(
            "Step3 落盘前修复模糊 guideline condition: count={} samples={}",
            len(vague_repair_notes),
            vague_repair_notes[:3],
        )
    final_gl, removed_final_vague = filter_vague_guidelines(
        final_gl,
        policy=guideline_quality_policy,
    )
    if removed_final_vague:
        logger.warning(
            "Step3 落盘前过滤模糊 guideline（后处理阶段）: removed={}",
            len(removed_final_vague),
        )
    final_gl, final_composition_audits = normalize_guidelines_composition_modes(final_gl)
    final_gl, final_priority_audits = normalize_guidelines_priorities(final_gl)
    if final_composition_audits:
        logger.warning(
            "Step3 落盘前修正非法 composition_mode: count={} samples={}",
            len(final_composition_audits),
            final_composition_audits[:3],
        )
    if final_priority_audits:
        logger.warning(
            "Step3 落盘前修正非法 priority: count={} samples={}",
            len(final_priority_audits),
            final_priority_audits[:3],
        )
    final_gl, removed_lang_gl = filter_items_wrong_language(final_gl, primary_language)
    if removed_lang_gl:
        logger.warning(
            "Step3 落盘前剔除语言不符 guideline: removed={} samples={}",
            len(removed_lang_gl),
            [str(x.get("guideline_id") or "") for x in removed_lang_gl[:3]],
        )
    if (
        len(final_gl) < 3
        and removed_lang_gl
        and not mock_mode
        and not fast_path
        and quality_path
    ):
        repair_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
        retry_rules, retry_obs, retry_canned = await _derive_business_global_rule_package(
            context=context,
            clarification_answers_flat=clarification_answers_flat,
            language=primary_language,
            llm_agent=repair_agent,
            existing_guidelines=[],
            deep_research_text=step3_dr_text or step2_dr_text,
            refined_sop=refined_sop,
            context_signal_catalog=context_signal_catalog,
            language_instruction=final_sop_language_instruction,
            failure_hint=(
                f"必须使用 {primary_language} 撰写所有 guideline/observation/canned；"
                "禁止使用韩语/日语，除非 primary_language 为 ko-KR 或 ja-JP。"
            ),
        )
        if retry_rules:
            guidelines_payload, observations_payload, canned_payload = _merge_business_global_packages(
                guidelines_payload={"agent_guidelines": []},
                observations_payload=observations_payload if isinstance(observations_payload, dict) else {},
                canned_payload=canned_payload if isinstance(canned_payload, dict) else {},
                business_rules=retry_rules,
                business_observations=retry_obs if generate_agent_obs else [],
                business_canned=retry_canned,
            )
            final_gl = list((guidelines_payload or {}).get("agent_guidelines") or [])
            final_gl, _ = repair_vague_guideline_conditions(final_gl, policy=guideline_quality_policy)
            final_gl, removed_final_vague = filter_vague_guidelines(final_gl, policy=guideline_quality_policy)
            final_gl, removed_lang_gl = filter_items_wrong_language(final_gl, primary_language)
            logger.info(
                "Step3 语言纠偏后 business repair 重试: guidelines={} lang_removed={} vague_removed={}",
                len(final_gl),
                len(removed_lang_gl),
                len(removed_final_vague),
            )
    final_gl, final_dedupe_notes = dedupe_guidelines_intra(final_gl)
    if final_dedupe_notes:
        logger.info(
            "Step3 落盘前全局 guideline 语义去重: removed={} samples={}",
            len(final_dedupe_notes),
            final_dedupe_notes[:5],
        )
    final_quota_cfg = _quota_with_confirmed_seed_floor(
        get_quota_config(soft_quota_policy, "global_guidelines"),
        refined_sop,
    )
    if final_quota_cfg.get("enabled"):
        final_quota_candidates = list(final_gl)
        final_gl, final_quota_audit = apply_soft_cap_with_backstop(
            final_gl,
            final_quota_cfg,
        )
        final_gl, protected_final_quota_audit = _preserve_confirmed_seed_guidelines(
            final_gl,
            final_quota_candidates,
            refined_sop,
            soft_cap=int(final_quota_cfg.get("soft_cap", 0) or 0),
        )
        final_quota_audit["confirmed_seed_preservation"] = protected_final_quota_audit
        logger.info("Step3 落盘前全局 guideline 价值裁剪: {}", final_quota_audit)
    max_global_guidelines = max(
        1,
        int((guideline_quality_policy or {}).get("max_global_guidelines", 20) or 20),
    )
    if len(final_gl) > max_global_guidelines:
        logger.warning(
            "Step3 落盘前全局 guideline 超过硬上限: {} -> {}",
            len(final_gl),
            max_global_guidelines,
        )
        final_gl = final_gl[:max_global_guidelines]
    guidelines_payload["agent_guidelines"] = final_gl

    if isinstance(refined_sop, dict) and isinstance(canned_payload, dict):
        cr_list = [
            dict(x)
            for x in _ensure_list(canned_payload.get("agent_canned_responses"))
            if isinstance(x, dict)
        ]
        final_gl, cr_list, final_fs_patches = ensure_fixed_script_canned_pairs(
            final_gl,
            cr_list,
            refined_sop,
        )
        if final_fs_patches and final_fs_patches != ["fixed_script_pairs_empty"]:
            logger.info("Step3 final fixed_script canned preservation: {}", final_fs_patches[:24])
        guidelines_payload["agent_guidelines"] = final_gl
        canned_payload["agent_canned_responses"] = cr_list

    if generate_agent_obs and isinstance(observations_payload, dict):
        obs_list = [dict(x) for x in _ensure_list(observations_payload.get("agent_observations")) if isinstance(x, dict)]
        obs_list, removed_lang_obs = filter_items_wrong_language(
            obs_list,
            primary_language,
            field_keys=("condition", "remark", "description"),
        )
        if removed_lang_obs:
            logger.warning("Step3 落盘前剔除语言不符 observation: removed={}", len(removed_lang_obs))
        if (
            removed_lang_obs
            and len(obs_list) < 3
            and not mock_mode
            and not fast_path
            and quality_path
        ):
            obs_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
            _biz_scenario = str(context.get("business_scenario") or "")
            lang_catalog = await derive_context_signal_catalog_via_llm(
                context=context,
                llm_agent=obs_agent,
                clarification_answers_flat=clarification_answers_flat,
                deep_research_text=step3_dr_text or step2_dr_text,
                scene_catalog=_build_scene_catalog_lines(
                    refined_sop,
                    include_child_topics=child_pipeline_enabled,
                ),
                opening_constraints=_build_opening_greet_constraints(
                    refined_sop,
                    business_scenario=_biz_scenario,
                    use_case_desc=str(context.get("use_case_desc") or ""),
                ),
                branch_anchors=(
                    _build_branch_semantic_anchors_json(refined_sop)
                    if child_pipeline_enabled
                    else ""
                ),
                scenario_block=scenario_block_markdown(_biz_scenario),
                language=primary_language,
                language_instruction=final_sop_language_instruction,
                retry=True,
                failure_hint=(
                    f"上一轮 observation 语言与 {primary_language} 不符；"
                    f"condition/remark 必须使用 {primary_language}，禁止中文/韩文/日文。"
                ),
            )
            rep_payload = observations_payload_from_catalog(
                lang_catalog,
                agent_id=str((observations_payload or {}).get("agent_id") or context.get("agent_package_name") or "agent"),
            )
            rep_list = [
                dict(x)
                for x in _ensure_list(rep_payload.get("agent_observations"))
                if isinstance(x, dict)
            ]
            rep_list, rep_removed = filter_items_wrong_language(
                rep_list,
                primary_language,
                field_keys=("condition", "remark", "description"),
            )
            if len(rep_list) >= len(obs_list):
                obs_list = rep_list
                if isinstance(observations_payload, dict):
                    observations_payload.update(rep_payload)
                    observations_payload["agent_observations"] = obs_list
                logger.info(
                    "Step3 observation language replenish: count={} removed_after_filter={}",
                    len(obs_list),
                    len(rep_removed),
                )
        obs_list = refine_observation_remarks_as_context_filters(
            obs_list,
            primary_language=primary_language,
        )
        observations_payload["agent_observations"] = obs_list

    if isinstance(canned_payload, dict):
        cr_list = [dict(x) for x in _ensure_list(canned_payload.get("agent_canned_responses")) if isinstance(x, dict)]
        cr_list, removed_lang_cr = filter_items_wrong_language(
            cr_list,
            primary_language,
            field_keys=("content",),
        )
        if removed_lang_cr:
            logger.warning("Step3 落盘前剔除语言不符 canned: removed={}", len(removed_lang_cr))
            kept_cr_ids = {str(x.get("canned_response_id") or "").strip() for x in cr_list}
            for gl in final_gl:
                binds = [
                    cid
                    for cid in _ensure_list(gl.get("bind_canned_response_ids"))
                    if str(cid).strip() in kept_cr_ids
                ]
                gl["bind_canned_response_ids"] = binds
        canned_payload["agent_canned_responses"] = cr_list

    _source_global_rule_count = _merge_manifest_global_guidelines(
        guidelines_payload,
        context.get("sop_requirement_manifest")
        if isinstance(context.get("sop_requirement_manifest"), dict)
        else {},
    )
    if _source_global_rule_count:
        logger.info(
            "Step3 source global constraints merged into final guidelines: count={}",
            _source_global_rule_count,
        )

    if not generate_agent_obs:
        guidelines_payload.pop("agent_observations", None)
        strip_observation_links_from_guidelines(guidelines_payload.get("agent_guidelines"))
        if isinstance(observations_payload, dict):
            observations_payload["agent_observations"] = []

    if is_question_confirm_quality_path(context) and not fast_path:
        final_gl_count = len((guidelines_payload or {}).get("agent_guidelines") or [])
        if final_gl_count < 3:
            logger.info(
                "Step3 落盘前全局 guideline 数量为 {}；按业务价值放行，不按最低条数补齐",
                final_gl_count,
            )
        final_obs_count = len((observations_payload or {}).get("agent_observations") or [])
        if generate_agent_obs and final_obs_count < 3:
            _reject_template_fallback(context, f"落盘前全局 observation 数量不足({final_obs_count}<3)")
        final_canned_count = len((canned_payload or {}).get("agent_canned_responses") or [])
        if final_canned_count < 1:
            logger.warning(
                "Step3 按需绑定后无 agent_canned_responses（允许继续，不强制为每条 guideline 生成 canned）"
            )

    # Inline flow 的 transitions 是执行图，parent/level/section_path 只是展示树。
    # 在所有 LLM 与通用规范化结束后重新投影一次，避免中间步骤把展示层级压平；
    # 同时按父级作用域消歧重复分支标签，且不改变任何 target_state_id。
    if context.get("main_sop_inline_flow_mode"):
        from ..utils.sop_inline_flow import (
            finalize_inline_flow_structure,
            inline_flow_topology_status,
        )

        _inline_nodes, _inline_finalize = finalize_inline_flow_structure(
            refined_sop.get("main_sop_nodes") or []
        )
        refined_sop["main_sop_nodes"] = _inline_nodes
        _inline_finalize["topology"] = inline_flow_topology_status(_inline_nodes)
        context["inline_flow_structure_finalization"] = _inline_finalize
        logger.info(
            "Step3 inline_flow finalization: topology_unchanged={} hierarchy_passed={} "
            "renamed={} topology_passed={}",
            _inline_finalize.get("topology_unchanged"),
            (_inline_finalize.get("hierarchy") or {}).get("passed"),
            len(
                ((_inline_finalize.get("name_disambiguation") or {}).get("renamed") or [])
            ),
            (_inline_finalize.get("topology") or {}).get("passed"),
        )

    # Phase-2 shadow compiler: produce the future Step3-owned Main Journey
    # contract without replacing the legacy refined_sop/assembly authority.
    main_journey_shadow = None
    main_journey_shadow_file = output_dir / "main_journey_shadow.json"
    sop_input_bundle = context.get("sop_input_bundle_shadow")
    if repair_mode and previous_draft:
        main_journey_shadow = deepcopy(previous_shadow)
        requested_delta = context.get("step3_journey_delta") or repair_request.get(
            "journey_delta"
        )
        allowed_state_ids = [
            str(item)
            for item in (repair_request.get("allowed_state_ids") or [])
            if str(item)
        ]
        repair_changed = False
        repaired_draft = None
        post_repair_issues: List[Dict[str, Any]] = []
        if isinstance(requested_delta, dict) and allowed_state_ids:
            delta = deepcopy(requested_delta)
            preserved_hashes = journey_state_hashes(previous_draft)
            delta["expected_unchanged_hashes"] = {
                state_id: preserved_hashes[state_id]
                for state_id in (repair_request.get("preserve_state_ids") or [])
                if state_id in preserved_hashes
            }
            allowed_operations = {
                str(operation)
                for issue in (repair_request.get("issues") or [])
                if isinstance(issue, dict)
                for operation in (issue.get("allowed_operations") or [])
                if str(operation)
            }
            allowed_source_units = {
                str(source_id)
                for issue in (repair_request.get("issues") or [])
                if isinstance(issue, dict)
                for source_id in (issue.get("allowed_source_unit_ids") or [])
                if str(source_id)
            }
            try:
                repaired_draft, step3_repair_audit = apply_journey_delta(
                    previous_draft,
                    delta,
                    allowed_operations=allowed_operations,
                    allowed_source_unit_ids=allowed_source_units,
                    allowed_state_ids=allowed_state_ids,
                    issue_contracts=[
                        issue
                        for issue in (repair_request.get("issues") or [])
                        if isinstance(issue, dict)
                    ],
                    max_new_elements=int(repair_request.get("max_new_elements") or 0),
                )
            except JourneyDeltaError as repair_error:
                repaired_draft = deepcopy(previous_draft)
                step3_repair_audit = {
                    "applied": False,
                    "reason": "repair_transaction_rejected",
                    "error_type": type(repair_error).__name__,
                    "error": str(repair_error),
                    "base_graph_hash": journey_graph_hash(previous_draft),
                    "changed_ids": [],
                    "field_diffs": [],
                }
                context["step3_repair_rejection"] = dict(step3_repair_audit)
                logger.warning(
                    "Step3 repair transaction rejected; preserving baseline and "
                    "continuing with release gate blocked: {}",
                    repair_error,
                )
            from ..pipeline.main_journey_compiler import (
                build_journey_guideline_allocation,
                validate_main_journey_candidate,
            )

            _repair_manifest = (
                context.get("sop_requirement_manifest")
                if isinstance(context.get("sop_requirement_manifest"), dict)
                else {}
            )
            post_repair_issues = (
                validate_main_journey_candidate(
                    sop_input_bundle,
                    repaired_draft,
                    _repair_manifest,
                )
                if isinstance(sop_input_bundle, dict)
                else []
            )
            post_repair_blockers = [
                issue
                for issue in post_repair_issues
                if str(issue.get("severity") or "").lower()
                in {"blocking", "blocker", "error"}
            ]
            repaired_hash = journey_graph_hash(repaired_draft)
            repair_changed = bool(
                step3_repair_audit.get("applied")
                and (step3_repair_audit.get("changed_ids") or [])
                and not (step3_repair_audit.get("open_issue_ids") or [])
                and not post_repair_blockers
            )
            if repair_changed:
                repaired_draft["frozen"] = True
                repaired_draft["freeze_hash"] = repaired_hash
                main_journey_shadow["main_journey_draft"] = repaired_draft
                main_journey_shadow["journey_graph_hash"] = repaired_hash
                main_journey_shadow["journey_frozen"] = True
                main_journey_shadow["status"] = "frozen"
                main_journey_shadow["preflight_issues"] = post_repair_issues
                main_journey_shadow.update(
                    build_journey_guideline_allocation(
                        repaired_draft,
                        _repair_manifest,
                    )
                )
            else:
                step3_repair_audit["reason"] = str(
                    step3_repair_audit.get("reason")
                    or (
                        "post_repair_gate_failed"
                        if post_repair_blockers
                        else "repair_no_progress"
                    )
                )
        else:
            step3_repair_audit = {
                "applied": False,
                "reason": (
                    "no_authorized_state_ids"
                    if not allowed_state_ids
                    else "no_journey_delta_provided"
                ),
                "base_graph_hash": journey_graph_hash(previous_draft),
                "changed_ids": [],
            }
        if not repair_changed:
            draft = deepcopy(
                repaired_draft
                if isinstance(repaired_draft, dict)
                and step3_repair_audit.get("applied")
                and (step3_repair_audit.get("changed_ids") or [])
                else previous_draft
            )
            draft["frozen"] = False
            draft.pop("freeze_hash", None)
            main_journey_shadow["main_journey_draft"] = draft
            main_journey_shadow["journey_graph_hash"] = journey_graph_hash(draft)
            main_journey_shadow["journey_frozen"] = False
            main_journey_shadow["status"] = "draft"
            issues = [
                dict(item)
                for item in (
                    post_repair_issues
                    if post_repair_issues
                    else (main_journey_shadow.get("preflight_issues") or [])
                )
                if isinstance(item, dict)
                and str(item.get("code") or "") != "REPAIR_NO_PROGRESS"
            ]
            if not (
                step3_repair_audit.get("applied")
                and (step3_repair_audit.get("changed_ids") or [])
            ):
                issues.append(
                    {
                        "issue_id": "step3_repair_no_progress",
                        "code": "REPAIR_NO_PROGRESS",
                        "severity": "blocking",
                        "owner_stage": "step3_rework",
                        "reason": str(step3_repair_audit.get("reason") or "repair_no_progress"),
                        "allowed_operations": [],
                        "acceptance_check": "返工必须产生非空 changed_ids 并通过缺陷复检。",
                    }
                )
            main_journey_shadow["preflight_issues"] = issues
        main_journey_shadow["repair_audit"] = step3_repair_audit
        main_journey_shadow_file.write_text(
            json.dumps(main_journey_shadow, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        context["main_journey_shadow"] = main_journey_shadow
        logger.info(
            "Step3 repair delta applied={} changed_ids={} graph_hash={}",
            step3_repair_audit.get("applied"),
            step3_repair_audit.get("changed_ids") or [],
            main_journey_shadow.get("journey_graph_hash"),
        )
    elif isinstance(sop_input_bundle, dict):
        from ..pipeline.main_journey_compiler import compile_main_journey_shadow

        main_journey_shadow = compile_main_journey_shadow(
            sop_input_bundle,
            requirement_manifest=(
                context.get("sop_requirement_manifest")
                if isinstance(context.get("sop_requirement_manifest"), dict)
                else {}
            ),
            global_guidelines=(guidelines_payload or {}).get("agent_guidelines") or [],
        )
        main_journey_shadow_file.write_text(
            json.dumps(main_journey_shadow, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        context["main_journey_shadow"] = main_journey_shadow
        logger.info(
            "Step3 Main Journey shadow compiled status={} states={} issues={} graph_hash={}",
            main_journey_shadow.get("status"),
            len(
                ((main_journey_shadow.get("main_journey_draft") or {}).get("sop_states") or [])
            ),
            len(main_journey_shadow.get("preflight_issues") or []),
            main_journey_shadow.get("journey_graph_hash"),
        )

    # 关系回填后统一落盘，确保 Step5 读取到增强后的元素。
    if isinstance(guidelines_payload, dict):
        gl_final = ensure_guidelines_descriptions(
            _ensure_list(guidelines_payload.get("agent_guidelines")),
            language=primary_language,
        )
        guidelines_payload["agent_guidelines"] = gl_final
        guidelines_payload = normalize_agent_guidelines_payload(guidelines_payload)
    guidelines_file.write_text(json.dumps(guidelines_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if generate_agent_obs:
        observations_file.write_text(json.dumps(observations_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if isinstance(canned_payload, dict) and (canned_payload.get("agent_canned_responses") or []):
        canned_file.write_text(json.dumps(canned_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    refined_sop_file.write_text(json.dumps(refined_sop, ensure_ascii=False, indent=2), encoding="utf-8")
    md_lines = ["# Step3 Refined Main SOP", ""]
    for idx, node in enumerate((refined_sop.get("main_sop_nodes") or []), start=1):
        md_lines.extend(
            [
                f"## {idx}. {node.get('node_name', f'node_{idx:03d}')}",
                f"- node_key_info: {node.get('node_key_info', '')}",
                f"- node_id: `{node.get('node_id', '')}`",
                f"- exit_condition: {node.get('exit_condition', '')}",
                "",
            ]
        )
    refined_sop_md_file.write_text("\n".join(md_lines).strip() + "\n", encoding="utf-8")

    blueprint_path = output_dir / CHILD_JOURNEY_BLUEPRINT_FILENAME
    blueprint_doc = None
    blueprint_meta: Dict[str, Any] = {}
    clar_snip = json.dumps(clarification_answers_flat, ensure_ascii=False) if clarification_answers_flat else ""
    clar_snip = (
        f"MainSOP_excerpt:\n{(main_sop_markdown or '')[:2600]}\n---\nClarification_flat:\n{clar_snip[:3600]}"
    )
    child_blueprint_needed = child_pipeline_enabled
    if not child_blueprint_needed:
        blueprint_doc = {
            "source": "skipped_pipeline_steps_disabled",
            "nodes": [],
            "main_required_transitions": [],
            "remark": "Skipped because Step5 branch SOP and Step6 edge cases are disabled; API3 only needs main SOP and global guidelines.",
        }
        blueprint_path.write_text(json.dumps(blueprint_doc, ensure_ascii=False, indent=2), encoding="utf-8")
        blueprint_meta = {"path": str(blueprint_path), "mode": "skipped_pipeline_steps_disabled"}
        logger.info("Step3 child journey blueprint skipped: Step5/Step6 disabled")
    else:
        try:
            blueprint_doc, blueprint_meta = await generate_and_write_child_journey_blueprint(
                orchestrator=orchestrator,
                refined_sop=refined_sop,
                business_desc=str(context.get("business_desc", "") or ""),
                business_scenario=str(context.get("business_scenario", "") or ""),
                step3_output_dir=output_dir,
                mock_mode=mock_mode,
                sys_cfg=sys_cfg,
                main_sop_markdown=main_sop_markdown,
                clarification_snippet=clar_snip,
                primary_language=primary_language,
            )
        except Exception as e:
            logger.warning("Step3 child journey blueprint generation failed: {}: {}", type(e).__name__, e)
            blueprint_meta = {"error": f"{type(e).__name__}: {e}"}

    context_element_path = output_dir / CONTEXT_ELEMENT_BLUEPRINT_FILENAME
    context_element_doc = None
    context_element_meta: Dict[str, Any] = {}
    context_element_cfg = (sys_cfg.get("context_element_blueprint") or {}) if isinstance(sys_cfg, dict) else {}
    # Variables has an independent output switch and must not be disabled with
    # the retired Tools/Glossary elements.
    _repair_invalidations = {
        str(item)
        for item in (repair_request.get("invalidate_downstream") or [])
        if str(item)
    }
    _repair_requires_variable_rebuild = bool(
        repair_mode and "variable_bindings" in _repair_invalidations
    )
    context_element_llm_needed = (
        is_question_confirm_quality_path(context)
        or bool(context_element_cfg.get("llm_enabled", child_blueprint_needed))
    ) and not fast_path and (not repair_mode or _repair_requires_variable_rebuild)
    context_element_needed = legacy_elements_on or variables_element_on
    if not context_element_needed:
        context_element_meta = {"mode": "disabled_legacy_elements"}
        logger.info("Step3: context_element_blueprint disabled (no enabled context elements)")
    try:
        if not context_element_needed:
            raise _SkipContextElementBlueprint()
        prior_context_elements = (
            load_context_element_blueprint(output_dir) if repair_mode else None
        )
        if repair_mode and isinstance(prior_context_elements, dict):
            context_element_doc = normalize_context_element_blueprint(
                refined_sop=refined_sop,
                parsed=prior_context_elements,
            )
            context_element_doc["source"] = "repair_reuse"
            context_element_path.write_text(
                json.dumps(context_element_doc, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            context_element_meta = {
                "mode": "repair_reuse",
                "llm_attempts": 0,
                "path": str(context_element_path),
            }
            logger.info("Step3 repair mode reused context element blueprint")
        else:
            context_element_doc, context_element_meta = await generate_and_write_context_element_blueprint(
                orchestrator=orchestrator,
                task_id=str(context.get("task_id") or ""),
                refined_sop=refined_sop,
                child_journey_blueprint=blueprint_doc,
                business_desc=str(context.get("business_desc", "") or ""),
                business_scenario=str(context.get("business_scenario", "") or ""),
                step3_output_dir=output_dir,
                mock_mode=mock_mode or not context_element_llm_needed,
                sys_cfg=sys_cfg,
                glossary_payload=glossary_payload,
                main_sop_markdown=main_sop_markdown,
                clarification_snippet=clar_snip,
                primary_language=primary_language,
                supported_languages=supported_languages,
                agent_scenario=str(context.get("agent_scenario") or ""),
                source_sop_text=str(context.get("raw_main_sop_text") or ""),
                confirmed_variables=context.get("confirmed_scenario_variables"),
            )
        if (
            str(context.get("agent_scenario") or "") in {"inbound", "outbound"}
            and isinstance(context_element_doc, dict)
        ):
            from ..utils.scenario_variable_contract import build_scenario_variable_candidates
            from ..utils.runtime_variable_filter import normalize_variable_identifier

            agent_level = dict(context_element_doc.get("agent_level") or {})
            confirmed = context.get("confirmed_scenario_variables")
            planned = agent_level.get("variables") or []
            if confirmed is None and not repair_mode:
                from ..utils.scenario_variable_preflight import (
                    candidate_from_public,
                    identify_scenario_variable_candidates,
                )

                variable_agent = orchestrator.agents.get("GlobalRulesAgent") or orchestrator.agents.get("CoordinatorAgent")
                preflight = await identify_scenario_variable_candidates(
                    sop_text=str(context.get("raw_main_sop_text") or ""),
                    scenario=str(context["agent_scenario"]),
                    llm_agent=variable_agent if not mock_mode else None,
                    questions=context.get("questions") or [],
                )
                context["scenario_variable_preflight"] = preflight
                planned = [
                    *planned,
                    *[
                        candidate_from_public(item)
                        for item in preflight.get("candidates") or []
                        if isinstance(item, dict)
                    ],
                ]
            if confirmed is not None:
                generated_by_id = {
                    normalize_variable_identifier(item.get("id") or item.get("name")): item
                    for item in planned if isinstance(item, dict)
                }
                planned = []
                for item in confirmed:
                    if not isinstance(item, dict):
                        continue
                    accepted = dict(item)
                    generated = generated_by_id.get(str(item.get("id") or ""), {})
                    if isinstance(generated, dict):
                        if generated.get("source_node_id"):
                            accepted["source_node_id"] = generated["source_node_id"]
                        accepted["route_values"] = generated.get("route_values") or []
                    planned.append(accepted)
            candidates, candidate_issues = build_scenario_variable_candidates(
                sop_text=str(context.get("raw_main_sop_text") or ""),
                scenario=str(context["agent_scenario"]),
                planned_variables=planned,
                nodes=refined_sop.get("main_sop_nodes") or [],
                questions=context.get("questions") or [],
                include_explicit_slots=confirmed is None,
                confirmed_literals=confirmed is not None,
                strict_node_ids=confirmed is None,
                pre_dialogue_only=True,
            )
            candidate_issues = list(dict.fromkeys([
                *((context.get("scenario_variable_preflight") or {}).get("issues") or []),
                *candidate_issues,
            ]))
            agent_level["variables"] = candidates
            context_element_doc["agent_level"] = agent_level
            context_element_doc["variable_candidates"] = candidates
            context_element_doc["variable_candidate_issues"] = candidate_issues
            context_element_path.write_text(
                json.dumps(context_element_doc, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            context["scenario_variable_candidate_issues"] = candidate_issues
            context_element_meta["variable_candidates"] = len(candidates)
        if variables_element_on and not legacy_elements_on and isinstance(context_element_doc, dict):
            # The shared planner understands the historical element types, but
            # API3 currently publishes Variables only.
            agent_level = dict(context_element_doc.get("agent_level") or {})
            context_element_doc["agent_level"] = {
                "tools": [],
                "glossary_terms": [],
                "variables": [
                    dict(item)
                    for item in (agent_level.get("variables") or [])
                    if isinstance(item, dict)
                ],
                "retrievers": [],
            }
            journey_level = []
            for raw_node in context_element_doc.get("journey_level") or []:
                if not isinstance(raw_node, dict):
                    continue
                node = dict(raw_node)
                node["needed_tools"] = []
                node["needed_glossary"] = []
                node["needed_retrievers"] = []
                node["needed_variables"] = [
                    dict(item)
                    for item in (node.get("needed_variables") or [])
                    if isinstance(item, dict)
                ]
                journey_level.append(node)
            context_element_doc["journey_level"] = journey_level
            context_element_path.write_text(
                json.dumps(context_element_doc, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    except _SkipContextElementBlueprint:
        pass
    except Exception as e:
        logger.warning("Step3 context element blueprint generation failed: {}: {}", type(e).__name__, e)
        context_element_meta = {"error": f"{type(e).__name__}: {e}"}
    if context_element_needed and is_question_confirm_quality_path(context):
        weak_modes = {"heuristic_mock", "prompt_missing_normalize", "normalize_after_llm_failure", "disabled", "unknown"}
        mode = str((context_element_meta or {}).get("mode") or "").strip()
        if mode in weak_modes or (context_element_meta or {}).get("error"):
            _reject_template_fallback(
                context,
                f"context_element_blueprint 未走 LLM 深度规划(mode={mode or 'missing'})",
            )

    # 轻量存在性校验
    if not os.path.exists(guidelines_file):
        raise FileNotFoundError(f"Step3 guidelines file not written: {guidelines_file}")
    if not os.path.exists(glossary_master_file):
        raise FileNotFoundError(f"Step3 glossary master file not written: {glossary_master_file}")
    if generate_agent_obs and not os.path.exists(observations_file):
        raise FileNotFoundError(f"Step3 observations file not written: {observations_file}")

    # Step3 合规校验（质量路径可跳过 LLM，避免低收益耗时）
    _compliance_cfg = (sys_cfg.get("compliance_gate") or {}) if isinstance(sys_cfg, dict) else {}
    _skip_compliance_llm = bool(_compliance_cfg.get("skip_llm_on_quality_path")) and is_question_confirm_quality_path(
        context
    )
    if _skip_compliance_llm:
        logger.info("Step3 skip ComplianceCheckAgent LLM on quality path")
        compliance_res = {}
    else:
        await orchestrator.initialize_agent(agent_type="ComplianceCheckAgent", agent_name="ComplianceCheckAgent")
        compliance_files = [
            str(guidelines_file),
            str(glossary_master_file),
            *( [str(canned_file)] if canned_file.exists() else [] ),
        ]
        if blueprint_path.is_file():
            compliance_files.append(str(blueprint_path))
        if context_element_path.is_file():
            compliance_files.append(str(context_element_path))
        compliance_ctx = {
            "stage": "step3_global_guidelines",
            "output_dir": str(output_dir),
            "step_num": context.get("step_num"),
            "files": compliance_files,
        }
        compliance_res = await orchestrator.execute_agent(
            agent_name="ComplianceCheckAgent",
            task="对 Step3 全局规则与术语库产物做合规与结构校验，一票否决不合格产物",
            context=compliance_ctx,
        )
        from ..utils.compliance_gate import enforce_compliance_gate

        enforce_compliance_gate(
            compliance_res if isinstance(compliance_res, dict) else None,
            stage="step3_global_guidelines",
            sys_cfg=sys_cfg,
            context=context,
        )

    out_files = [
        str(guidelines_file),
        str(glossary_master_file),
        str(debate_file),
        str(refined_sop_file),
        str(refined_sop_md_file),
        *( [str(observations_file)] if generate_agent_obs and observations_file.exists() else [] ),
        *( [str(canned_file)] if canned_file.exists() else [] ),
        *_ensure_list(
            (compliance_res or {}).get("output_files") if isinstance(compliance_res, dict) else []
        ),
    ]
    if blueprint_path.is_file():
        out_files.append(str(blueprint_path))
    if context_element_path.is_file():
        out_files.append(str(context_element_path))
    if main_journey_shadow_file.is_file():
        out_files.append(str(main_journey_shadow_file))

    _dr_out = str(
        context.get("step3_deep_research_results")
        or context.get("deep_research_results")
        or step3_dr_text
        or step2_dr_text
        or ""
    ).strip()
    return {
        "agent_guidelines": guidelines_payload,
        "agent_observations": observations_payload,
        "glossary_master": glossary_payload,
        "refined_main_sop": refined_sop,
        "child_journey_blueprint": blueprint_doc,
        "context_element_blueprint": context_element_doc,
        "main_journey_shadow": main_journey_shadow,
        "deep_research_results": _dr_out,
        "step3_deep_research_results": _dr_out,
        "output_files": out_files,
        "metadata": {
            "guidelines_count": len((guidelines_payload or {}).get("agent_guidelines", []) or []),
            "observations_count": len((observations_payload or {}).get("agent_observations", []) or []),
            "glossary_terms_count": len((glossary_payload or {}).get("terms", []) or []),
            "dehardcode_policy": {
                "step3_guardrail_mode": step3_guardrail_mode,
                "guidelines_fallback_used": guidelines_fallback_used,
                "observations_fallback_used": observations_fallback_used,
                "glossary_fallback_used": glossary_fallback_used,
            },
            "debate_artifact_file": str(debate_file),
            "step3_sop_debate": context.get("step3_sop_debate") or {
                "mode": debate_payload.get("mode"),
                "llm_calls": int(debate_payload.get("llm_calls") or 0),
            },
            "step3_journey_graph_repair": context.get("step3_journey_graph_repair") or {},
            "removed_vague_guidelines_count": len(removed_vague_guidelines),
            "fallback_info": {
                "guidelines_fallback_used": guidelines_fallback_used,
                "glossary_fallback_used": glossary_fallback_used,
                "observations_fallback_used": observations_fallback_used,
            },
            "step3_refined_main_sop_quality": quality_report,
            "step3_journey_contract_quality": context.get(
                "step3_journey_contract_quality"
            ) or {},
            "relation_mapping": relation_audit,
            "context_signal_catalog": context_signal_meta,
            "child_journey_blueprint": blueprint_meta,
            "context_element_blueprint": context_element_meta,
            "deep_research_chars": len(_dr_out),
            "repair_mode": repair_mode,
            "step3_repair_request": repair_request if repair_mode else {},
            "step3_repair_audit": step3_repair_audit if repair_mode else {},
        },
    }

