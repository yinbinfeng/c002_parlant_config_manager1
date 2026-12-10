#!/usr/bin/env python3
"""Regression coverage for compact one-line branch-flow SOPs."""

from __future__ import annotations

import asyncio
import copy
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.mining_agents.steps.step7_config_assembly import _build_main_journey_sop
from src.mining_agents.utils.main_sop_hierarchy_graph import (
    validate_main_journey_connectivity,
)
from src.mining_agents.utils.parlant_resume_seed import (
    build_main_sop_backbone_from_markdown,
)
from src.mining_agents.utils.sop_document_parser import parse_sop_document
from src.mining_agents.utils.sop_inline_flow import (
    finalize_inline_flow_structure,
    inline_flow_hierarchy_status,
    inline_flow_topology_status,
    lock_inline_flow_transitions_onto_states,
    plan_inline_flow_topology_via_llm,
    source_unit_coverage,
)
from src.mining_agents.utils.hierarchy_semantics_enrich import validate_enrich_payload
from src.mining_agents.utils.main_sop_quality_gate import sanitize_main_sop_state_fields
from src.mining_agents.utils.sop_document_parser import build_normalized_markdown
from src.mining_agents.utils.sop_requirement_manifest import (
    build_requirement_manifest,
    validate_journey_contract,
)


SOURCE = """主流程 - 问候语：您好，我是FWD虚拟助理Faye，请问<客户姓名>在吗？开场前挂断 | 主流程：温馨提示：您的Be Sure人寿保险保费/供款<客户欠款金额>已逾期。为保障您的FWD保单持续有效，请尽快完成缴费。如您已于24小时内完成支付，请忽略本提示。播报中挂断 → 🟠 忙线：【收集时间】预约回拨-其他 | 🟢 确认/回应：感谢您的接听，祝您生活愉快。通话成功【挂断】 | 🚩 错号：很抱歉打扰您，我们将核实并更新登记信息。感谢您的配合，祝您生活愉快。错号【挂断】 | 超时未应答：请问您还在线上吗？无回复 → 🟧 再次超时：温馨提示（重复）无回复【挂断】 | 🟢 已回应：温馨提示（重复）通话成功【挂断】 | 🟧 无关问题：👤🟡 请问您需要转接人工客服吗？转人工【进入人工服务】 | 🔴 语音信箱：您好，我是FWD虚拟助理Faye。温馨提示（完整播报）语音留言【挂断】 | 👤🟡 【人工服务】：请问您需要转接人工客服吗？ → 🟢 否：好的。如您后续有任何疑问，欢迎致电1351（每日8:00-20:00）联系我们。感谢您的接听，祝您生活愉快。通话成功【挂断】 | 👤🟠 是：好的，请您稍候，我将为您转接人工客服。转人工【转接人工】 | 👤🔴 无关问题：好的，请您稍候，我将为您转接人工客服。转人工【转接人工】 | 🟡 忙线：【收集时间】→ 抱歉打扰，请问什么时间方便我们再次联系您？预约回拨-其他 → 👤🟢 已提供时间：好的，我们将安排专人在您指定的时间回电。感谢您的配合。预约回拨-已约定【挂断】 | 👤🟢 随时可以：好的，我们将尽快安排专人与您联系。感谢您的配合。预约回拨-已约定【挂断】 | 👤🟢 简单确认：好的，我们将安排专人与您联系。感谢您的配合。预约回拨-其他【挂断】 | 👤🟡 否定：没关系。如您需要协助，欢迎致电1351联系我们。感谢您的接听，祝您生活愉快。回拨-建议联系人工【挂断】 | 👤🟡 拒绝：很抱歉打扰您。如您有任何疑问，欢迎致电1351联系我们。感谢您的接听，祝您生活愉快。回拨-建议联系人工【挂断】 | 🟧 无法识别：抱歉，我没听清。请您重复一下时间好吗？预约回拨-其他 → 【重新收集时间】→ 👤🟢 已提供时间：好的，我们将安排专人在您指定的时间回电。预约回拨-已约定【挂断】 | 👤🟢 随时可以：好的，我们将尽快安排专人与您联系。预约回拨-已约定【挂断】 | 👤🟢 简单确认：好的，我们将安排专人与您联系。感谢您的配合。预约回拨-其他【挂断】 | 👤🟠 否定：没关系。如您需要协助，欢迎致电1351联系我们。回拨-建议联系人工【挂断】 | 👤🟠 拒绝：很抱歉打扰您。如您有任何疑问，欢迎致电1351联系我们。回拨-建议联系人工【挂断】 | 👤🟡 仍无法识别：抱歉，我仍未能理解您的意思。本次通话即将结束，感谢您的接听。转人工【进入人工服务】 | 🟧 非持有人：抱歉，为确保信息安全，我们需与保单持有人直接沟通。我们将在持有人方便时再次致电。感谢您的接听，祝您生活愉快。非决策者/无法沟通【挂断】 | 🚩 错号：很抱歉打扰您，我们将核实并更新登记信息。感谢您的配合，祝您生活愉快。错号【挂断】"""


