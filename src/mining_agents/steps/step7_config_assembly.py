#!/usr/bin/env python3
"""
step7_config_assembly.py
文件格式: Python 源码

Step 7（v2）: Parlant 配置组装
- 整合step3-step6的文件，按parlant目录结构重组
- 生成主journey的sop.json和sop_guidelines.json
- 建立父子journey链接关系
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import shutil
import traceback
import json
import re
from datetime import datetime
from json_repair import repair_json

from ..utils.file_utils import write_markdown, write_json
from ..utils.logger import logger


def _derive_agent_id(text: str) -> str:
    """生成简短英文 agent_id"""
    raw = (text or "").strip()
    low = raw.lower()
    tokens: list[str] = []
    
    if "日本共荣" in raw or "共荣" in raw:
        tokens.append("kyoroei")
    elif "日本" in raw:
        tokens.append("japan")
    
    if "保险" in raw or "insurance" in low:
        tokens.append("insurance")
    
    if "挽留" in raw or "续保" in raw or "retention" in low:
        tokens.append("retention")
    
    import hashlib
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8] if raw else "unknown"
    base = "_".join([t for t in tokens if t]) or "parlant_agent"
    agent_id = f"{base}_{digest}" if base == "parlant_agent" else base
    
    agent_id = re.sub(r"[^a-z0-9_]+", "_", agent_id.lower()).strip("_")
    return (agent_id[:32] or "parlant_agent")


def _derive_main_journey_name(text: str) -> str:
    """生成主journey名称"""
    raw = (text or "").strip()
    low = raw.lower()
    tokens: list[str] = []
    
    if "日本共荣" in raw or "共荣" in raw:
        tokens.append("kyoroei")
    elif "日本" in raw:
        tokens.append("japan")
    
    if "保险" in raw or "insurance" in low:
        tokens.append("insurance")
    
    if "挽留" in raw or "续保" in raw or "retention" in low:
        tokens.append("retention")
    
    base = "_".join([t for t in tokens if t]) or "main"
    main_name = f"{base}_main"
    main_name = re.sub(r"[^a-z0-9_]+", "_", main_name.lower()).strip("_")
    return (main_name[:48] or "main_journey")


def _normalize_agent_package_slug(raw: str) -> str:
    """将用户输入规范为 agents/ 下目录可用的 slug（小写、下划线、最长 32）。

    纯中文或符号会先尝试拼音转写，仍无法得到合法片段时使用 sha1 前缀兜底，
    以便 API 传入中文 agentName 时仍可生成路径安全的目录名。
    """
    import hashlib

    s = (raw or "").strip()
    if not s:
        raise ValueError("agent 包目录名不能为空")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", s)
    slug = re.sub(r"_+", "_", slug).strip("_").lower()
    if not slug:
        try:
            from pypinyin import lazy_pinyin

            py = lazy_pinyin(s)
            ascii_basis = "_".join(py) if py else ""
        except Exception:
            ascii_basis = ""
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_basis)
        slug = re.sub(r"_+", "_", slug).strip("_").lower()
    if not slug:
        digest = hashlib.sha1(s.encode("utf-8")).hexdigest()[:12]
        slug = f"agent_{digest}"
    slug = slug[:32].rstrip("_")
    if not slug:
        raise ValueError("agent 包目录名规范化后为空，请调整")
    return slug


def _to_ascii_slug(raw: str, fallback: str = "item", max_len: int = 64) -> str:
    """输出仅包含英文/数字/下划线的路径安全片段。"""
    s = (raw or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    if not s:
        s = fallback
    return s[:max_len].rstrip("_") or fallback


def _resolve_agent_directory_name(context: Dict[str, Any]) -> tuple[str, bool]:
    """
    确定 parlant_agent_config/agents/<name>/ 中的 name。

    Returns:
        (agent_name, from_explicit): from_explicit 表示来自 CLI/context 显式指定。
    """
    raw = context.get("agent_package_name")
    if raw is not None and str(raw).strip():
        name = _normalize_agent_package_slug(str(raw))
        return name, True
    return _derive_agent_id(context.get("business_desc", "")), False


def _infer_target_market(business_desc: str, primary_language: str) -> str:
    text = (business_desc or "").lower()
    if primary_language == "en-US":
        if "auto" in text or "car" in text or "vehicle" in text:
            return "Prospective and existing automotive customers in outbound sales funnels."
        if "medical" in text or "hospital" in text or "health" in text:
            return "Patients and caregivers seeking healthcare services and appointment support."
        if "bank" in text or "finance" in text or "loan" in text:
            return "Retail and SME financial customers needing product guidance and service support."
        return "Target users aligned with the described business scenario."
    if "汽车" in business_desc:
        return "汽车外呼营销场景下的潜在购车客户与存量客户"
    if "医疗" in business_desc or "医院" in business_desc:
        return "医疗服务咨询、预约与就诊相关用户"
    if "金融" in business_desc or "银行" in business_desc:
        return "金融产品咨询与业务办理相关客群"
    return "与当前业务描述匹配的目标客群"


def _infer_primary_use_case(business_desc: str, primary_language: str) -> str:
    text = (business_desc or "").lower()
    if primary_language == "en-US":
        if "auto" in text or "car" in text or "vehicle" in text:
            return "Identify customer needs, handle objections compliantly, and guide next-step conversion actions."
        if "medical" in text or "hospital" in text or "health" in text:
            return "Support patient inquiry triage, appointment guidance, and compliant care-service communication."
        if "bank" in text or "finance" in text or "loan" in text:
            return "Provide compliant financial guidance, clarify product eligibility, and assist next-step actions."
        return "Deliver compliant and structured customer interaction aligned with business goals."
    if "汽车" in business_desc:
        return "在合规前提下完成需求识别、异议处理与下一步转化引导"
    if "医疗" in business_desc or "医院" in business_desc:
        return "完成医疗咨询分诊、预约流程引导与合规沟通"
    if "金融" in business_desc or "银行" in business_desc:
        return "完成金融需求澄清、风险提示与业务办理引导"
    return "围绕业务目标提供结构化、合规化客服流程支持"


def _build_runtime_variables(primary_language: str) -> List[dict]:
    if primary_language == "en-US":
        return [
            {"title": "customer_intent_stage", "description": "Current funnel stage inferred from user signals."},
            {"title": "objection_type", "description": "Primary objection category, e.g. price/timing/trust."},
            {"title": "opt_out_requested", "description": "Whether the customer requested do-not-contact."},
            {"title": "compliance_risk_level", "description": "Risk level for current interaction."},
            {"title": "next_action", "description": "Agreed next step, e.g. follow_up/send_material/close."},
        ]
    return [
        {"title": "customer_intent_stage", "description": "客户当前意向阶段（认知/评估/决策）"},
        {"title": "objection_type", "description": "客户主要异议类型（价格/时机/信任等）"},
        {"title": "opt_out_requested", "description": "客户是否明确提出退订或不再联系"},
        {"title": "compliance_risk_level", "description": "当前对话合规风险等级"},
        {"title": "next_action", "description": "当前约定的下一步动作（回访/发资料/结束）"},
    ]


def _build_retrievers(primary_language: str) -> List[dict]:
    if primary_language == "en-US":
        return [
            {
                "id": "retriever_product_catalog",
                "title": "Product Catalog Retriever",
                "description": "Retrieve product/model specs, configurations, and key highlights.",
            },
            {
                "id": "retriever_policy_knowledge",
                "title": "Policy Knowledge Retriever",
                "description": "Retrieve compliance disclosures, approved scripts, and policy boundaries.",
            },
        ]
    return [
        {
            "id": "retriever_product_catalog",
            "title": "产品资料检索器",
            "description": "检索产品型号、配置与卖点信息",
        },
        {
            "id": "retriever_policy_knowledge",
            "title": "合规知识检索器",
            "description": "检索合规披露、审批话术与政策边界",
        },
    ]


def _make_tool_impl_placeholder(tool_name: str) -> str:
    return f"""#!/usr/bin/env python3
