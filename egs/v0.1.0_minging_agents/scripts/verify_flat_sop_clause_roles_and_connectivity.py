#!/usr/bin/env python3
"""Flat SOP clause-role and deterministic connectivity regression."""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from src.mining_agents.steps.step7_config_assembly import (
    _apply_source_contract_branch_edges,
)
from src.mining_agents.steps.step3_global_guidelines import (
    _step3_state_machine_preflight,
)
from src.mining_agents.utils.main_sop_hierarchy_graph import (
    validate_main_journey_connectivity,
)
from src.mining_agents.utils.sop_clause_roles import is_constraint_only_node
from src.mining_agents.utils.sop_document_parser import parse_sop_document
from src.mining_agents.utils.parlant_resume_seed import (
    build_main_sop_backbone_from_markdown,
    build_main_sop_markdown_from_text,
)
from src.mining_agents.utils.sop_requirement_manifest import (
    build_requirement_manifest,
    validate_journey_contract,
)


CAR_SOP = """# Procedure\\
温暖问候并确认身份;系统化探询用户购车预算、用途场景、家庭结构、偏好倾向等核心需求维度;基于用户需求智能匹配岚途FREE、梦想家、追光等车型，推荐1-3款并说明核心优势;引导用户进入下一转化环节，例如预约试驾、获取报价或添加专属顾问，实现服务闭环

# Referance file:
无。
"""


BANK_SOP = """# Procedure\\
确认账户类型；收集客户画像；确认渠道意向并校验合法性；输出资格判定与材料清单；引导后续动作；确认客户理解后礼貌收尾；全局需严禁臆测虚构信息，关键信息必须使用标准话术，严格按画像收集、校验、检索、输出顺序执行，不得跳步，转人工须创建工单确保可追溯

# Referance file:
无。
"""


def _manifest(source: str):
    doc = parse_sop_document(source)
    manifest = build_requirement_manifest(
        source,
        source_mode="flat",
        nodes=doc.nodes,
        parse_diagnostics=doc.parse_diagnostics,
    )
    return doc, manifest


def verify_rule_block_becomes_guidelines() -> None:
    doc, manifest = _manifest(BANK_SOP)
    names = [str(node.get("node_name") or "") for node in doc.nodes]
    assert not any("全局需严禁" in name for name in names), names
    assert not any(is_constraint_only_node(node) for node in doc.nodes), doc.nodes

    excluded = doc.parse_diagnostics.get("excluded_constraint_nodes") or []
    assert len(excluded) == 1, excluded
    guidelines = [
        req for req in manifest.get("requirements") or [] if req.get("type") == "guideline"
    ]
    assert {req.get("guideline_scope") for req in guidelines} == {"global", "journey"}
    assert any("不得跳步" in str(req.get("text") or "") for req in guidelines)
    assert any("创建工单" in str(req.get("text") or "") for req in guidelines)


def verify_confirmed_markdown_and_raw_sop_keep_separate_roles() -> None:
    confirmed_markdown = """# Step1 主SOP（LLM 语义骨架）

## 1. 确认账户类型
- node_name: 确认账户类型
- node_id: `node_001`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 确认客户拟开立的账户类型。

## 2. 收集客户画像
- node_name: 收集客户画像
- node_id: `node_002`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 收集国籍、年龄及证件信息。
"""
    source_doc = parse_sop_document(confirmed_markdown)
    evidence_doc = parse_sop_document(BANK_SOP)
    diagnostics = {
        **source_doc.parse_diagnostics,
        "excluded_constraint_nodes": (
            (source_doc.parse_diagnostics.get("excluded_constraint_nodes") or [])
            + (evidence_doc.parse_diagnostics.get("excluded_constraint_nodes") or [])
        ),
    }
    markdown = build_main_sop_markdown_from_text(confirmed_markdown)
    backbone = build_main_sop_backbone_from_markdown(markdown)
    manifest = build_requirement_manifest(
        BANK_SOP,
        source_mode="flat",
        nodes=backbone.get("main_sop_nodes") or [],
        parse_diagnostics=diagnostics,
    )
    assert [
        node.get("node_name") for node in backbone.get("main_sop_nodes") or []
    ] == ["确认账户类型", "收集客户画像"]
    assert any(
        req.get("type") == "guideline" and "严禁臆测" in str(req.get("text") or "")
        for req in manifest.get("requirements") or []
    )


def verify_handoff_action_is_conditional_not_sequential() -> None:
    confirmed_markdown = """# Step1 主SOP（LLM 语义骨架）

## 1. 引导后续动作
- node_name: 引导后续动作
- node_id: `node_001`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 根据合法渠道引导客户完成后续申请。

## 2. 确认理解并收尾
- node_name: 确认理解并收尾
- node_id: `node_002`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 客户确认理解且无进一步疑问时礼貌收尾；客户仍无法完成或明确要求人工时进入工单转接。

## 3. 转人工与工单创建
- node_name: 转人工与工单创建
- node_id: `node_003`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 创建工单记录当前卡点，再转入人工服务。
"""
    doc = parse_sop_document(confirmed_markdown)
    manifest = build_requirement_manifest(
        "引导客户完成申请；确认客户理解并礼貌收尾",
        source_mode="flat",
        nodes=doc.nodes,
        parse_diagnostics=doc.parse_diagnostics,
    )
    sequence = [
        req for req in manifest.get("requirements") or [] if req.get("type") == "sequence"
    ]
    branches = [
        req for req in manifest.get("requirements") or [] if req.get("type") == "branch"
    ]
    assert [(req.get("from_node_id"), req.get("expected_target_node_id")) for req in sequence] == [
        ("node_001", "node_002")
    ]
    assert any(
        req.get("from_node_id") == "node_002"
        and req.get("expected_target_node_id") == "node_003"
        and "明确要求人工" in str(req.get("condition") or "")
        for req in branches
    ), branches
    assert any(
        req.get("from_node_id") == "node_002"
        and req.get("expected_terminal_class") == "end"
        and "无进一步疑问" in str(req.get("condition") or "")
        for req in branches
    ), branches


