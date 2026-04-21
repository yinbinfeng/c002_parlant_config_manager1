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
from pathlib import Path
from typing import Any, Dict
import os
import re
import asyncio
import json

from json_repair import repair_json

from ..utils.logger import logger
from ..utils.business_context import scenario_block_markdown
from ..utils.guideline_quality import filter_vague_guidelines
from ..utils.clarification_answers_parser import clarification_payload_to_flat_map


def _lock_refined_main_sop_to_seed(
    refined_sop: Dict[str, Any],
    seed_backbone: Dict[str, Any],
) -> Dict[str, Any]:
    """锁定主SOP语义：保留 Step1/输入SOP 的节点标题与顺序，仅增强节点细节字段。

    目标：
    - 节点数量与顺序严格对齐 seed_backbone.main_sop_nodes
    - node_id / node_name 强制沿用 seed（避免业务语义偏移）
    - node_key_info / exit_condition 优先使用重生成结果（允许增强）
    """
    seed_nodes = (seed_backbone or {}).get("main_sop_nodes") or []
    if not isinstance(seed_nodes, list) or not seed_nodes:
        return refined_sop

    refined_nodes = (refined_sop or {}).get("main_sop_nodes") or []
    if not isinstance(refined_nodes, list):
        refined_nodes = []

    merged_nodes = []
    for idx, seed_node in enumerate(seed_nodes):
        seed_node = seed_node if isinstance(seed_node, dict) else {}
        refined_node = refined_nodes[idx] if idx < len(refined_nodes) and isinstance(refined_nodes[idx], dict) else {}
        merged_nodes.append(
            {
                "node_id": seed_node.get("node_id", f"node_{idx+1:03d}"),
                "node_name": seed_node.get("node_name", f"node_{idx+1:03d}"),
                "node_key_info": (
                    refined_node.get("node_key_info")
                    or seed_node.get("node_key_info")
                    or ""
                ),
                "exit_condition": (
                    refined_node.get("exit_condition")
                    or seed_node.get("exit_condition")
                    or ""
                ),
            }
        )

    locked = dict(refined_sop or {})
    locked["main_sop_nodes"] = merged_nodes
    return locked


def _build_guidelines_fallback(business_desc: str) -> Dict[str, Any]:
    """Fallback生成基础guidelines。
    
    当Agent执行失败时，使用模板填空模式生成基础guidelines。
    """
    logger.warning("【FALLBACK】Step3使用fallback生成全局规则")
    
    scene_hint = "业务咨询"
    m = re.search(r"(保险|医疗|电商|客服|预约|理赔|投诉|退货|改签|营销)", business_desc or "")
    if m:
        scene_hint = m.group(1)
    
    return {
        "agent_id": "agent_001",
        "agent_name": "fallback_agent",
        "remark": f"Step3 fallback生成（{scene_hint}场景），未经过Agent定制化",
        "fallback_source": "template_fill_mode",
        "fallback_warning": "此全局规则由fallback模板生成，未根据业务特点深度定制",
        "agent_guidelines": [
            {
                "guideline_id": "global_greeting_001",
                "scope": "global",
                "condition": "会话开始，用户发起对话",
                "action": f"友好问候，确认{scene_hint}咨询意图，告知客服身份",
                "priority": 10,
                "composition_mode": "FLUID",
                "bind_canned_response_ids": [],
                "exclusions": [],
                "dependencies": [],
            },
            {
                "guideline_id": "global_clarification_002",
                "scope": "global",
                "condition": "用户意图不清晰或信息不足",
                "action": "使用开放式问题收集关键信息，避免预设答案引导",
                "priority": 8,
                "composition_mode": "FLUID",
                "bind_canned_response_ids": [],
                "exclusions": [],
                "dependencies": [],
            },
            {
                "guideline_id": "global_compliance_003",
                "scope": "global",
                "condition": "涉及敏感信息或合规要求",
                "action": "提供合规披露，说明信息用途，获取必要授权",
                "priority": 9,
                "composition_mode": "FLUID",
                "bind_canned_response_ids": [],
                "exclusions": [],
                "dependencies": [],
            },
            {
                "guideline_id": "global_closure_004",
                "scope": "global",
                "condition": "用户表示结束会话或问题已解决",
                "action": "总结关键结论，提供后续指引，礼貌结束",
                "priority": 7,
                "composition_mode": "FLUID",
                "bind_canned_response_ids": [],
                "exclusions": [],
                "dependencies": [],
            },
            {
                "guideline_id": "global_escalation_005",
                "scope": "global",
                "condition": "用户强烈投诉或要求人工服务",
                "action": "真诚道歉，提供升级渠道，确保用户知情",
                "priority": 10,
                "composition_mode": "FLUID",
                "bind_canned_response_ids": [],
                "exclusions": [],
                "dependencies": [],
            },
        ],
    }