# -*- coding: utf-8 -*-
\"\"\"
Auto-generated placeholder tool implementation.
\"\"\"

from __future__ import annotations

from typing import Any, Dict


async def run_tool(input_payload: Dict[str, Any]) -> Dict[str, Any]:
    return {{
        "implemented": False,
        "tool_name": "{tool_name}",
        "reason": "placeholder implementation generated by step7 config assembly",
        "input": input_payload,
    }}
"""


def _extract_tool_name(tool_meta: dict, fallback: str) -> str:
    tools = tool_meta.get("tools", [])
    if isinstance(tools, list) and tools and isinstance(tools[0], dict):
        return str(tools[0].get("tool_name") or fallback)
    return fallback


def _load_json_file(path: Path) -> tuple[dict | None, str | None]:
    """加载JSON文件"""
    try:
        raw = path.read_text(encoding="utf-8")
        return repair_json(raw, return_objects=True), None
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _ensure_list(x):
    """确保返回列表"""
    if isinstance(x, list):
        return x
    if x is None:
        return []
    return [x]


def _normalize_term_text(text: str) -> str:
    """术语文本规范化，用于去重。"""
    s = (text or "").strip().lower()
    s = re.sub(r"\s+", "", s)
    return s


def _merge_term_synonyms(base: dict, incoming: dict) -> None:
    """合并同名术语同义词，保序去重。"""
    base_syn = _ensure_list(base.get("synonyms", []))
    in_syn = _ensure_list(incoming.get("synonyms", []))
    merged: List[str] = []
    seen = set()
    for item in base_syn + in_syn:
        v = str(item).strip()
        if not v:
            continue
        k = _normalize_term_text(v)
        if k in seen:
            continue
        seen.add(k)
        merged.append(v)
    base["synonyms"] = merged


def _build_main_journey_sop(
    main_backbone: dict,
    main_journey_name: str,
    branch_journey_map: Dict[str, List[str]],
    edge_journey_map: Dict[str, List[str]],
) -> dict:
    """
    构建主journey的sop.json
    
    Args:
        main_backbone: Step2生成的主SOP主干
        main_journey_name: 主journey名称
        branch_journey_map: node_id -> list of branch journey names
        edge_journey_map: node_id -> list of edge journey names
    
    Returns:
        主journey的sop.json内容
    """
    sop_id = main_backbone.get("sop_id", f"{main_journey_name}_sop")
    nodes = main_backbone.get("main_sop_nodes", [])
    
    sop_states = []
    for idx, node in enumerate(nodes):
        node_id = node.get("node_id", f"node_{idx:03d}")
        node_name = node.get("node_name", node_id)
        instruction = node.get("instruction") or node.get("node_key_info") or ""
        exit_condition = node.get("exit_condition") or ""
        if not exit_condition:
            exit_condition = "完成当前节点目标并满足进入下一节点的条件"
        
        branch_names = branch_journey_map.get(node_id, [])
        edge_names = edge_journey_map.get(node_id, [])
        
        child_journeys = []
        for bn in branch_names:
            child_journeys.append({
                "journey_type": "branch",
                "journey_name": bn,
                "trigger": f"在[{node_name}]节点触发分支场景",
            })
        for en in edge_names:
            child_journeys.append({
                "journey_type": "edge",
                "journey_name": en,
                "trigger": f"在[{node_name}]节点触发边缘场景",
            })
        
        next_idx = idx + 1
        transitions = []
        if next_idx < len(nodes):
            next_node_id = nodes[next_idx].get("node_id", f"node_{next_idx:03d}")
            transitions.append({
                "target_state_id": next_node_id,
                "condition": "正常流程推进",
            })
        
        state = {
            "state_id": node_id,
            "state_name": node_name,
            "state_type": "chat",
            "instruction": instruction,
            "exit_condition": exit_condition,
            "transitions": transitions,
            "child_journeys": child_journeys,
        }
        
        if idx == len(nodes) - 1:
            state["is_end_state"] = True
            state["transitions"] = []
        
        sop_states.append(state)
    
    return {
        "sop_id": sop_id,
        "sop_type": "main",
        "sop_title": f"{main_journey_name} 主流程",
        "sop_description": "主SOP主干流程，包含分支和边缘场景链接",
        "sop_states": sop_states,
        "frozen": main_backbone.get("frozen", True),
        "frozen_at": main_backbone.get("frozen_at", datetime.now().isoformat()),
    }


def _build_main_journey_guidelines(
    main_journey_name: str,
    global_guidelines: Optional[dict],
) -> dict:
    """
    构建主journey的sop_guidelines.json
    主journey引用全局规则，不生成专属规则
    """
    return {
        "sop_id": f"{main_journey_name}_sop",
        "sop_title": f"{main_journey_name} 主流程规则",
        "remark": "主Journey引用全局规则，不生成专属规则",
        "sop_canned_responses": [],
        "sop_scoped_guidelines": [],
        "global_guideline_reference": "01_agent_rules/agent_guidelines.json",
    }


def _add_parent_link_to_journey(
    sop_data: dict,
    parent_sop_id: str,
    parent_node_id: str,
    is_edge_case: bool = False,
) -> dict:
    """
    为子journey添加父journey链接
    """
    sop_data["parent_sop_id"] = parent_sop_id
    sop_data["parent_state_id"] = parent_node_id
    # Backward compatibility: if old field exists in source payload, drop it to avoid ambiguity.
    if "parent_node_id" in sop_data:
        del sop_data["parent_node_id"]
    if is_edge_case:
        sop_data["is_edge_case"] = True
    return sop_data


def _fix_branch_sop_transitions(sop_data: dict) -> dict:
    """
    修复分支SOP的transitions字段
    确保每个state都有正确的transitions字段
    """
    sop_states = sop_data.get("sop_states", [])
    if not sop_states:
        return sop_data
    
    fixed_states = []
    for idx, state in enumerate(sop_states):
        if not isinstance(state, dict):
            fixed_states.append(state)
            continue
        
        state_id = state.get("state_id", f"state_{idx}")
        
        if "transitions" not in state or not state.get("transitions"):
            transitions = []
            next_idx = idx + 1
            if next_idx < len(sop_states):
                next_state = sop_states[next_idx]
                if isinstance(next_state, dict):
                    next_state_id = next_state.get("state_id", f"state_{next_idx}")
                    condition = state.get("condition", "正常流程推进")
                    transitions.append({
                        "target_state_id": next_state_id,
                        "condition": condition,
                    })
            
            if state.get("is_end_state") is True:
                transitions = []
            
            state["transitions"] = transitions
        
        fixed_states.append(state)
    
    sop_data["sop_states"] = fixed_states
    return sop_data


async def step7_config_assembly_handler(context: Dict[str, Any], orchestrator) -> Dict[str, Any]:
    logger.info("Step 7(v2): config assembly started - integrating previous step outputs")
    output_dir = Path(context.get("output_dir", "./output/step7_config_assembly"))
    output_dir.mkdir(parents=True, exist_ok=True)
    log_dir = Path(context.get("step_log_dir", output_dir / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    msg_dir = Path(context.get("step_message_archive_dir", output_dir / "message_archive"))
    msg_dir.mkdir(parents=True, exist_ok=True)
    step_log_file = log_dir / "step7_config_assembly.log"
    archive_file = msg_dir / "step7_config_assembly_messages.jsonl"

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

    _append_log("Step7 started")
    _append_archive("input_loaded", {"output_dir": str(output_dir)})

    try:
        output_base = Path(context.get("output_base_dir", output_dir.parent))
        
        # Step1 在 v2 中产出主 SOP 主干；保留旧目录兼容历史产物。
        step1_dir = output_base / "step1_objective_alignment_main_sop"
        step2_legacy_dir = output_base / "step2_objective_alignment_main_sop"
        step3_dir = output_base / "step3_global_rules_and_glossary"
        step4_dir = output_base / "step4_user_profile"
        step5_dir = output_base / "step5_branch_sop_parallel"
        step6_dir = output_base / "step6_edge_cases"
        step_extract_dir = output_base / "step_extract_canned_obs"
        
        if not step3_dir.exists():
            raise ValueError(f"Step3输出目录不存在: {step3_dir}")
        if not step4_dir.exists():
            raise ValueError(f"Step4输出目录不存在: {step4_dir}")
        
        agent_name, agent_name_explicit = _resolve_agent_directory_name(context)
        if agent_name_explicit:
            logger.info(f"Step7: 使用显式指定的 agent 包目录名: {agent_name}")
        else:
            logger.info(f"Step7: 使用业务描述推导的 agent 包目录名: {agent_name}")
        primary_language = context.get("primary_language", "zh-CN")
        supported_languages = context.get("supported_languages", [primary_language])
        main_journey_name = _derive_main_journey_name(context.get("business_desc", ""))
        
        parlant_root = output_base / "parlant_agent_config"
        if parlant_root.exists():
            shutil.rmtree(parlant_root)
        agent_root = parlant_root / "agents" / agent_name
        (agent_root / "00_agent_base").mkdir(parents=True, exist_ok=True)
        (agent_root / "01_agent_rules").mkdir(parents=True, exist_ok=True)
        (agent_root / "02_journeys").mkdir(parents=True, exist_ok=True)
        (agent_root / "03_tools").mkdir(parents=True, exist_ok=True)
        
        assembled_files: List[str] = []
        integration_issues: List[str] = []
        
        global_guidelines_data = None
        step3_global_guidelines = step3_dir / "agent_guidelines.json"
        if step3_global_guidelines.exists():
            data, err = _load_json_file(step3_global_guidelines)
            if err:
                integration_issues.append(f"Step3全局规则加载失败: {err}")
            else:
                global_guidelines_data = data
                rules_out = agent_root / "01_agent_rules" / "agent_guidelines.json"
                rules_out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(rules_out))
        else:
            integration_issues.append(f"Step3全局规则文件不存在: {step3_global_guidelines}")

        all_canned_responses: List[dict] = []
        
        global_canned_file = step_extract_dir / "global_canned_responses.json"
        if global_canned_file.exists():
            data, err = _load_json_file(global_canned_file)
            if err:
                integration_issues.append(f"提取步骤全局canned responses加载失败: {err}")
            else:
                cr_list = data.get("agent_canned_responses", [])
                if isinstance(cr_list, list):
                    all_canned_responses.extend(cr_list)
                target = agent_root / "01_agent_rules" / "agent_canned_responses.json"
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
                _append_log(f"Loaded global canned responses from extraction step: {len(cr_list)} items")
        else:
            step3_canned = step3_dir / "agent_canned_responses.json"
            if step3_canned.exists():
                data, err = _load_json_file(step3_canned)
                if err:
                    integration_issues.append(f"Step3全局话术加载失败: {err}")
                else:
                    cr_list = data.get("agent_canned_responses", [])
                    if isinstance(cr_list, list):
                        all_canned_responses.extend(cr_list)
                    target = agent_root / "01_agent_rules" / "agent_canned_responses.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    _append_log(f"Loaded global canned responses from step3: {len(cr_list)} items")

        global_obs_file = step_extract_dir / "global_observations.json"
        if global_obs_file.exists():
            data, err = _load_json_file(global_obs_file)
            if err:
                integration_issues.append(f"提取步骤全局observations加载失败: {err}")
            else:
                target = agent_root / "01_agent_rules" / "agent_observations.json"
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
                _append_log(f"Loaded global observations from extraction step")
        else:
            step3_observations = step3_dir / "agent_observations.json"
            if step3_observations.exists():
                data, err = _load_json_file(step3_observations)
                if err:
                    integration_issues.append(f"Step3全局observation加载失败: {err}")
                else:
                    target = agent_root / "01_agent_rules" / "agent_observations.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    _append_log(f"Loaded global observations from step3")

        step4_profiles = step4_dir / "agent_user_profiles.json"
        if step4_profiles.exists():
            data, err = _load_json_file(step4_profiles)
            if err:
                integration_issues.append(f"Step4用户画像加载失败: {err}")
            else:
                target = agent_root / "00_agent_base" / "agent_user_profiles.json"
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
        else:
            integration_issues.append(f"Step4用户画像文件不存在: {step4_profiles}")

        # 加载并合并glossary（Step3主术语库 + Step5子分支术语库）
        step3_glossary_master = step3_dir / "step3_glossary_master.json"
        all_glossary_terms = []
        glossary_agent_id = "japan_kyoei_insurance_outbound_retention_agent"
        glossary_remark = "支撑日本共荣保险外呼营销场景中挂断挽留、产品转化及合规管控的核心术语体系"
        
        if step3_glossary_master.exists():
            data, err = _load_json_file(step3_glossary_master)
            if err:
                integration_issues.append(f"Step3术语库加载失败: {err}")
            else:
                if isinstance(data, dict):
                    glossary_agent_id = data.get("agent_id", glossary_agent_id)
                    glossary_remark = data.get("remark", glossary_remark)
                    step3_terms = _ensure_list(data.get("terms", []))
                    all_glossary_terms.extend(step3_terms)
                    _append_log(f"Loaded {len(step3_terms)} terms from Step3 glossary")
        else:
            integration_issues.append(f"Step3术语库文件不存在: {step3_glossary_master}")
        
        # 收集Step5子分支的glossary术语
        step5_glossary_terms = []
        if step5_dir.exists():
            for glossary_file in step5_dir.rglob("step5_glossary_*.json"):
                data, err = _load_json_file(glossary_file)
                if err:
                    continue
                if isinstance(data, dict) and not data.get("skipped"):
                    terms = _ensure_list(data.get("terms", []))
                    if terms:
                        step5_glossary_terms.extend(terms)
                        _append_log(f"Loaded {len(terms)} terms from {glossary_file.name}")
        
        # 合并术语并去重（优先基于术语内容，避免跨步骤 term_id 不同导致重复）
        seen_term_ids = set()
        seen_content_keys = set()
        merged_terms = []
        for term in all_glossary_terms + step5_glossary_terms:
            if not isinstance(term, dict):
                continue

            term_name = str(term.get("name", "")).strip()
            term_desc = str(term.get("description", "")).strip()
            name_key = _normalize_term_text(term_name)
            content_key = name_key or f"desc:{_normalize_term_text(term_desc)}"

            if content_key and content_key in seen_content_keys:
                # 同内容术语：尽量合并同义词到首次出现项
                for existing in merged_terms:
                    existing_name_key = _normalize_term_text(str(existing.get("name", "")))
                    if existing_name_key == name_key and name_key:
                        _merge_term_synonyms(existing, term)
                        break
                continue

            term_id = str(term.get("term_id", "")).strip()
            if term_id and term_id in seen_term_ids:
                continue

            if term_id:
                seen_term_ids.add(term_id)
            else:
                term["term_id"] = f"kyoei_term_{len(merged_terms) + 1:03d}"
            if content_key:
                seen_content_keys.add(content_key)
            merged_terms.append(term)
        
        # 重新编号所有术语
        for i, term in enumerate(merged_terms, start=1):
            term["term_id"] = f"kyoei_term_{i:03d}"
        
        # 写入合并后的glossary
        merged_glossary = {
            "agent_id": glossary_agent_id,
            "remark": glossary_remark,
            "terms": merged_terms,
        }
        (agent_root / "00_agent_base" / "glossary").mkdir(parents=True, exist_ok=True)
        glossary_target = agent_root / "00_agent_base" / "glossary" / "glossary_master.json"
        glossary_target.write_text(json.dumps(merged_glossary, ensure_ascii=False, indent=2), encoding="utf-8")
        assembled_files.append(str(glossary_target))
        _append_log(f"Merged glossary written with {len(merged_terms)} total terms")
        
        branch_journey_map: Dict[str, List[str]] = {}
        edge_journey_map: Dict[str, List[str]] = {}
        
        main_backbone = context.get("main_sop_backbone") if isinstance(context.get("main_sop_backbone"), dict) else None
        main_backbone_source = "context.main_sop_backbone" if main_backbone else ""
        if not main_backbone:
            main_backbone_candidates = [
                step1_dir / "main_sop_backbone.json",
                step1_dir / "step2_main_sop_backbone.json",
                step2_legacy_dir / "main_sop_backbone.json",
                step2_legacy_dir / "step2_main_sop_backbone.json",
                step3_dir / "step3_refined_main_sop.json",
            ]
            for candidate in main_backbone_candidates:
                if not candidate.exists():
                    continue
                loaded, err = _load_json_file(candidate)
                if err:
                    integration_issues.append(f"主SOP主干加载失败: {candidate}: {err}")
                    continue
                if isinstance(loaded, dict) and loaded.get("main_sop_nodes"):
                    main_backbone = loaded
                    main_backbone_source = str(candidate)
                    break
            if not main_backbone:
                integration_issues.append("主SOP主干不存在，跳过主Journey生成")
            else:
                _append_log(f"Loaded main backbone from: {main_backbone_source}")
        # 若 Step3 存在精化后的主SOP，使用其 node_key_info/exit_condition 对主干进行语义补全。
        refined_main_file = step3_dir / "step3_refined_main_sop.json"
        if main_backbone and refined_main_file.exists():
            refined_data, refined_err = _load_json_file(refined_main_file)
            if refined_err:
                integration_issues.append(f"Step3精化主SOP加载失败: {refined_err}")
            elif isinstance(refined_data, dict):
                refined_nodes = _ensure_list(refined_data.get("main_sop_nodes"))
                refined_by_id = {
                    str(n.get("node_id") or "").strip(): n
                    for n in refined_nodes
                    if isinstance(n, dict) and str(n.get("node_id") or "").strip()
                }
                merged_nodes: List[dict] = []
                for node in _ensure_list(main_backbone.get("main_sop_nodes")):
                    if not isinstance(node, dict):
                        continue
                    node_id = str(node.get("node_id") or "").strip()
                    refined_node = refined_by_id.get(node_id, {})
                    merged = dict(node)
                    if refined_node:
                        if refined_node.get("node_key_info") and not merged.get("node_key_info"):
                            merged["node_key_info"] = refined_node.get("node_key_info")
                        if refined_node.get("exit_condition"):
                            merged["exit_condition"] = refined_node.get("exit_condition")
                        if not merged.get("instruction") and refined_node.get("node_key_info"):
                            merged["instruction"] = refined_node.get("node_key_info")
                    merged_nodes.append(merged)
                if merged_nodes:
                    main_backbone["main_sop_nodes"] = merged_nodes
        
        if step5_dir.exists():
            step5_json_files = sorted([p for p in step5_dir.rglob("*.json") if p.is_file()])
            for src in step5_json_files:
                data, err = _load_json_file(src)
                if err:
                    integration_issues.append(f"{src}: JSON无效: {err}")
                    continue
                name = src.stem
                if name.startswith("step5_journeys_"):
                    key = name.removeprefix("step5_journeys_") or "branch"
                    
                    # 检查是否被模型跳过，如果跳过则不创建分支目录
                    if data.get("skipped_by_model") is True or data.get("skipped") is True:
                        skip_reason = data.get("skip_reason", data.get("reason", "模型判断该节点不需要二级分支"))
                        _append_log(f"Skipping branch directory for {key}: {skip_reason}")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    journey_name = f"branch_{node_name_for_dir}"
                    
                    if main_backbone and main_backbone.get("sop_id"):
                        data = _add_parent_link_to_journey(
                            data,
                            parent_sop_id=main_backbone.get("sop_id", f"{main_journey_name}_sop"),
                            parent_node_id=key,
                            is_edge_case=False,
                        )
                    
                    data = _fix_branch_sop_transitions(data)
                    
                    target = agent_root / "02_journeys" / journey_name / "sop.json"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    
                    node_id = key
                    if node_id not in branch_journey_map:
                        branch_journey_map[node_id] = []
                    branch_journey_map[node_id].append(journey_name)
                    
                elif name.startswith("step5_guidelines_"):
                    key = name.removeprefix("step5_guidelines_") or "branch"
                    
                    # 检查是否被模型跳过，如果跳过则跳过处理
                    if data.get("skipped") is True:
                        _append_log(f"Skipping guidelines file for {key}: marked as skipped by model")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    journey_name = f"branch_{node_name_for_dir}"
                    journey_dir = agent_root / "02_journeys" / journey_name
                    journey_dir.mkdir(parents=True, exist_ok=True)
                    
                    sop_crs = data.get("sop_canned_responses", [])
                    sop_gl = data.get("sop_scoped_guidelines", [])
                    
                    guidelines_payload = {
                        "sop_id": data.get("sop_id", f"{journey_name}_sop"),
                        "sop_title": data.get("sop_title", f"{journey_name} 二级分支 Journey"),
                        "remark": data.get("remark", "Step5 生成：二级分支局部 guidelines（sop_only）"),
                        "sop_scoped_guidelines": sop_gl,
                    }
                    target = journey_dir / "sop_guidelines.json"
                    target.write_text(json.dumps(guidelines_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                    
                    extracted_canned_file = step_extract_dir / "local_canned_responses" / f"sop_canned_responses_{key}.json"
                    if extracted_canned_file.exists():
                        ext_data, ext_err = _load_json_file(extracted_canned_file)
                        if not ext_err and isinstance(ext_data, dict):
                            ext_crs = ext_data.get("sop_canned_responses", [])
                            if isinstance(ext_crs, list) and len(ext_crs) > 0:
                                cr_target = journey_dir / "sop_canned_responses.json"
                                cr_target.write_text(json.dumps(ext_data, ensure_ascii=False, indent=2), encoding="utf-8")
                                assembled_files.append(str(cr_target))
                                _append_log(f"Loaded sop_canned_responses from extraction step: {cr_target} ({len(ext_crs)} items)")
                    elif isinstance(sop_crs, list) and len(sop_crs) > 0:
                        cr_payload = {
                            "sop_id": data.get("sop_id", f"{journey_name}_sop"),
                            "sop_title": data.get("sop_title", f"{journey_name} 二级分支 Journey"),
                            "remark": f"{journey_name} SOP专属模板话术",
                            "sop_canned_responses": sop_crs,
                        }
                        cr_target = journey_dir / "sop_canned_responses.json"
                        cr_target.write_text(json.dumps(cr_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(cr_target))
                        _append_log(f"Generated sop_canned_responses from step5: {cr_target} ({len(sop_crs)} items)")
                elif name.startswith("sop_observations_"):
                    key = name.removeprefix("sop_observations_") or "branch"
                    
                    # 检查是否被模型跳过，如果跳过则跳过处理
                    if isinstance(data, dict) and data.get("skipped") is True:
                        _append_log(f"Skipping observations file for {key}: marked as skipped by model")
                        continue
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    journey_name = f"branch_{node_name_for_dir}"
                    
                    extracted_obs_file = step_extract_dir / "local_observations" / f"sop_observations_{key}.json"
                    if extracted_obs_file.exists():
                        ext_data, ext_err = _load_json_file(extracted_obs_file)
                        if not ext_err and isinstance(ext_data, dict):
                            if "sop_id" not in ext_data:
                                ext_data["sop_id"] = ext_data.get("sop_id", f"{journey_name}_sop")
                            target = agent_root / "02_journeys" / journey_name / "sop_observations.json"
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_text(json.dumps(ext_data, ensure_ascii=False, indent=2), encoding="utf-8")
                            assembled_files.append(str(target))
                            _append_log(f"Loaded sop_observations from extraction step: {target}")
                    else:
                        obs_payload = data
                        if isinstance(data, dict):
                            if "sop_id" not in data:
                                obs_payload = {
                                    "sop_id": data.get("sop_id", f"{journey_name}_sop"),
                                    "sop_title": data.get("sop_title", f"{journey_name} 二级分支 Journey"),
                                    "sop_observations": data.get("sop_observations", []),
                                }
                        target = agent_root / "02_journeys" / journey_name / "sop_observations.json"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(json.dumps(obs_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(target))
                elif name.startswith("step5_tools_"):
                    if data.get("skipped") is True:
                        _append_log(f"Skipping tools file {name}: marked as skipped")
                        continue
                    key = name.removeprefix("step5_tools_") or "tool"
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    target = agent_root / "03_tools" / f"step5_{node_name_for_dir}" / "tool_meta.json"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
                elif name.startswith("step5_glossary_"):
                    if data.get("skipped") is True:
                        _append_log(f"Skipping glossary file {name}: marked as skipped")
                        continue
                    (agent_root / "00_agent_base" / "glossary").mkdir(parents=True, exist_ok=True)
                    key = name.removeprefix("step5_glossary_") or "branch"
                    
                    # 使用有意义的命名：节点名称+序号
                    node_name_for_dir = _to_ascii_slug(key, fallback="node")
                    
                    target = agent_root / "00_agent_base" / "glossary" / f"step5_{node_name_for_dir}.json"
                    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                    assembled_files.append(str(target))
        else:
            integration_issues.append(f"Step5输出目录不存在: {step5_dir}")

        step3_json_files = sorted([p for p in step3_dir.rglob("*.json") if p.is_file()])
        
        for src in step3_json_files:
            data, err = _load_json_file(src)
            if err:
                integration_issues.append(f"{src}: JSON无效: {err}")
                continue
            
            name = src.stem
            if name in ("agent_guidelines", "step3_glossary_master"):
                continue
            if name.startswith("step3_journeys_"):
                journey_name = name.removeprefix("step3_journeys_") or "journey"
                target = agent_root / "02_journeys" / journey_name / "sop.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(data, dict) and "journeys" in data:
                    journeys = _ensure_list(data.get("journeys"))
                    data = journeys[0] if journeys else {}
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
            elif name.startswith("step3_guidelines_"):
                journey_name = name.removeprefix("step3_guidelines_") or "journey"
                target = agent_root / "02_journeys" / journey_name / "sop_guidelines.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(data, dict) and "sop_scoped_guidelines" not in data:
                    if "guidelines" in data:
                        data = {
                            "sop_id": f"{journey_name}_sop_001",
                            "sop_scoped_guidelines": _ensure_list(data.get("guidelines")),
                        }
                elif isinstance(data, list):
                    data = {
                        "sop_id": f"{journey_name}_sop_001",
                        "sop_scoped_guidelines": _ensure_list(data),
                    }
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
            elif name.startswith("step3_tools_"):
                tool_name = name.removeprefix("step3_tools_") or "tool"
                target = agent_root / "03_tools" / tool_name / "tool_meta.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
            elif name.startswith("step3_glossary_"):
                (agent_root / "00_agent_base" / "glossary").mkdir(parents=True, exist_ok=True)
                glossary_name = name.removeprefix("step3_glossary_") or "glossary"
                target = agent_root / "00_agent_base" / "glossary" / f"{glossary_name}.json"
                target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                assembled_files.append(str(target))
        
        if step6_dir.exists():
            step6_sops_file = step6_dir / "step6_edge_case_sops.json"
            if step6_sops_file.exists():
                edge_sops, err = _load_json_file(step6_sops_file)
                if err:
                    integration_issues.append(f"Step6边缘场景加载失败: {err}")
                elif isinstance(edge_sops, list):
                    for idx, sop in enumerate(edge_sops):
                        if not isinstance(sop, dict):
                            continue
                        sop_id = str(sop.get("sop_id") or f"edge_journey_{idx + 1}")
                        journey_name = re.sub(r"[^a-zA-Z0-9_\-]+", "_", sop_id).strip("_") or "edge_journey"
                        
                        parent_node_id = sop.get("parent_node_id", "")
                        if main_backbone and main_backbone.get("sop_id"):
                            sop = _add_parent_link_to_journey(
                                sop,
                                parent_sop_id=main_backbone.get("sop_id", f"{main_journey_name}_sop"),
                                parent_node_id=parent_node_id,
                                is_edge_case=True,
                            )
                        
                        sop = _fix_branch_sop_transitions(sop)
                        
                        target = agent_root / "02_journeys" / journey_name / "sop.json"
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_text(json.dumps(sop, ensure_ascii=False, indent=2), encoding="utf-8")
                        assembled_files.append(str(target))
                        
                        if parent_node_id:
                            if parent_node_id not in edge_journey_map:
                                edge_journey_map[parent_node_id] = []
                            edge_journey_map[parent_node_id].append(journey_name)
        
        if main_backbone:
            main_journey_sop = _build_main_journey_sop(
                main_backbone,
                main_journey_name,
                branch_journey_map,
                edge_journey_map,
            )
            main_journey_dir = agent_root / "02_journeys" / main_journey_name
            main_journey_dir.mkdir(parents=True, exist_ok=True)
            
            main_sop_file = main_journey_dir / "sop.json"
            main_sop_file.write_text(json.dumps(main_journey_sop, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled_files.append(str(main_sop_file))
            _append_log(f"Generated main journey sop: {main_sop_file}")
            
            main_guidelines = _build_main_journey_guidelines(main_journey_name, global_guidelines_data)
            main_guidelines_file = main_journey_dir / "sop_guidelines.json"
            main_guidelines_file.write_text(json.dumps(main_guidelines, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled_files.append(str(main_guidelines_file))
            _append_log(f"Generated main journey guidelines: {main_guidelines_file}")
        else:
            integration_issues.append("主SOP主干不存在，跳过主Journey生成")
        
        metadata_out = agent_root / "00_agent_base" / "agent_metadata.json"
        target_market = _infer_target_market(context.get("business_desc", ""), primary_language)
        primary_use_case = _infer_primary_use_case(context.get("business_desc", ""), primary_language)
        tone = "Professional, empathetic, and compliance-first." if primary_language == "en-US" else "专业、真诚、合规优先"
        runtime_variables = _build_runtime_variables(primary_language)
        retrievers = _build_retrievers(primary_language)

        metadata_payload = {
            "agent_id": f"{agent_name}_001",
            "agent_name": agent_name,
            "agent_description": (context.get("business_desc") or "")[:300],
            "target_market": target_market,
            "primary_use_case": primary_use_case,
            "tone": tone,
            "default_language": primary_language,
            "supported_languages": supported_languages,
            "runtime_enabled": True,
            "runtime_binding_name": f"{agent_name}_runtime",
            "status": "active",
            "default_priority": 5,
            "conversation_timeout": 3600,
            "playground_port": 8801,
            "variables": runtime_variables,
            "remark": "Generated by mining_agents step7 config_assembly",
        }
        metadata_out.write_text(json.dumps(metadata_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assembled_files.append(str(metadata_out))

        semantic_out = agent_root / "00_agent_base" / "agent_semantic.json"
        semantic_payload = {
            "agent_id": f"{agent_name}_001",
            "journey": {
                "description": primary_use_case,
            },
            "retrievers": retrievers,
            "variables": runtime_variables,
            "remark": "Semantic summary for runtime and design alignment",
        }
        semantic_out.write_text(json.dumps(semantic_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assembled_files.append(str(semantic_out))
        
        observability_out = agent_root / "00_agent_base" / "agent_observability.json"
        observability_payload = {
            "agent_id": f"{agent_name}_001",
            "observability": {
                "enabled": True,
                "track_metrics": ["response_time", "resolution_rate", "fallback_rate"],
                "log_level": "INFO",
            },
        }
        observability_out.write_text(json.dumps(observability_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        assembled_files.append(str(observability_out))
        
        if all_canned_responses:
            seen_ids = set()
            unique_canned_responses = []
            for cr in all_canned_responses:
                cr_id = cr.get("canned_response_id", "")
                if cr_id and cr_id not in seen_ids:
                    seen_ids.add(cr_id)
                    unique_canned_responses.append(cr)
            
            canned_responses_out = agent_root / "01_agent_rules" / "agent_canned_responses.json"
            canned_responses_payload = {
                "agent_id": f"{agent_name}_001",
                "remark": f"{agent_name} Agent专属全局模板话术，跨所有SOP生效",
                "agent_canned_responses": unique_canned_responses,
            }
            canned_responses_out.write_text(json.dumps(canned_responses_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            assembled_files.append(str(canned_responses_out))
            _append_log(f"Generated agent canned responses: {canned_responses_out} ({len(unique_canned_responses)} items)")

        # Ensure each tool directory has a minimal implementation placeholder.
        for tool_meta_file in (agent_root / "03_tools").rglob("tool_meta.json"):
            try:
                tool_data, _ = _load_json_file(tool_meta_file)
                tool_data = tool_data or {}
                tool_name = _extract_tool_name(tool_data, fallback=tool_meta_file.parent.name)
                impl_file = tool_meta_file.parent / "tool_impl.py"
                if not impl_file.exists():
                    impl_file.write_text(_make_tool_impl_placeholder(tool_name), encoding="utf-8")
                    assembled_files.append(str(impl_file))
            except Exception as e:
                integration_issues.append(f"tool_impl placeholder generate failed: {tool_meta_file}: {type(e).__name__}: {e}")
        
        assembly_report_lines = [
            "# Step 7: 配置组装报告",
            "",
            f"- 时间: {datetime.now().isoformat()}",
            f"- 输出目录: `{parlant_root}`",
            f"- Agent: `{agent_name}`",
            f"- 主Journey: `{main_journey_name}`",
            f"- 整合文件数: {len(assembled_files)}",
            f"- 问题数: {len(integration_issues)}",
            "",
            "## 整合来源",
            "",
            f"- Step1目录: `{step1_dir}`",
            f"- Step2(兼容旧目录): `{step2_legacy_dir}`",
            f"- Step3目录: `{step3_dir}`",
            f"- Step4目录: `{step4_dir}`",
            f"- Step5目录: `{step5_dir if step5_dir.exists() else '不存在'}`",
            f"- Step6目录: `{step6_dir if step6_dir.exists() else '不存在'}`",
            "",
            "## Journey链接关系",
            "",
            f"- 主Journey: `{main_journey_name}`",
            f"- 分支Journey数: {sum(len(v) for v in branch_journey_map.values())}",
            f"- 边缘Journey数: {sum(len(v) for v in edge_journey_map.values())}",
            "",
            "## 整合产物",
            "",
        ] + [f"- `{p}`" for p in assembled_files]
        
        if integration_issues:
            assembly_report_lines.extend([
                "",
                "## 整合问题",
                "",
            ] + [f"- {x}" for x in integration_issues])
        
        step7_report = output_dir / "step7_assembly_report.md"
        write_markdown("\n".join(assembly_report_lines) + "\n", str(step7_report))
        
        _append_archive(
            "output_written",
            {
                "assembled_files_count": len(assembled_files),
                "integration_issues_count": len(integration_issues),
                "parlant_root": str(parlant_root),
                "agent_name": agent_name,
                "agent_name_explicit": agent_name_explicit,
                "main_journey_name": main_journey_name,
                "branch_journey_count": sum(len(v) for v in branch_journey_map.values()),
                "edge_journey_count": sum(len(v) for v in edge_journey_map.values()),
            },
        )
        _append_log("Step7 completed")

        # Step8（配置组装）返工门控：
        # - 支持按整合问题数量触发回跳（默认回 Step5）
        sys_cfg = (context.get("config") or {}) if isinstance(context.get("config"), dict) else {}
        gate_cfg = (sys_cfg.get("step8_assembly_gate", {}) or {})
        gate_enabled = bool(gate_cfg.get("enabled", True))
        max_issues = int(gate_cfg.get("max_integration_issues", 0))
        rework_restart_step = int(gate_cfg.get("rework_restart_step", 5))
        max_rework_rounds = int(gate_cfg.get("max_rework_rounds", 1))
        rework_required = bool(gate_enabled and len(integration_issues) > max_issues)
        
        return {
            "output_files": [str(step7_report), str(parlant_root)] + assembled_files,
            "parlant_config_package": str(parlant_root),
            "metadata": {
                "step": 8,
                "agent_name": agent_name,
                "agent_name_explicit": agent_name_explicit,
                "main_journey_name": main_journey_name,
                "assembled_files_count": len(assembled_files),
                "integration_issues_count": len(integration_issues),
                "rework_required": rework_required,
                "rework_restart_step": rework_restart_step,
                "max_rework_rounds": max_rework_rounds,
                "rework_reason": (
                    f"Step8 assembly issues too many: {len(integration_issues)} > {max_issues}"
                    if rework_required
                    else ""
                ),
            },
        }
    except Exception as e:
        _append_log(f"Step7 failed: {type(e).__name__}: {e}")
        _append_archive(
            "error",
            {"error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc()},
        )
        raise