def verify_runtime_id_drift_replays_source_sequence() -> None:
    source = """# Procedure\\
温暖问候并确认客户称呼;系统化探询客户购车预算、用途场景、家庭结构和车型偏好;基于客户需求匹配岚途FREE、梦想家或追光，推荐1至3款并说明核心优势;引导客户预约试驾、获取报价或添加专属顾问，完成服务闭环

# Referance file:
无。
"""
    _, manifest = _manifest(source)
    journey = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "温暖问候并确认客户称呼",
                "instruction": "温暖问候并确认客户称呼。",
                "transitions": [],
            },
            {
                "state_id": "node_002",
                "state_name": "系统化需求探询",
                "instruction": "探询购车预算、用途场景、家庭结构和车型偏好。",
                "transitions": [],
            },
            {
                "state_id": "node_003",
                "state_name": "车型智能匹配推荐",
                "instruction": "匹配岚途FREE、梦想家或追光并说明核心优势。",
                "transitions": [],
            },
            {
                "state_id": "node_004",
                "state_name": "转化动作引导",
                "instruction": "引导预约试驾、获取报价或添加专属顾问。",
                "transitions": [],
            },
            {
                "state_id": "node_end",
                "state_name": "礼貌收尾",
                "transitions": [],
                "is_end_state": True,
            },
        ]
    }
    repaired, _ = _apply_source_contract_branch_edges(journey, manifest)
    edges = {
        state["state_id"]: [
            transition["target_state_id"]
            for transition in state.get("transitions") or []
            if transition.get("source") == "source_sequence_contract"
        ]
        for state in repaired["sop_states"]
    }
    assert edges == {
        "node_001": ["node_002"],
        "node_002": ["node_003"],
        "node_003": ["node_004"],
        "node_004": ["node_end"],
        "node_end": [],
    }, edges
    assert validate_main_journey_connectivity(repaired["sop_states"])["passed"]


def verify_flat_sequence_is_connected() -> None:
    doc, manifest = _manifest(CAR_SOP)
    sequence = [
        req for req in manifest.get("requirements") or [] if req.get("type") == "sequence"
    ]
    assert len(doc.nodes) == 4, doc.nodes
    assert len(sequence) == 4, sequence

    states = [
        {
            "state_id": node["node_id"],
            "state_name": node["node_name"],
            "instruction": node.get("node_key_info") or "",
            "transitions": [],
        }
        for node in doc.nodes
    ]
    states.append(
        {
            "state_id": "safe_end",
            "state_name": "礼貌收尾",
            "instruction": "确认客户无其他需求后结束服务；客户拒绝后不再联系。",
            "transitions": [],
            "is_end_state": True,
        }
    )
    journey, patches = _apply_source_contract_branch_edges(
        {"sop_states": states}, manifest
    )
    assert len(patches) == 4, patches
    connectivity = validate_main_journey_connectivity(journey["sop_states"])
    assert connectivity["passed"], connectivity
    assert connectivity["reachable_ratio"] == 1.0, connectivity
    contract = validate_journey_contract(journey, manifest)
    assert not contract["blockers"], contract


def verify_conditional_flat_sop_is_not_forced_into_sequence() -> None:
    source = """# Procedure\\
确认客户需求；若客户接受则预约试驾，否则礼貌收尾；记录处理结果

# Referance file:
无。
"""
    _, manifest = _manifest(source)
    assert not [
        req for req in manifest.get("requirements") or [] if req.get("type") == "sequence"
    ], manifest


def verify_step3_flat_state_machine_preflight() -> None:
    connected = [
        {
            "node_id": "node_001",
            "transitions": [
                {"target_state_id": "node_002", "condition": "客户完成当前步骤"}
            ],
        },
        {"node_id": "node_002", "is_end_state": True, "transitions": []},
    ]
    assert _step3_state_machine_preflight(connected)["passed"] is True

    disconnected = [
        {"node_id": "node_001", "transitions": []},
        {"node_id": "node_002", "is_end_state": True, "transitions": []},
    ]
    audit = _step3_state_machine_preflight(disconnected)
    assert audit["passed"] is False, audit
    assert audit["missing_outbound"] == ["node_001"], audit
    assert audit["unreachable"] == ["node_002"], audit


def main() -> None:
    verify_rule_block_becomes_guidelines()
    verify_confirmed_markdown_and_raw_sop_keep_separate_roles()
    verify_handoff_action_is_conditional_not_sequential()
    verify_flat_sequence_is_connected()
    verify_runtime_id_drift_replays_source_sequence()
    verify_conditional_flat_sop_is_not_forced_into_sequence()
    verify_step3_flat_state_machine_preflight()
    print("verify_flat_sop_clause_roles_and_connectivity: OK")


if __name__ == "__main__":
    main()
