#!/usr/bin/env python3
"""Step8 coverage metadata and terminal/re-entry regression checks (no LLM)."""

from __future__ import annotations

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.steps.step8_validation import (
    _check_journey_state_machine,
    _check_fixed_script_preservation,
    _check_sop_coverage,
    _check_sop_fidelity,
    _extract_procedure_text_for_fidelity,
)
from mining_agents.utils.main_sop_quality_gate import (
    ensure_pre_terminal_safety_transition,
    validate_main_sop_quality,
)


def _state(
    state_id: str,
    name: str,
    instruction: str,
    *,
    transitions: list[dict] | None = None,
    is_end: bool = False,
    key_info: str = "",
) -> dict:
    result = {
        "state_id": state_id,
        "state_name": name,
        "instruction": instruction,
        "exit_condition": "流程结束" if is_end else "根据客户回复进入下一节点",
        "node_key_info": key_info,
        "transitions": transitions or [],
        "child_journeys": [],
    }
    if is_end:
        result["is_end_state"] = True
    return result


def verify_markdown_metadata_is_not_business_coverage() -> None:
    markdown = """# Step1 主SOP（LLM 语义骨架）

## 1. 确认账户类型
- node_name: 确认账户类型
- node_id: `node_001`
- section_path: `1`
- level: 1
- parent_node_id: `node_root`
- hierarchy_kind: `llm_skeleton`
- semantic_role: `stage`
- source_line_start: `1`
- source_line_end: `1`
- reference_section_paths: `2`
- node_key_info: 确认客户拟开立的账户类型。

## 2. 空占位节点
- node_name: 业务处理
- node_id: `node_002`
- level: 1
- node_key_info: 。

## 3. 流程执行原则
- node_name: 流程执行原则
- node_id: `node_003`
- level: 1
- node_key_info: 全局流程必须严格按顺序执行，不得跳步。

# Referance file:

无。
"""
    sop_text = _extract_procedure_text_for_fidelity(markdown)
    journey = {
        "sop_states": [
            _state(
                "node_001",
                "确认账户类型",
                "确认客户拟开立的账户类型。",
                transitions=[{"target_state_id": "node_002", "condition": "账户类型已确认"}],
            ),
            _state("node_002", "业务处理", "完成后续业务处理。", is_end=True),
        ]
    }
    issues = _check_sop_coverage(journey, sop_text)
    assert not issues, issues

    missing_business = _check_sop_coverage(
        journey,
        "确认客户拟开立的账户类型。随后告知材料清单和办理时效。",
    )
    assert any("材料清单" in issue for issue in missing_business), missing_business

    trigger_journey = {
        "trigger_conditions": [
            {
                "trigger": "客户主动咨询开户材料时触发",
                "trigger_examples": ["我想开个银行账户，怎么办理？"],
            }
        ],
        "sop_states": journey["sop_states"],
    }
    trigger_examples = (
        "触发条件为用户提出“我想开个银行账户，怎么办理？”"
        "“未成年人可以开户吗？”“留学生开户要什么证件？”等相关问题。"
    )
    assert not _check_fixed_script_preservation(trigger_journey, trigger_examples)
    assert not [
        issue
        for issue in _check_sop_coverage(trigger_journey, "当前Agent负责确认账户类型。")
        if "coverage-brand" in issue
    ]


def verify_grounded_lead_word_is_not_invented_nurture() -> None:
    grounded_sop = "介绍#常驻城市直播异地线索试点#，并确认客户所在地区。"
    journey = {
        "sop_states": [
            _state(
                "node_001",
                "确认地区",
                "介绍车型并确认客户所在地区。",
                is_end=True,
                key_info="介绍#常驻城市直播异地线索试点#",
            )
        ]
    }
    issues = _check_sop_fidelity(journey, grounded_sop)
    assert not [issue for issue in issues if "nurture semantics invented" in issue], issues

    invented = _check_sop_fidelity(journey, "介绍车型并确认客户所在地区。")
    assert any("nurture semantics invented" in issue for issue in invented), invented


