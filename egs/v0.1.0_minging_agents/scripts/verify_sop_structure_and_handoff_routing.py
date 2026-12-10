#!/usr/bin/env python3
"""SOP structure classification and handoff graph regression (offline)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from parlantmanagerapi.models import QuestionConfirmRequest
from src.mining_agents.steps.step7_config_assembly import (
    _align_semantic_terminal_routes,
    _apply_source_contract_branch_edges,
    _prune_orphan_source_contract_terminals,
)
from src.mining_agents.utils.hierarchy_semantics_enrich import (
    apply_hierarchy_observable_exit_conditions,
)
from src.mining_agents.utils.main_sop_hierarchy_graph import (
    is_hierarchical_main_sop,
    lock_hierarchy_transitions_onto_states,
    validate_main_journey_connectivity,
)
from src.mining_agents.utils.sop_document_parser import (
    classify_sop_structure,
    parse_sop_document,
)
from src.mining_agents.utils.sop_requirement_manifest import build_requirement_manifest


FLAT_LLM_SKELETON = """# Step1 主SOP（LLM 语义骨架）

## 1. 确认账户类型
- node_name: 确认账户类型
- node_id: `node_001`
- section_path: `1`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 确认账户类型后进入客户画像收集。

## 2. 收集客户画像
- node_name: 收集客户画像
- node_id: `node_002`
- section_path: `2`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 收集国籍、年龄及证件信息。

## 3. 未成年人判定
- node_name: 未成年人判定
- node_id: `node_003`
- section_path: `2.1`
- level: 2
- parent_node_id: `node_002`
- hierarchy_kind: `llm_skeleton`
- node_key_info: 若客户未成年，锁定柜台渠道。

## 6. 引导后续动作
- node_name: 引导后续动作
- node_id: `node_006`
- section_path: `5`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 根据客户最终确定的合法渠道，执行对应引导：柜台客户引导预约；网页客户指引申请入口；邮寄客户引导索取资料。

## 7. 确认理解并收尾
- node_name: 确认理解并收尾
- node_id: `node_007`
- section_path: `6`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 若客户无进一步疑问则礼貌收尾。若客户仍存疑或表达不满，须创建工单并转人工处理。