def _build_glossary_fallback(business_desc: str, language: str) -> Dict[str, Any]:
    """Fallback生成基础术语库。"""
    import re
    logger.warning("【FALLBACK】Step3使用fallback生成术语库")
    
    scene_hint = "业务咨询"
    m = re.search(r"(保险|医疗|电商|客服|预约|理赔|投诉|退货|改签|营销)", business_desc or "")
    if m:
        scene_hint = m.group(1)
    
    term_desc = (
        f"Core term for the current {scene_hint} service context"
        if language == "en-US"
        else f"本次对话涉及的{scene_hint}业务场景"
    )
    return {
        "agent_id": "agent_001",
        "remark": f"Step3 fallback术语库（{scene_hint}场景）",
        "fallback_source": "template_fill_mode",
        "terms": [
            {
                "term_id": "term_001",
                "name": scene_hint,
                "description": term_desc,
                "synonyms": [],
                "language": language,
            },
        ],
    }


def _build_observations_fallback(business_desc: str) -> Dict[str, Any]:
    """Fallback生成全局observation。
    
    Observation是只有condition没有action的guideline，用于建立规则之间的依赖关系。
    """
    import re
    logger.warning("【FALLBACK】Step3使用fallback生成全局observation")
    
    scene_hint = "业务咨询"
    m = re.search(r"(保险|医疗|电商|客服|预约|理赔|投诉|退货|改签|营销)", business_desc or "")
    if m:
        scene_hint = m.group(1)
    
    prefix = "global"
    return {
        "agent_id": "agent_001",
        "remark": f"Step3 fallback全局观测（{scene_hint}场景），作为规则依赖的前置条件",
        "fallback_source": "template_fill_mode",
        "agent_observations": [
            {
                "observation_id": f"{prefix}_obs_user_angry_001",
                "condition": f"用户表达不满、愤怒、抱怨，使用负面情绪词汇（如投诉、没用、生气），在{scene_hint}场景中表现出不耐烦",
                "remark": "观测用户是否处于负面情绪状态，用于后续安抚规则的依赖",
            },
            {
                "observation_id": f"{prefix}_obs_user_requests_human_001",
                "condition": f"用户要求转人工、找客服、对自动回复不满意、要求真人对接，在{scene_hint}场景中明确要求人工服务",
                "remark": "观测用户是否有转人工需求，用于后续转人工规则的依赖",
            },
            {
                "observation_id": f"{prefix}_obs_user_intent_unclear_001",
                "condition": f"用户意图不清晰、需求模糊、无法确定具体目标，在{scene_hint}场景中表达不明确",
                "remark": "观测用户意图是否清晰。用于后续澄清规则的依赖",
            },
            {
                "observation_id": f"{prefix}_obs_user_refuse_001",
                "condition": f"用户明确拒绝、表示不需要、要求停止，在{scene_hint}场景中表达拒绝意向",
                "remark": "观测用户是否有拒绝意向。用于后续挽留或结束规则的依赖",
            },
        ],
    }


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


