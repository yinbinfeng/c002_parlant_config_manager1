#!/usr/bin/env python3
"""
step4_user_profiles.py
文件格式: Python 源码

Step 4（v2）: 用户画像生成（可与 Step3 并行）
- 基于 Step2 的宏观目标（global_objective / core_goal）与业务描述
- 强制使用 Deep Research（由 UserProfileAgent 提示词约束）
- 输出工程化格式：agent_user_profiles.json
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict
import os
import json
import re

from json_repair import repair_json

from ..utils.logger import logger
from ..utils.clarification_answers_parser import clarification_payload_to_flat_map


def _infer_industry_and_scenario(
    business_desc: str,
    business_scenario: str,
    main_sop_markdown: str,
    clarification_answers_flat: Dict[str, Any],
) -> Dict[str, Any]:
    """从多源输入提取行业/场景证据，用于画像生成锚定。"""
    text_parts = [
        str(business_desc or ""),
        str(business_scenario or ""),
        str(main_sop_markdown or ""),
        " ".join([f"{k}:{v}" for k, v in (clarification_answers_flat or {}).items()]),
    ]
    corpus = " ".join(text_parts).lower()

    from ..utils.domain_lexicon import industry_infer_rules

    industry_rules = industry_infer_rules()
    scenario_rules = [
        ("retention", ["挽留", "续保", "流失", "retention", "churn"]),
        ("outbound_call", ["外呼", "电话营销", "回访", "outbound", "cold call"]),
        ("clarification", ["澄清", "clarification", "意图识别", "需求确认"]),
        ("complaint_handling", ["投诉", "不满", "complaint", "escalation"]),
        ("verification", ["核验", "身份验证", "verification", "kyc"]),
    ]

    def _score(rules):
        scored = []
        for label, kws in rules:
            hit = 0
            for kw in kws:
                if kw.lower() in corpus:
                    hit += 1
            if hit > 0:
                scored.append((label, hit))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored

    top_industries = _score(industry_rules)
    top_scenarios = _score(scenario_rules)

    return {
        "inferred_industry": top_industries[0][0] if top_industries else "generic",
        "inferred_scenarios": [x[0] for x in top_scenarios[:3]],
        "industry_evidence": top_industries[:3],
        "scenario_evidence": top_scenarios[:3],
    }


def _build_user_profiles_fallback(business_desc: str) -> Dict[str, Any]:
    """Fallback生成基础用户画像。
    
    只使用当前业务描述中的词作为场景锚点，避免在兜底路径注入固定行业模板。
    """
    logger.warning("【FALLBACK】Step4使用fallback生成用户画像")
    
    raw_desc = str(business_desc or "").strip()
    scene_hint = raw_desc[:24] if raw_desc else "当前业务"

    return {
        "agent_id": "fallback_agent_001",
        "remark": f"Step4 fallback用户画像（{scene_hint}场景），用于分支适配与个性化服务策略",
        "fallback_source": "template_fill_mode",
        "fallback_warning": "此用户画像由中性fallback模板生成，仅使用当前业务描述作为场景锚点",
        "user_segments": [
            {
                "segment_id": "time_sensitive_user",
                "segment_name": "时间敏感用户",
                "description": f"希望快速完成{scene_hint}相关事项，需要简洁确认和明确下一步",
                "definition": {"tags": ["time_sensitive_user"], "metadata_rules": {"response_preference": "brief"}},
                "behavior_patterns": ["催促处理", "要求简短说明", "希望直接进入下一步"],
                "preferred_journeys": [],
                "special_guidelines": [],
                "custom_variables": {"detail_level": "low", "pace_preference": "fast"},
            },
            {
                "segment_id": "needs_clarification",
                "segment_name": "需求未明确用户",
                "description": f"对{scene_hint}需求不清晰，需要结构化澄清",
                "definition": {"tags": ["needs_clarification"], "metadata_rules": {"intent_confidence": "low"}},
                "behavior_patterns": ["描述模糊", "无法确认办理目标", "需要解释选项差异"],
                "preferred_journeys": [],
                "special_guidelines": [],
                "custom_variables": {"detail_level": "medium", "needs_guided_questions": True},
            },
            {
                "segment_id": "value_seeker",
                "segment_name": "价值导向用户",
                "description": f"关注{scene_hint}的规则、成本、限制或可信度，需要透明说明",
                "definition": {"tags": ["value_seeker"], "metadata_rules": {"asks_for_rationale": True}},
                "behavior_patterns": ["比较不同方案", "关注条件限制", "要求解释依据"],
                "preferred_journeys": [],
                "special_guidelines": [],
                "custom_variables": {"detail_level": "high", "needs_evidence": True},
            },
        ],
        "personas": [
            {
                "persona_id": "persona_001",
                "persona_name": "时间紧张用户",
                "segment_id": "time_sensitive_user",
                "demographics": "忙碌的用户群体",
                "goals": f"尽快完成{scene_hint}相关事项",
                "pain_points": "对冗长流程反感",
                "behavior_patterns": ["催促", "只接受关键说明"],
                "typical_dialogues": ["我现在时间不多", "请直接告诉我下一步"],
                "parlant_mapping": {"tags": ["time_sensitive_user"], "variables": [], "journeys": [], "guidelines": []},
            },
            {
                "persona_id": "persona_002",
                "persona_name": "谨慎决策用户",
                "segment_id": "value_seeker",
                "demographics": "注重细节的用户群体",
                "goals": "了解完整信息后做决定",
                "pain_points": "担心信息不透明",
                "behavior_patterns": ["反复确认", "询问细节"],
                "typical_dialogues": ["能详细说明依据吗？", "有没有官方说明或后续凭证？"],
                "parlant_mapping": {"tags": ["value_seeker"], "variables": [], "journeys": [], "guidelines": []},
            },
        ],
    }


def _explicit_industry_label(context: Dict[str, Any], inferred_industry: str) -> str:
    raw = str(context.get("industry") or "").strip()
    if raw and raw not in {"通用", "generic", "Generic"}:
        return raw
    desc = f"{context.get('business_desc', '')} {context.get('business_scenario', '')}"
    if "银行" in desc or "开户" in desc or "账户" in desc:
        return "银行"
    return str(inferred_industry or "generic")


def _sanitize_user_profiles_for_business(user_profiles: Dict[str, Any], *, context: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(user_profiles, dict):
        return user_profiles
    out = json.loads(json.dumps(user_profiles, ensure_ascii=False))
    source_text = " ".join(
        str(x or "")
        for x in (
            context.get("industry"),
            context.get("industry_desc"),
            context.get("use_case"),
            context.get("use_case_desc"),
            context.get("business_desc"),
            context.get("business_scenario"),
        )
    )
    source_low = source_text.lower()
    replacements = {
        "insurance行业属性": "银行开户场景属性",
        "insurance行业": "银行业",
        "insurance": "banking",
    }
    # These words are allowed only when present in the actual request. They are
    # output filters, not generation templates.
    from ..utils.domain_lexicon import contamination_terms

    active_forbidden = [term for term in contamination_terms() if term not in source_text]

    def clean_value(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: clean_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean_value(v) for v in value]
        if not isinstance(value, str):
            return value
        s = value
        for old, new in replacements.items():
            if old.lower() not in source_low:
                s = s.replace(old, new)
        for term in active_forbidden:
            if term in s:
                s = s.replace(term, "当前业务")
        return s

    return clean_value(out)


async def step4_user_profiles_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 4(v2): generating user profiles (agent user segments + personas)")
    mock_mode = bool(context.get("mock_mode", True))

    # 回填 Step2 产物
    output_base_dir = Path(context.get("output_base_dir", Path(context.get("output_dir", "./output")).parent))
    step2_dir = output_base_dir / "step2_objective_alignment_main_sop"
    step2_result_file = step2_dir / "result.json"
    if step2_result_file.exists():
        step2_result = repair_json(step2_result_file.read_text(encoding="utf-8"), return_objects=True)
        context.setdefault("global_objective", step2_result.get("global_objective", ""))
        context.setdefault("core_goal", (step2_result.get("business_objectives") or {}).get("core_goal", ""))
        context.setdefault("main_sop_backbone", step2_result.get("main_sop_backbone", {}))
        context.setdefault("structured_requirements", step2_result.get("structured_requirements", {}))

    output_dir = Path(context.get("output_dir", "./output/step4_user_profile"))
    output_dir.mkdir(parents=True, exist_ok=True)

    # 读取可直接锚定业务语义的人工输入（Step1/Step2）
    step1_main_sop_md = output_base_dir / "step1_objective_alignment_main_sop" / "main_sop.md"
    main_sop_markdown = ""
    if step1_main_sop_md.exists():
        try:
            main_sop_markdown = step1_main_sop_md.read_text(encoding="utf-8")
        except Exception:
            main_sop_markdown = ""

    clarification_answers_flat: Dict[str, Any] = {}
    step2_answers_json = output_base_dir / "step2_requirement_clarification" / "step2_clarification_answers.json"
    if step2_answers_json.exists():
        try:
            answers_obj = repair_json(step2_answers_json.read_text(encoding="utf-8"), return_objects=True)
            if isinstance(answers_obj, dict):
                clarification_answers_flat = clarification_payload_to_flat_map(answers_obj)
        except Exception:
            clarification_answers_flat = {}

    industry_scenario_hints = _infer_industry_and_scenario(
        business_desc=str(context.get("business_desc", "") or ""),
        business_scenario=str(context.get("business_scenario", "") or ""),
        main_sop_markdown=main_sop_markdown,
        clarification_answers_flat=clarification_answers_flat,
    )
    inferred_industry = industry_scenario_hints.get("inferred_industry", "generic")
    inferred_scenarios = industry_scenario_hints.get("inferred_scenarios", []) or []
    effective_industry = _explicit_industry_label(context, str(inferred_industry))
    scenario_hint_text = "、".join(str(x) for x in inferred_scenarios[:3]) or "通用交互场景"

    # Deep Research（用于画像设计的依据；mock 模式下仍会返回 mock 报告文本）
    step4_dr_text = ""
    deep_research_tool = (
        orchestrator.get_tool("deep_research")
        if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
        else None
    )
    if deep_research_tool:
        try:
            business_desc_for_query = " ".join(str(context.get("business_desc", "")).split())
            q = (
                "你是用户画像研究员。请围绕该业务场景产出“可落地分群+persona”研究资料，"
                "重点包括：分群维度、行为信号、可判定标签、常见异议/痛点、合规边界。"
                f" 行业={effective_industry}；场景={scenario_hint_text}；业务描述={business_desc_for_query}"
            )
            report = await deep_research_tool.search(
                q,
                audit_output_dir=str(output_dir),
                caller_agent="Step4_UserProfiles",
                query_tag="step4_profiles",
            )
            step4_dr_text = str(report)
            reports_dir = output_dir / "step4_research_reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            (reports_dir / "report_01.md").write_text(step4_dr_text, encoding="utf-8")
        except Exception as e:
            logger.warning(f"Step4 deep research failed: {e}")

    if not step4_dr_text:
        dr_fallback = output_base_dir / "step2_objective_alignment_main_sop" / "deep_research_results.md"
        if dr_fallback.exists():
            try:
                step4_dr_text = dr_fallback.read_text(encoding="utf-8")
            except Exception:
                step4_dr_text = ""

    # Mock 模式：生成最小可用的画像配置，避免模型不稳定导致产物为空
    if mock_mode:
        logger.warning("【FALLBACK】Step4 mock_mode使用中性用户画像模板")
        payload = _build_user_profiles_fallback(context.get("business_desc", ""))
        payload["fallback_source"] = "mock_mode_neutral_template"
        payload["fallback_warning"] = "此用户画像由mock模式中性模板生成，仅使用当前业务描述作为场景锚点"

        profiles_file = output_dir / "agent_user_profiles.json"
        profiles_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "user_profiles": payload,
            "output_files": [str(profiles_file)],
            "metadata": {"segments_count": len(payload["user_segments"]), "personas_count": len(payload["personas"])},
        }

    await orchestrator.initialize_agent(agent_type="UserProfileAgent", agent_name="UserProfileAgent")

    agent_ctx = {
        "business_desc": context.get("business_desc", ""),
        "business_scenario": context.get("business_scenario", "") or "",
        "structured_requirements": context.get("structured_requirements", {}),
        "core_goal": context.get("core_goal", context.get("business_desc", "")[:200]),
        "industry": effective_industry,
        "global_objective": context.get("global_objective", ""),
        "main_sop_backbone": context.get("main_sop_backbone", {}),
        "mock_mode": context.get("mock_mode", True),
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        # Step4/Step2 检索正文：UserProfileAgent 优先直连 LLM，避免 ReAct 重复工具调用
        "deep_research_results": step4_dr_text or context.get("deep_research_results", "") or "",
        "main_sop_markdown": main_sop_markdown,
        "clarification_answers_flat": clarification_answers_flat,
        "inferred_industry": inferred_industry,
        "inferred_scenarios": inferred_scenarios,
        "industry_evidence": industry_scenario_hints.get("industry_evidence", []),
        "scenario_evidence": industry_scenario_hints.get("scenario_evidence", []),
    }

    fallback_used = False
    try:
        result = await orchestrator.execute_agent(
            agent_name="UserProfileAgent",
            task="基于宏观目标与业务描述生成用户分群与典型画像（Parlant工程化格式），数量适中、可用于分支适配",
            context=agent_ctx,
        )
    except Exception as e:
        logger.warning(f"Step4 Agent执行失败: {e}，使用fallback策略")
        result = None

    user_profiles = (result or {}).get("user_profiles", {})
    if not isinstance(user_profiles, dict) or not user_profiles.get("user_segments"):
        logger.warning("Step4用户画像生成失败，使用fallback模板")
        user_profiles = _build_user_profiles_fallback(context.get("business_desc", ""))
        fallback_used = True
    user_profiles = _sanitize_user_profiles_for_business(user_profiles, context=context)
    
    if fallback_used:
        logger.warning("【FALLBACK】Step4用户画像使用了fallback模板")

    profiles_file = output_dir / "agent_user_profiles.json"
    profiles_file.write_text(json.dumps(user_profiles, ensure_ascii=False, indent=2), encoding="utf-8")

    if not os.path.exists(profiles_file):
        raise FileNotFoundError(f"Step4 profiles file not written: {profiles_file}")

    # Step4 合规校验（v2 要求：输出后进入 ComplianceCheckAgent）
    await orchestrator.initialize_agent(agent_type="ComplianceCheckAgent", agent_name="ComplianceCheckAgent")
    compliance_ctx = {
        "stage": "step4_user_profiles",
        "output_dir": str(output_dir),
        "step_num": context.get("step_num"),
        "files": [str(profiles_file)],
    }
    compliance_res = await orchestrator.execute_agent(
        agent_name="ComplianceCheckAgent",
        task="对 Step4 用户画像产物做合规与结构校验，一票否决不合格产物",
        context=compliance_ctx,
    )
    from ..utils.compliance_gate import enforce_compliance_gate, sys_cfg_from_context

    enforce_compliance_gate(
        compliance_res if isinstance(compliance_res, dict) else None,
        stage="step4_user_profiles",
        sys_cfg=sys_cfg_from_context(context, orchestrator),
        context=context,
    )

    return {
        "user_profiles": user_profiles,
        "output_files": [
            str(profiles_file),
            *(((compliance_res or {}).get("output_files") or []) if isinstance(compliance_res, dict) else []),
        ],
        "metadata": {
            "segments_count": len((user_profiles or {}).get("user_segments", []) or []),
            "personas_count": len((user_profiles or {}).get("personas", []) or []),
            "fallback_info": {
                "fallback_used": fallback_used,
                "fallback_source": user_profiles.get("fallback_source") if fallback_used else None,
            },
        },
    }