## 8. 转人工与工单创建
- node_name: 转人工与工单创建
- node_id: `node_008`
- section_path: `7`
- level: 1
- hierarchy_kind: `llm_skeleton`
- node_key_info: 当问题无法解决或客户明确要求人工服务时，必须创建工单并转入人工服务。
"""


def verify_structure_classification() -> None:
    doc = parse_sop_document(FLAT_LLM_SKELETON)
    assert doc.source_format == "step1_markdown"
    assert doc.hierarchy_detected is False
    assert doc.parse_mode == "flat"
    assert classify_sop_structure(doc.nodes) == "flat"
    assert not is_hierarchical_main_sop(doc.nodes, structure_mode="flat")
    assert is_hierarchical_main_sop(doc.nodes, structure_mode="hierarchy")

    true_hierarchy = [
        {
            "node_id": "h1",
            "node_name": "父阶段",
            "level": 1,
            "hierarchy_kind": "dotted_numeric",
        },
        {
            "node_id": "h2",
            "node_name": "子阶段",
            "level": 2,
            "parent_node_id": "h1",
            "hierarchy_kind": "dotted_numeric",
        },
    ]
    assert classify_sop_structure(true_hierarchy) == "hierarchy"

    request = QuestionConfirmRequest(
        taskId="structure-regression",
        agentName="test",
        industry="banking",
        industryDesc="service",
        useCase="account opening",
        useCaseDesc="qualification",
        supportedLanguages="zh-CN",
        sop="flat procedure",
        sopMarkdown=FLAT_LLM_SKELETON,
        sopStructureMode="flat",
        questions=[{"question": "q", "answer": "a"}],
    )
    assert request.sopStructureMode == "flat"


def verify_handoff_contract_and_graph() -> None:
    doc = parse_sop_document(FLAT_LLM_SKELETON)
    manifest = build_requirement_manifest(
        FLAT_LLM_SKELETON,
        source_mode="flat",
        nodes=doc.nodes,
        parse_diagnostics=doc.parse_diagnostics,
    )
    handoff_contracts = [
        requirement
        for requirement in manifest.get("requirements") or []
        if requirement.get("type") == "branch"
        and requirement.get("from_node_id") == "node_007"
        and requirement.get("expected_target_node_id") == "node_008"
        and requirement.get("expected_terminal_class") == "handoff"
    ]
    assert handoff_contracts, manifest.get("requirements")
    assert not [
        requirement
        for requirement in manifest.get("requirements") or []
        if requirement.get("extractor") == "flat_stage_source_v2"
    ], manifest.get("requirements")
    assert not [
        requirement
        for requirement in manifest.get("requirements") or []
        if requirement.get("type") == "branch"
        and requirement.get("from_node_id") == "node_006"
    ], manifest.get("requirements")

    broken = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "确认账户类型",
                "transitions": [
                    {"target_state_id": "node_007", "condition": "资料收集完成"}
                ],
            },
            {
                "state_id": "node_007",
                "state_name": "确认理解并收尾",
                "transitions": [
                    {
                        "target_state_id": "node_007_close",
                        "condition": "客户确认理解或表达疑问",
                    }
                ],
            },
            {
                "state_id": "node_007_close",
                "state_name": "礼貌收尾",
                "transitions": [],
            },
            {
                "state_id": "node_008",
                "state_name": "转人工与工单创建",
                "exit_condition": "工单创建并成功转接",
                "transitions": [
                    {
                        "target_state_id": "node_007_close",
                        "condition": "完成后礼貌收尾",
                    }
                ],
            },
            {
                "state_id": "node_008_handoff",
                "state_name": "人工转接中",
                "transitions": [],
                "is_end_state": True,
            },
        ]
    }
    repaired, contract_patches = _apply_source_contract_branch_edges(broken, manifest)
    repaired, terminal_patches = _align_semantic_terminal_routes(repaired)
    by_id = {state["state_id"]: state for state in repaired["sop_states"]}

    node_007_targets = {
        transition["target_state_id"] for transition in by_id["node_007"]["transitions"]
    }
    node_008_targets = {
        transition["target_state_id"] for transition in by_id["node_008"]["transitions"]
    }
    assert node_007_targets == {"node_007_close", "node_008"}, node_007_targets
    assert node_008_targets == {"node_008_handoff"}, node_008_targets
    assert by_id["node_007_close"].get("is_end_state") is True
    assert contract_patches
    assert terminal_patches
    connectivity = validate_main_journey_connectivity(repaired["sop_states"])
    assert connectivity["passed"], connectivity
    assert connectivity["reachable_ratio"] == 1.0, connectivity


def verify_flat_contract_survives_runtime_id_drift() -> None:
    doc = parse_sop_document(FLAT_LLM_SKELETON)
    manifest = build_requirement_manifest(
        FLAT_LLM_SKELETON,
        source_mode="flat",
        nodes=doc.nodes,
        parse_diagnostics=doc.parse_diagnostics,
    )
    drifted = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "确认账户类型",
                "transitions": [
                    {"target_state_id": "node_008", "condition": "前序流程完成"}
                ],
            },
            {
                "state_id": "node_008",
                "state_name": "确认理解并收尾",
                "transitions": [
                    {"target_state_id": "node_close", "condition": "客户无进一步疑问"}
                ],
            },
            {
                "state_id": "node_007",
                "state_name": "转人工与工单创建",
                "exit_condition": "工单创建并成功转接",
                "transitions": [],
            },
            {
                "state_id": "node_close",
                "state_name": "礼貌收尾",
                "transitions": [],
                "is_end_state": True,
            },
            {
                "state_id": "node_handoff",
                "state_name": "人工转接中",
                "transitions": [],
                "is_end_state": True,
            },
        ]
    }
    repaired, _ = _apply_source_contract_branch_edges(drifted, manifest)
    repaired, _ = _align_semantic_terminal_routes(repaired)
    by_name = {state["state_name"]: state for state in repaired["sop_states"]}
    confirm_targets = {
        item["target_state_id"]
        for item in by_name["确认理解并收尾"].get("transitions") or []
    }
    handoff_action_targets = {
        item["target_state_id"]
        for item in by_name["转人工与工单创建"].get("transitions") or []
    }
    assert by_name["转人工与工单创建"]["state_id"] in confirm_targets
    assert handoff_action_targets == {by_name["人工转接中"]["state_id"]}


def verify_existing_hierarchy_path_avoids_synthetic_terminal() -> None:
    manifest = {
        "source_mode": "hierarchy",
        "requirements": [
            {
                "requirement_id": "branch_0001",
                "type": "branch",
                "from_node_id": "decision",
                "from_ref": "结果判断",
                "condition": "客户确认结束本次办理",
                "expected_target_node_id": "",
                "expected_target_ref": "结束",
                "expected_terminal_class": "end",
                "enforcement": "block",
            }
        ],
    }
    graph = {
        "sop_states": [
            {
                "state_id": "decision",
                "state_name": "结果判断",
                "transitions": [
                    {
                        "target_state_id": "close_branch",
                        "condition": "客户确认结束本次办理",
                    },
                    {
                        "target_state_id": "continue_branch",
                        "condition": "客户要求继续办理",
                    },
                ],
            },
            {
                "state_id": "close_branch",
                "state_name": "结果记录",
                "transitions": [],
                "is_end_state": True,
            },
            {
                "state_id": "continue_branch",
                "state_name": "继续处理",
                "transitions": [
                    {
                        "target_state_id": "close_branch",
                        "condition": "后续处理结果已记录",
                    }
                ],
            },
        ]
    }
    repaired, patches = _apply_source_contract_branch_edges(graph, manifest)
    ids = {state["state_id"] for state in repaired["sop_states"]}
    assert ids == {"decision", "close_branch", "continue_branch"}, ids
    assert not [patch for patch in patches if patch.startswith("materialize_terminal:")], patches
    assert validate_main_journey_connectivity(repaired["sop_states"])["passed"]


def verify_missing_terminal_is_materialized_and_orphans_are_pruned() -> None:
    manifest = {
        "source_mode": "hierarchy",
        "requirements": [
            {
                "requirement_id": "branch_0002",
                "type": "branch",
                "from_node_id": "decision",
                "from_ref": "结果判断",
                "condition": "客户明确拒绝继续",
                "expected_target_node_id": "",
                "expected_target_ref": "结束",
                "expected_terminal_class": "end",
                "enforcement": "block",
            }
        ],
    }
    graph = {
        "sop_states": [
            {
                "state_id": "decision",
                "state_name": "结果判断",
                "transitions": [
                    {
                        "target_state_id": "continue_branch",
                        "condition": "客户要求继续办理",
                    }
                ],
            },
            {
                "state_id": "continue_branch",
                "state_name": "继续处理",
                "transitions": [
                    {
                        "target_state_id": "decision",
                        "condition": "需要重新判断",
                    }
                ],
            },
        ]
    }
    repaired, patches = _apply_source_contract_branch_edges(graph, manifest)
    synthetic = [
        state
        for state in repaired["sop_states"]
        if (state.get("synthetic_provenance") or {}).get("kind")
        == "source_contract_terminal"
    ]
    assert len(synthetic) == 1, repaired
    synthetic_id = synthetic[0]["state_id"]
    assert any(
        transition.get("target_state_id") == synthetic_id
        for transition in repaired["sop_states"][0]["transitions"]
    )
    assert any(patch.startswith("materialize_terminal:") for patch in patches), patches

    orphaned = {
        "sop_states": [
            *graph["sop_states"],
            {
                **synthetic[0],
                "state_id": "orphan_terminal",
            },
        ]
    }
    pruned, prune_patches = _prune_orphan_source_contract_terminals(orphaned)
    assert "orphan_terminal" not in {
        state["state_id"] for state in pruned["sop_states"]
    }
    assert prune_patches == ["prune_orphan_synthetic_terminal:orphan_terminal"]


def verify_hierarchy_exit_conditions_follow_locked_edges() -> None:
    refined = {
        "main_sop_nodes": [
            {
                "node_id": "decision",
                "node_name": "结果判断",
                "transitions": [
                    {
                        "target_state_id": "close_branch",
                        "condition": "系统返回办理成功回执",
                    },
                    {
                        "target_state_id": "continue_branch",
                        "condition": "系统返回办理失败原因",
                    },
                ],
            },
            {
                "node_id": "close_branch",
                "node_name": "结果记录",
                "exit_condition": "处理结果已写入审计记录。",
                "transitions": [],
            },
        ]
    }
    enriched = apply_hierarchy_observable_exit_conditions(refined)
    by_id = {node["node_id"]: node for node in enriched["main_sop_nodes"]}
    assert "系统返回办理成功回执" in by_id["decision"]["exit_condition"]
    assert "系统返回办理失败原因" in by_id["decision"]["exit_condition"]
    assert by_id["close_branch"]["exit_condition"] == "处理结果已写入审计记录。"


def verify_post_lock_contract_reconciliation_is_connected() -> None:
    manifest = {
        "source_mode": "hierarchy",
        "requirements": [
            {
                "requirement_id": "branch_0003",
                "type": "branch",
                "from_node_id": "decision",
                "from_ref": "结果判断",
                "condition": "客户确认结束本次办理",
                "expected_target_node_id": "",
                "expected_target_ref": "结束",
                "expected_terminal_class": "end",
                "enforcement": "block",
            }
        ],
    }
    backbone = [
        {
            "node_id": "decision",
            "node_name": "结果判断",
            "section_path": "1",
            "level": 1,
            "hierarchy_kind": "dotted_numeric",
            "child_relation": "branch",
        },
        {
            "node_id": "close_branch",
            "node_name": "完成结果记录",
            "section_path": "1.1",
            "level": 2,
            "parent_node_id": "decision",
            "hierarchy_kind": "dotted_numeric",
            "node_key_info": "客户确认结束本次办理后记录结果并结束流程。",
            "semantic_role": "terminal",
        },
        {
            "node_id": "continue_branch",
            "node_name": "继续办理",
            "section_path": "1.2",
            "level": 2,
            "parent_node_id": "decision",
            "hierarchy_kind": "dotted_numeric",
            "node_key_info": "客户要求继续时返回后续处理。",
        },
    ]
    pre_lock = {
        "sop_states": [
            {
                "state_id": node["node_id"],
                "state_name": node["node_name"],
                "node_key_info": node.get("node_key_info", ""),
                "transitions": [],
            }
            for node in backbone
        ]
    }
    pre_lock, _ = _apply_source_contract_branch_edges(pre_lock, manifest)
    assert any(
        (state.get("synthetic_provenance") or {}).get("kind")
        == "source_contract_terminal"
        for state in pre_lock["sop_states"]
    )

    locked, _ = lock_hierarchy_transitions_onto_states(
        pre_lock["sop_states"],
        backbone_nodes=backbone,
        structure_mode="hierarchy",
    )
    reconciled, _ = _apply_source_contract_branch_edges(
        {"sop_states": locked}, manifest
    )
    reconciled, _ = _prune_orphan_source_contract_terminals(reconciled)
    ids = {state["state_id"] for state in reconciled["sop_states"]}
    assert ids == {"decision", "close_branch", "continue_branch"}, ids
    connectivity = validate_main_journey_connectivity(reconciled["sop_states"])
    assert connectivity["passed"], connectivity
    assert connectivity["reachable_ratio"] == 1.0, connectivity



def main() -> None:
    verify_structure_classification()
    verify_handoff_contract_and_graph()
    verify_flat_contract_survives_runtime_id_drift()
    verify_existing_hierarchy_path_avoids_synthetic_terminal()
    verify_missing_terminal_is_materialized_and_orphans_are_pruned()
    verify_hierarchy_exit_conditions_follow_locked_edges()
    verify_post_lock_contract_reconciliation_is_connected()
    print("verify_sop_structure_and_handoff_routing: OK")


if __name__ == "__main__":
    main()