def verify_explicit_customer_restart_is_a_legal_reentry() -> None:
    states = [
        _state(
            "node_001",
            "结束对话与后续处理",
            "确认客户是否还有其他业务需要办理。",
            transitions=[
                {"target_state_id": "node_002", "condition": "客户提出再次办理请求"}
            ],
        ),
        _state(
            "node_002",
            "合同选择",
            "请客户重新选择需要办理的合同。",
            transitions=[{"target_state_id": "node_003", "condition": "客户完成合同选择"}],
        ),
        _state("node_003", "办理结束", "告知客户办理结果。", is_end=True),
    ]
    legal_issues = _check_journey_state_machine({"sop_states": states})
    assert not [issue for issue in legal_issues if "end-like state has outgoing edge" in issue], legal_issues

    states[0]["transitions"][0]["condition"] = "当前步骤完成后自动进入合同选择"
    invalid_issues = _check_journey_state_machine({"sop_states": states})
    assert any("end-like state has outgoing edge" in issue for issue in invalid_issues), invalid_issues

    handoff_states = [
        _state(
            "node_012",
            "法人账户收尾",
            "引导客户通过官网咨询表单办理。",
            transitions=[
                {"target_state_id": "node_999", "condition": "客户要求转人工"}
            ],
        ),
        _state(
            "node_999",
            "转人工处理",
            "创建工单并转接人工客服。",
            transitions=[{"target_state_id": "node_end", "condition": "工单创建完成"}],
        ),
        _state("node_end", "礼貌结束", "告知客户工单已创建。", is_end=True),
    ]
    handoff_issues = _check_journey_state_machine({"sop_states": handoff_states})
    assert not [
        issue for issue in handoff_issues if "end-like state has outgoing edge" in issue
    ], handoff_issues

    handoff_states[0]["transitions"][0]["condition"] = "客户确认已提交官网表单"
    invalid_handoff_issues = _check_journey_state_machine({"sop_states": handoff_states})
    assert any(
        "end-like state has outgoing edge" in issue for issue in invalid_handoff_issues
    ), invalid_handoff_issues

    routing_states = [
        _state(
            "confirm",
            "确认理解并收尾",
            "请客户确认是否已理解，并根据答复选择礼貌结束或转人工。",
            transitions=[
                {"target_state_id": "close", "condition": "客户确认理解且无其他问题"},
                {"target_state_id": "ticket", "condition": "客户仍存疑或表达不满"},
            ],
        ),
        _state(
            "ticket",
            "转人工与工单创建",
            "创建工单并转接人工。",
            transitions=[
                {"target_state_id": "handoff", "condition": "工单创建并成功转接"}
            ],
        ),
        _state("close", "礼貌收尾", "礼貌结束对话。", is_end=True),
        _state("handoff", "人工转接中", "人工坐席接入。", is_end=True),
    ]
    routing_issues = _check_journey_state_machine({"sop_states": routing_states})
    assert not [
        issue for issue in routing_issues if "end-like state has outgoing edge" in issue
    ], routing_issues


def verify_terminal_rules_follow_semantics_not_list_position() -> None:
    states = [
        _state(
            "node_001",
            "开始办理",
            "开始办理客户请求。",
            transitions=[{"target_state_id": "node_002", "condition": "客户完成信息确认"}],
        ),
        _state(
            "node_002",
            "结束对话与后续处理",
            "确认客户是否需要再次办理。",
            transitions=[{"target_state_id": "node_003", "condition": "客户提出再次办理请求"}],
        ),
        _state(
            "node_003",
            "重新选择合同",
            "请客户重新选择合同。",
            transitions=[{"target_state_id": "other_business_end", "condition": "客户选择合作方合同"}],
        ),
        _state(
            "other_business_end",
            "合作方合同指引结束",
            "告知客户前往合作方渠道办理。",
            transitions=[{"target_state_id": "node_002", "condition": "告知完成并询问其他需求"}],
        ),
        _state("all_settled_end", "全部结清结束", "告知客户全部合同已结清。", is_end=True),
    ]
    sop = {"sop_states": states}
    quality = validate_main_sop_quality(sop)
    assert not [
        issue for issue in quality["issues"] if issue.get("rule_id") == "S003_pre_terminal_transition"
    ], quality

    patched, changed = ensure_pre_terminal_safety_transition(sop)
    assert not changed, patched
    assert patched == sop

    broken_states = [
        _state(
            "start",
            "开始",
            "开始处理。",
            transitions=[{"target_state_id": "loop", "condition": "进入循环处理"}],
        ),
        _state(
            "loop",
            "循环处理",
            "继续循环处理。",
            transitions=[{"target_state_id": "start", "condition": "处理未完成"}],
        ),
        _state("terminal", "办理结束", "告知客户办理结束。", is_end=True),
    ]
    broken_quality = validate_main_sop_quality({"sop_states": broken_states})
    assert any(
        issue.get("rule_id") == "S003_pre_terminal_transition"
        for issue in broken_quality["issues"]
    ), broken_quality


def main() -> None:
    verify_markdown_metadata_is_not_business_coverage()
    verify_grounded_lead_word_is_not_invented_nurture()
    verify_explicit_customer_restart_is_a_legal_reentry()
    verify_terminal_rules_follow_semantics_not_list_position()
    print("verify_step8_coverage_and_terminal_rules: OK")


if __name__ == "__main__":
    main()