class FakeTopologyAgent:
    async def call_llm(self, prompt: str, context=None) -> str:
        assert "只能补充有向边" in prompt
        edges = []

        def add(source: str, target: str, condition: str) -> None:
            edges.append(
                {
                    "from_source_unit_id": source,
                    "to_source_unit_id": target,
                    "condition": condition,
                }
            )

        add("inline_001_01", "inline_002_01", "客户接听并可继续收听提醒")
        for target, condition in (
            ("inline_003_01", "客户确认已了解提示"),
            ("inline_004_01", "系统识别号码错误"),
            ("inline_005_01", "系统检测首次超时未应答"),
            ("inline_006_01", "客户在提示后作出回应"),
            ("inline_007_01", "客户提出当前流程外问题"),
            ("inline_008_01", "系统进入语音信箱"),
            ("inline_009_01", "客户进入人工服务确认"),
            ("inline_012_01", "客户表示当前忙线或不便沟通"),
            ("inline_023_01", "接听者不是目标持有人"),
            ("inline_024_01", "接听者确认号码错误"),
        ):
            add("inline_002_01", target, condition)
        add("inline_007_01", "inline_009_01", "进入人工服务询问")
        add("inline_009_01", "inline_010_01", "客户明确需要转接")
        add("inline_009_01", "inline_011_01", "客户继续提出无关问题")
        add("inline_002_02", "inline_012_02", "需要进入回拨时间收集")
        for target, condition in (
            ("inline_013_01", "客户表示随时可以回拨"),
            ("inline_014_01", "客户仅作简单确认"),
            ("inline_015_01", "客户否定安排回拨"),
            ("inline_016_01", "客户拒绝安排回拨"),
            ("inline_017_01", "系统首次无法识别回拨时间"),
        ):
            add("inline_012_02", target, condition)
        for target, condition in (
            ("inline_018_01", "客户重新表示随时可以"),
            ("inline_019_01", "客户重新作出简单确认"),
            ("inline_020_01", "客户重新否定回拨安排"),
            ("inline_021_01", "客户重新拒绝回拨安排"),
            ("inline_022_01", "系统再次无法识别客户回应"),
        ):
            add("inline_017_02", target, condition)
        add("inline_022_01", "inline_009_01", "进入人工服务继续处理")
        return json.dumps(
            {
                "edges": edges,
                "display_parents": [
                    {
                        "source_unit_id": "inline_009_01",
                        "parent_source_unit_id": "inline_007_01",
                    }
                ],
            },
            ensure_ascii=False,
        )


class FlakyTopologyAgent:
    def __init__(self) -> None:
        self.calls = 0

    async def call_llm(self, prompt: str, context=None) -> str:
        self.calls += 1
        if self.calls == 1:
            return json.dumps({"edges": [], "display_parents": []})
        assert "上轮程序独立校验失败" in prompt
        return await FakeTopologyAgent().call_llm(prompt, context)