async def step3_global_guidelines_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 3(v2): generating global guidelines (agent-level)")
    mock_mode = bool(context.get("mock_mode", True))
    primary_language = context.get("primary_language", "zh-CN")
    supported_languages = context.get("supported_languages", [primary_language])
    sys_cfg = ((context.get("config") or {}).get("system_config") or getattr(orchestrator, "config", {}).get("system_config", {}) or {})
    guideline_quality_policy = (sys_cfg.get("guideline_quality", {}) or {})

    # 回填 Step1（主 SOP）与 Step2（需求澄清）产物
    output_base_dir = Path(context.get("output_base_dir", Path(context.get("output_dir", "./output")).parent))
    main_sop_dir = output_base_dir / "step1_objective_alignment_main_sop"
    clar_dir = output_base_dir / "step2_requirement_clarification"
    step2_dr_text = ""
    main_sop_markdown = ""
    clarification_answers_flat: Dict[str, str] = {}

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

    # 强制读取 Step1 人工确认的 main_sop.md（优先于 json）
    main_sop_md_path = main_sop_dir / "main_sop.md"
    if main_sop_md_path.exists():
        try:
            main_sop_markdown = main_sop_md_path.read_text(encoding="utf-8").strip()
            if main_sop_markdown:
                logger.info(f"Step3 注入 Step1 main_sop.md: {main_sop_md_path}")
        except Exception as e:
            logger.warning(f"Step3 读取 main_sop.md 失败: {e}")

    # 强制读取 Step2 人工澄清答案 json
    answers_path = clar_dir / "step2_clarification_answers.json"
    if answers_path.exists():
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
    deep_research_tool = (
        orchestrator.get_tool("deep_research")
        if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
        else None
    )
    if deep_research_tool is not None:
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

    # v2 Step3: GlobalRulesAgent + GlossaryAgent（可选并行）
    await orchestrator.initialize_agent(agent_type="GlobalRulesAgent", agent_name="GlobalRulesAgent")
    await orchestrator.initialize_agent(agent_type="GlossaryAgent", agent_name="GlossaryAgent")
    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="CoordinatorAgent")
    except Exception:
        pass

    agent_ctx = {
        "business_desc": context.get("business_desc", ""),
        "business_scenario": context.get("business_scenario", "") or "",
        "structured_requirements": context.get("structured_requirements", {}),
        "step1_structured_requirements": context.get("structured_requirements", {}),
        "core_goal": context.get("core_goal", context.get("business_desc", "")[:200]),
        "industry": context.get("industry", "通用"),
        "global_objective": context.get("global_objective", ""),
        "main_sop_backbone": context.get("main_sop_backbone", {}),
        "main_sop_markdown": main_sop_markdown,
        "clarification_answers": clarification_answers_flat,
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
    }

    glossary_ctx = {
        "business_desc": context.get("business_desc", ""),
        "business_scenario": context.get("business_scenario", "") or "",
        "step2_atomic_tasks": context.get("atomic_tasks", context.get("step2_atomic_tasks", [])) or [],
        "atomic_tasks": context.get("atomic_tasks", []) or [],
        "step1_structured_requirements": context.get("structured_requirements", {}),
        "structured_requirements": context.get("structured_requirements", {}),
        "core_goal": context.get("core_goal", context.get("business_desc", "")[:200]),
        "industry": context.get("industry", "通用"),
        "mock_mode": context.get("mock_mode", True),
        "glossary_name": "master",
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        "primary_language": primary_language,
        "supported_languages": supported_languages,
        "deep_research_results": step2_dr_text or context.get("deep_research_results", "") or "",
        "main_sop_markdown": main_sop_markdown,
        "clarification_answers": clarification_answers_flat,
    }

    # 可选并行：GlobalRulesAgent ‖ GlossaryAgent
    concurrency_cfg = ((context.get("config") or {}).get("concurrency") or getattr(orchestrator, "config", {}).get("system_config", {}).get("concurrency", {}) or {})
    enable_parallel = bool(concurrency_cfg.get("enable_step3_globalrules_glossary_parallel", False))
    
    business_desc = context.get("business_desc", "")
    guidelines_fallback_used = False
    glossary_fallback_used = False
    
    try:
        if enable_parallel:
            logger.info("Step3: running GlobalRulesAgent and GlossaryAgent in parallel (config enabled)")
            result, glossary_result = await asyncio.gather(
                orchestrator.execute_agent(
                    agent_name="GlobalRulesAgent",
                    task="基于宏观目标与业务描述生成精简的全局 Guideline（Parlant格式），并输出 Deep Research 依据",
                    context=agent_ctx,
                ),
                orchestrator.execute_agent(
                    agent_name="GlossaryAgent",
                    task="基于宏观目标与业务描述生成全局术语库（Parlant Glossary 格式），并输出 Deep Research 依据",
                    context=glossary_ctx,
                ),
            )
        else:
            result = await orchestrator.execute_agent(
                agent_name="GlobalRulesAgent",
                task="基于宏观目标与业务描述生成精简的全局 Guideline（Parlant格式），并输出 Deep Research 依据",
                context=agent_ctx,
            )
            glossary_result = await orchestrator.execute_agent(
                agent_name="GlossaryAgent",
                task="基于宏观目标与业务描述生成全局术语库（Parlant Glossary 格式），并输出 Deep Research 依据",
                context=glossary_ctx,
            )
    except Exception as e:
        logger.warning(f"Step3 Agent执行失败: {e}，使用fallback策略")
        result = None
        glossary_result = None

    global_rules = (result or {}).get("global_rules", {})
    # 兼容：agent 可能直接返回 dict（少一层包装）
    if isinstance(global_rules, dict) and ("agent_guidelines" in global_rules or "agent_id" in global_rules):
        guidelines_payload = global_rules
    else:
        guidelines_payload = result.get("global_rules", global_rules) if isinstance(result, dict) else {}
    
    # 检查guidelines是否有效，无效则使用fallback
    if not guidelines_payload or not isinstance(guidelines_payload, dict):
        logger.warning("Step3全局规则生成失败，使用fallback模板")
        guidelines_payload = _build_guidelines_fallback(business_desc)
        guidelines_fallback_used = True
    elif not guidelines_payload.get("agent_guidelines"):
        logger.warning("Step3全局规则缺少agent_guidelines，使用fallback模板")
        guidelines_payload = _build_guidelines_fallback(business_desc)
        guidelines_fallback_used = True

    # 过滤 condition 模糊不可判定的 guideline
    raw_global_guidelines = guidelines_payload.get("agent_guidelines", []) or []
    filtered_global_guidelines, removed_vague_guidelines = filter_vague_guidelines(
        raw_global_guidelines,
        policy=guideline_quality_policy,
    )
    if removed_vague_guidelines:
        logger.warning(
            "Step3过滤模糊condition全局guideline: removed=%d",
            len(removed_vague_guidelines),
        )
    if len(filtered_global_guidelines) == 0:
        logger.warning("Step3过滤后全局guideline为空，使用fallback最小规则兜底")
        fallback_payload = _build_guidelines_fallback(business_desc)
        filtered_global_guidelines = fallback_payload.get("agent_guidelines", []) or []
    # 控制全局 guideline 数量不超过 5（与接口设计约束对齐）
    if len(filtered_global_guidelines) > 5:
        logger.warning("Step3全局guideline数量=%d，已截断为5", len(filtered_global_guidelines))
        filtered_global_guidelines = filtered_global_guidelines[:5]
    guidelines_payload["agent_guidelines"] = filtered_global_guidelines
    
    if guidelines_fallback_used:
        logger.warning("【FALLBACK】Step3全局规则使用了fallback模板")

    guidelines_file = output_dir / "agent_guidelines.json"

    guidelines_file.write_text(json.dumps(guidelines_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Step2 → Step3：可选的全局 canned responses（随全局 guideline 一并输出）
    canned_payload = context.get("step2_canned_responses") or {}
    canned_file = output_dir / "agent_canned_responses.json"
    if isinstance(canned_payload, dict) and (canned_payload.get("agent_canned_responses") or []):
        canned_file.write_text(json.dumps(canned_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Glossary master（强制落盘为固定文件名，便于后续步骤引用）
    glossary_payload = (glossary_result or {}).get("glossary_terms", (glossary_result or {}).get("glossary", {}))
    if not isinstance(glossary_payload, dict):
        glossary_payload = {}
    
    # 检查glossary是否有效，无效则使用fallback
    if not glossary_payload or not glossary_payload.get("terms"):
        logger.warning("Step3术语库生成失败，使用fallback模板")
        glossary_payload = _build_glossary_fallback(business_desc, primary_language)
        glossary_fallback_used = True
    
    if glossary_fallback_used:
        logger.warning("【FALLBACK】Step3术语库使用了fallback模板")
    
    glossary_master_file = output_dir / "step3_glossary_master.json"
    glossary_master_file.write_text(json.dumps(glossary_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 生成全局 observation（用于建立规则依赖关系）
    observations_payload = None
    observations_fallback_used = False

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

    # 如果 agent 没有生成 observations，使用 fallback
    if not observations_payload or not isinstance(observations_payload, dict):
        logger.warning("Step3全局observation生成失败，使用fallback模板")
        observations_payload = _build_observations_fallback(business_desc)
        observations_fallback_used = True
    
    if observations_fallback_used:
        logger.warning("【FALLBACK】Step3全局observation使用了fallback模板")
    
    observations_file = output_dir / "agent_observations.json"
    observations_file.write_text(json.dumps(observations_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Step3 多 Agent 辩论：围绕 Step1/Step2 + DR 产物提出主SOP优化意见，作为重生成主SOP的输入。
    debate_payload: Dict[str, Any] = {
        "expert_view": {},
        "user_advocate_view": {},
        "compliance_view": {},
        "consensus": {},
    }
    debate_file = output_dir / "step3_sop_debate.json"
    if not mock_mode:
        try:
            global_agent = orchestrator.agents.get("GlobalRulesAgent")
            glossary_agent = orchestrator.agents.get("GlossaryAgent")
            coordinator_agent = orchestrator.agents.get("CoordinatorAgent")
            if global_agent and glossary_agent:
                expert_prompt = (
                    "你是资深流程专家。请基于业务描述、主SOP与澄清问答，提出主SOP优化建议。\n"
                    "仅输出JSON对象：{\"focus\":[],\"risks\":[],\"proposed_node_changes\":[],\"notes\":\"\"}\n\n"
                    f"业务描述: {context.get('business_desc', '')}\n"
                    f"{scenario_block_markdown(context.get('business_scenario', '') or '')}\n"
                    f"主SOP:\n{main_sop_markdown}\n"
                    f"澄清问答:\n{json.dumps(clarification_answers_flat, ensure_ascii=False)}\n"
                    f"DeepResearch:\n{(step3_dr_text or step2_dr_text)[:3000]}"
                )
                user_prompt = (
                    "你是客户体验倡导者。请从用户理解成本、接受度、对话顺滑度出发，给出主SOP优化建议。\n"
                    "仅输出JSON对象：{\"focus\":[],\"pain_points\":[],\"proposed_node_changes\":[],\"notes\":\"\"}\n\n"
                    f"业务描述: {context.get('business_desc', '')}\n"
                    f"{scenario_block_markdown(context.get('business_scenario', '') or '')}\n"
                    f"主SOP:\n{main_sop_markdown}\n"
                    f"澄清问答:\n{json.dumps(clarification_answers_flat, ensure_ascii=False)}\n"
                    f"DeepResearch:\n{(step3_dr_text or step2_dr_text)[:3000]}"
                )
                compliance_prompt = (
                    "你是合规与风险控制专家。请从监管、误导风险、可执行性出发，给出主SOP优化建议。\n"
                    "仅输出JSON对象：{\"focus\":[],\"risk_controls\":[],\"proposed_node_changes\":[],\"notes\":\"\"}\n\n"
                    f"业务描述: {context.get('business_desc', '')}\n"
                    f"{scenario_block_markdown(context.get('business_scenario', '') or '')}\n"
                    f"主SOP:\n{main_sop_markdown}\n"
                    f"澄清问答:\n{json.dumps(clarification_answers_flat, ensure_ascii=False)}\n"
                    f"DeepResearch:\n{(step3_dr_text or step2_dr_text)[:3000]}"
                )

                expert_text, user_text = await asyncio.gather(
                    global_agent.call_llm(expert_prompt, agent_ctx),
                    glossary_agent.call_llm(user_prompt, glossary_ctx),
                )
                if coordinator_agent:
                    compliance_text = await coordinator_agent.call_llm(compliance_prompt, agent_ctx)
                else:
                    compliance_text = await global_agent.call_llm(compliance_prompt, agent_ctx)

                debate_payload["expert_view"] = _extract_json_obj_from_text(str(expert_text or ""))
                debate_payload["user_advocate_view"] = _extract_json_obj_from_text(str(user_text or ""))
                debate_payload["compliance_view"] = _extract_json_obj_from_text(str(compliance_text or ""))

                consensus_prompt = (
                    "请作为辩论主持人，综合三方意见形成可执行共识，用于重生成主SOP。\n"
                    "仅输出JSON对象：{\"must_keep\":[],\"must_change\":[],\"node_level_requirements\":[],\"global_constraints\":[]}\n\n"
                    f"专家观点: {json.dumps(debate_payload['expert_view'], ensure_ascii=False)}\n"
                    f"用户视角: {json.dumps(debate_payload['user_advocate_view'], ensure_ascii=False)}\n"
                    f"合规视角: {json.dumps(debate_payload['compliance_view'], ensure_ascii=False)}\n"
                )
                consensus_text = await (coordinator_agent or global_agent).call_llm(consensus_prompt, agent_ctx)
                debate_payload["consensus"] = _extract_json_obj_from_text(str(consensus_text or ""))
        except Exception as e:
            logger.warning(f"Step3 多Agent辩论生成失败，将回退到直接重生成: {e}")
    debate_file.write_text(json.dumps(debate_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # 生成 Step3 重生成 SOP（Parlant 主SOP骨架格式）
    refined_sop = context.get("main_sop_backbone", {}) if isinstance(context.get("main_sop_backbone", {}), dict) else {}
    expected_main_node_count = len((context.get("main_sop_backbone", {}) or {}).get("main_sop_nodes", []) or [])
    refined_sop_file = output_dir / "step3_refined_main_sop.json"
    refined_sop_md_file = output_dir / "step3_refined_main_sop.md"
    try:
        global_agent = orchestrator.agents.get("GlobalRulesAgent")
        if global_agent and not mock_mode:
            sop_prompt = (
                "你是一名流程设计专家。请基于以下输入重生成主SOP骨架（4-6节点，Parlant风格）。\n"
                "必须保留 node_id 连续性，并结合澄清答案优化 node_name/node_key_info/exit_condition。\n"
                "仅输出 JSON 对象，字段至少包含：sop_id, sop_type, main_sop_nodes。\n\n"
                f"【Step1 人工确认 main_sop.md】\n{main_sop_markdown}\n\n"
                f"【Step2 澄清答案】\n{json.dumps(clarification_answers_flat, ensure_ascii=False)}\n\n"
                f"【多Agent辩论结论】\n{json.dumps(debate_payload, ensure_ascii=False)}\n\n"
                f"【Deep Research】\n{(step3_dr_text or step2_dr_text)[:3000]}\n"
            )
            sop_text = await global_agent.call_llm(sop_prompt, agent_ctx)
            sop_obj = repair_json(str(sop_text or "").strip(), return_objects=True)
            if isinstance(sop_obj, dict) and isinstance(sop_obj.get("main_sop_nodes"), list):
                refined_sop = sop_obj
        if not refined_sop:
            refined_sop = {"sop_id": "main_sop_backbone_v2", "sop_type": "main", "main_sop_nodes": []}
    except Exception as e:
        logger.warning(f"Step3 重生成 SOP 失败，回退到 Step1 backbone: {e}")
        if not refined_sop:
            refined_sop = {"sop_id": "main_sop_backbone_v2", "sop_type": "main", "main_sop_nodes": []}

    seed_backbone = (context.get("main_sop_backbone", {}) or {}) if isinstance(context.get("main_sop_backbone", {}), dict) else {}
    refined_nodes = (refined_sop.get("main_sop_nodes") or []) if isinstance(refined_sop, dict) else []
    if expected_main_node_count > 0 and isinstance(refined_nodes, list):
        if len(refined_nodes) > expected_main_node_count:
            logger.warning(
                "Step3 重生成主SOP节点数=%d，大于期望=%d，已截断保持一致",
                len(refined_nodes),
                expected_main_node_count,
            )
            refined_sop["main_sop_nodes"] = refined_nodes[:expected_main_node_count]
        elif len(refined_nodes) < expected_main_node_count:
            logger.warning(
                "Step3 重生成主SOP节点数=%d，小于期望=%d，回退使用Step1 backbone保持一致",
                len(refined_nodes),
                expected_main_node_count,
            )
            refined_sop["main_sop_nodes"] = (context.get("main_sop_backbone", {}) or {}).get("main_sop_nodes", []) or []

    # 业务语义强相关锁定：node_name / node_id 固定为输入SOP（Step1 seed）定义，
    # 防止 Step3 重生成时将主流程语义改写成其它业务形态。
    refined_sop = _lock_refined_main_sop_to_seed(refined_sop, seed_backbone)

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

    # 轻量存在性校验
    if not os.path.exists(guidelines_file):
        raise FileNotFoundError(f"Step3 guidelines file not written: {guidelines_file}")
    if not os.path.exists(glossary_master_file):
        raise FileNotFoundError(f"Step3 glossary master file not written: {glossary_master_file}")
    if not os.path.exists(observations_file):
        raise FileNotFoundError(f"Step3 observations file not written: {observations_file}")

    # Step3 合规校验（v2 要求：输出后进入 ComplianceCheckAgent）
    await orchestrator.initialize_agent(agent_type="ComplianceCheckAgent", agent_name="ComplianceCheckAgent")
    compliance_ctx = {
        "stage": "step3_global_guidelines",
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        "files": [
            str(guidelines_file),
            str(glossary_master_file),
            *( [str(canned_file)] if canned_file.exists() else [] ),
        ],
    }
    compliance_res = await orchestrator.execute_agent(
        agent_name="ComplianceCheckAgent",
        task="对 Step3 全局规则与术语库产物做合规与结构校验，一票否决不合格产物",
        context=compliance_ctx,
    )
    if isinstance(compliance_res, dict) and compliance_res.get("passed") is False:
        raise ValueError(f"Step3 compliance check failed: {((compliance_res.get('compliance_report') or {}).get('issues') or [])[:5]}")

    return {
        "agent_guidelines": guidelines_payload,
        "agent_observations": observations_payload,
        "glossary_master": glossary_payload,
        "refined_main_sop": refined_sop,
        "output_files": [
            str(guidelines_file),
            str(glossary_master_file),
            str(observations_file),
            str(debate_file),
            str(refined_sop_file),
            str(refined_sop_md_file),
            *( [str(canned_file)] if canned_file.exists() else [] ),
            *(((compliance_res or {}).get("output_files")) if isinstance(compliance_res, dict) else []),
        ],
        "metadata": {
            "guidelines_count": len((guidelines_payload or {}).get("agent_guidelines", []) or []),
            "observations_count": len((observations_payload or {}).get("agent_observations", []) or []),
            "glossary_terms_count": len((glossary_payload or {}).get("terms", []) or []),
            "debate_artifact_file": str(debate_file),
            "removed_vague_guidelines_count": len(removed_vague_guidelines),
            "fallback_info": {
                "guidelines_fallback_used": guidelines_fallback_used,
                "glossary_fallback_used": glossary_fallback_used,
                "observations_fallback_used": observations_fallback_used,
            },
        },
    }