async def main() -> None:
    doc = parse_sop_document(SOURCE)
    assert doc.parse_mode == "inline_flow"
    assert len(doc.nodes) == 31
    assert len(doc.nodes) > 12
    flow_ir = doc.parse_diagnostics["inline_flow_ir"]
    assert flow_ir["source_unit_count"] == 31
    assert len(flow_ir["explicit_edges"]) == 7
    assert sum(node.get("is_end_state") is True for node in doc.nodes) == 20
    assert sum(node.get("control_type") == "subflow" for node in doc.nodes) == 5
    assert len([node for node in doc.nodes if not node.get("parent_node_id")]) > 1
    assert any(node.get("branch_marker") for node in doc.nodes)

    roundtrip = build_main_sop_backbone_from_markdown(doc.normalized_markdown)
    roundtrip_nodes = roundtrip["main_sop_nodes"]
    assert len(roundtrip_nodes) == 31
    assert source_unit_coverage(roundtrip_nodes, flow_ir)["passed"] is True
    assert sum(len(node.get("transitions") or []) for node in roundtrip_nodes) == 7

    planned_nodes, meta = await plan_inline_flow_topology_via_llm(
        flow_ir,
        agent=FakeTopologyAgent(),
    )
    assert meta["applied"] is True, meta
    assert meta["topology"]["reachable_ratio"] == 1.0
    assert source_unit_coverage(planned_nodes, flow_ir)["passed"] is True
    assert inline_flow_hierarchy_status(planned_nodes)["passed"] is True
    assert len(meta["projection"]["root_node_ids"]) == 1
    assert meta["projection"]["preferred_parents_applied"] == [
        {"node_id": "node_011", "parent_node_id": "node_009"}
    ]
    assert max(int(node.get("level") or 1) for node in planned_nodes) >= 4

    # A valid execution graph can arrive with flattened display metadata.  The
    # deterministic finalizer must rebuild one tree without changing targets.
    flattened_nodes = copy.deepcopy(planned_nodes)
    original_targets = {
        node["node_id"]: sorted(
            edge["target_state_id"] for edge in node.get("transitions") or []
        )
        for node in flattened_nodes
    }
    for index, node in enumerate(flattened_nodes, start=1):
        node.pop("parent_node_id", None)
        node["level"] = 1
        node["section_path"] = str(index)
    finalized_nodes, finalized_meta = finalize_inline_flow_structure(flattened_nodes)
    assert finalized_meta["topology_unchanged"] is True, finalized_meta
    assert inline_flow_topology_status(finalized_nodes)["passed"] is True
    assert inline_flow_hierarchy_status(finalized_nodes)["passed"] is True
    assert {
        node["node_id"]: sorted(
            edge["target_state_id"] for edge in node.get("transitions") or []
        )
        for node in finalized_nodes
    } == original_targets
    normalized_names = [
        "".join(ch for ch in str(node.get("node_name") or "") if ch not in " ，,。；;：:（）()[]{}")
        for node in finalized_nodes
    ]
    assert len(normalized_names) == len(set(normalized_names))

    # Full-batch inline semantic enrichment must not turn relative wording such
    # as “再次” into an unsupported concrete count.
    injected_fact_node_id = next(
        node["node_id"] for node in planned_nodes if node.get("transitions")
    )
    enrich_payload = {
        "journey_triggers": [{"content": "客户接听保费逾期提醒", "evidence": "主流程"}],
        "nodes": [
            {
                "node_id": node["node_id"],
                "instruction": str(node.get("instruction") or "执行该节点规定的业务动作。"),
                "node_key_info": str(node.get("node_key_info") or ""),
                "edge_conditions": [
                    {
                        "target_state_id": edge["target_state_id"],
                        "condition": (
                            "系统连续两次无法识别客户回应"
                            if node["node_id"] == injected_fact_node_id
                            and edge is (node.get("transitions") or [None])[0]
                            else str(edge.get("condition") or "客户给出可观测回应")
                        ),
                    }
                    for edge in node.get("transitions") or []
                ],
            }
            for node in planned_nodes
        ],
    }
    enrich_ok, enrich_issues = validate_enrich_payload(
        enrich_payload,
        nodes=planned_nodes,
        sop_text=SOURCE,
        grounding_text=SOURCE,
        require_full_coverage=True,
    )
    assert enrich_ok is False
    assert "unsupported_literal_fact:两次" in enrich_issues, enrich_issues

    flaky_agent = FlakyTopologyAgent()
    repaired_nodes, repaired_meta = await plan_inline_flow_topology_via_llm(
        flow_ir,
        agent=flaky_agent,
    )
    assert flaky_agent.calls == 2
    assert repaired_meta["applied"] is True, repaired_meta
    assert repaired_meta["local_repair_attempted"] is True, repaired_meta
    assert repaired_meta["planner_attempts"] == 2, repaired_meta
    assert repaired_meta["initial_failure"]["coverage_diagnostics"][
        "missing_inbound_source_unit_ids"
    ]
    assert source_unit_coverage(repaired_nodes, flow_ir)["passed"] is True

    planned_markdown = build_normalized_markdown(
        planned_nodes,
        title="# Step1 主SOP（Inline Flow 层级树）",
    )
    assert "- parent_node_id:" in planned_markdown
    assert any(
        line.startswith("- section_path: `1.")
        for line in planned_markdown.splitlines()
    )
    planned_roundtrip_doc = parse_sop_document(planned_markdown)
    assert planned_roundtrip_doc.parse_mode == "inline_flow"
    assert inline_flow_hierarchy_status(planned_roundtrip_doc.nodes)["passed"] is True
    assert sum(
        len(node.get("transitions") or []) for node in planned_roundtrip_doc.nodes
    ) == meta["accepted_edges"]

    planned_doc = dict(roundtrip)
    planned_doc["main_sop_nodes"] = planned_nodes
    journey = _build_main_journey_sop(
        planned_doc,
        "inline_flow_regression",
        {},
        {},
        structure_mode="flat",
    )
    connectivity = validate_main_journey_connectivity(journey["sop_states"])
    assert connectivity["passed"] is True, connectivity
    locked_states, lock_meta = lock_inline_flow_transitions_onto_states(
        journey["sop_states"],
        backbone_nodes=planned_nodes,
    )
    assert lock_meta["connectivity_passed"] is True, lock_meta
    locked_names = [
        "".join(ch for ch in str(state.get("state_name") or "") if ch not in " ，,。；;：:（）()[]{}")
        for state in locked_states
    ]
    assert len(locked_names) == len(set(locked_names))
    sanitized_journey, sanitize_patches = sanitize_main_sop_state_fields(
        {"sop_states": locked_states}
    )
    sanitized_states = sanitized_journey["sop_states"]
    assert inline_flow_hierarchy_status(sanitized_states)["passed"] is True
    assert not any("parent_node_id" in patch for patch in sanitize_patches)
    locked_human_service = next(
        state for state in locked_states if state.get("state_id") == "node_011"
    )
    assert locked_human_service.get("parent_node_id") == "node_009"
    assert sum(
        1
        for state in locked_states
        for edge in state.get("transitions") or []
        if edge.get("target_state_id") == "node_011"
    ) == 3
    manifest = build_requirement_manifest(
        SOURCE,
        source_mode="flat",
        nodes=doc.nodes,
        parse_diagnostics=doc.parse_diagnostics,
    )
    contract = validate_journey_contract(journey, manifest)
    assert contract["blockers"] == [], contract["blockers"]

    missing_unit_journey = copy.deepcopy(journey)
    missing_unit_journey["sop_states"] = [
        state
        for state in missing_unit_journey["sop_states"]
        if state.get("state_id") != "node_031"
    ]
    missing_unit_codes = {
        issue.get("code")
        for issue in validate_journey_contract(
            missing_unit_journey,
            manifest,
        )["blockers"]
    }
    assert "INLINE_SOURCE_UNIT_COVERAGE" in missing_unit_codes

    missing_edge_journey = copy.deepcopy(journey)
    explicit_source = next(
        state
        for state in missing_edge_journey["sop_states"]
        if state.get("state_id") == "node_002"
    )
    explicit_source["transitions"] = [
        edge
        for edge in explicit_source.get("transitions") or []
        if edge.get("target_state_id") != "node_003"
    ]
    missing_edge_codes = {
        issue.get("code")
        for issue in validate_journey_contract(
            missing_edge_journey,
            manifest,
        )["blockers"]
    }
    assert "INLINE_EXPLICIT_EDGE_MISSING" in missing_edge_codes

    changed_text_journey = copy.deepcopy(journey)
    changed_text_state = next(
        state
        for state in changed_text_journey["sop_states"]
        if state.get("state_id") == "node_031"
    )
    changed_text_state["instruction"] = "已替换"
    changed_text_state["node_key_info"] = "已替换"
    changed_text_codes = {
        issue.get("code")
        for issue in validate_journey_contract(
            changed_text_journey,
            manifest,
        )["blockers"]
    }
    assert "INLINE_SOURCE_UNIT_TEXT_MISSING" in changed_text_codes

    invalid_tree_journey = copy.deepcopy(journey)
    invalid_tree_state = next(
        state
        for state in invalid_tree_journey["sop_states"]
        if state.get("state_id") == "node_031"
    )
    invalid_tree_state["parent_node_id"] = "node_001"
    invalid_tree_codes = {
        issue.get("code")
        for issue in validate_journey_contract(
            invalid_tree_journey,
            manifest,
        )["blockers"]
    }
    assert "INLINE_HIERARCHY_INVALID" in invalid_tree_codes

    human_service = next(
        node for node in planned_nodes if node.get("source_unit_ids") == ["inline_009_01"]
    )
    assert human_service.get("is_end_state") is not True
    assert len(human_service.get("transitions") or []) == 3
    handoffs = [
        node for node in planned_nodes if node.get("control_type") == "handoff"
    ]
    assert len(handoffs) == 2
    print(
        json.dumps(
            {
                "parse_mode": doc.parse_mode,
                "source_units": len(doc.nodes),
                "explicit_edges": len(flow_ir["explicit_edges"]),
                "planned_edges": meta["accepted_edges"],
                "reachable_ratio": connectivity["reachable_ratio"],
                "contract_blockers": len(contract["blockers"]),
                "hierarchy_depth": max(
                    int(node.get("level") or 1) for node in planned_nodes
                ),
                "negative_gates": 4,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
