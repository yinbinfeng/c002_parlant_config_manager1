#!/usr/bin/env python3
"""Formatted SOP parser/semantic compiler regression for bank + car cases."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.utils.clarification_grounding import ground_prefilled_answer
from mining_agents.utils.main_sop_hierarchy_graph import (
    _implicit_continue_condition,
    apply_deterministic_hierarchy_transitions,
    lock_hierarchy_transitions_onto_states,
)
from mining_agents.utils.main_sop_quality_gate import validate_main_sop_quality
from mining_agents.utils.main_sop_quality_gate import sanitize_main_sop_state_fields
from mining_agents.utils.main_sop_state_description import (
    build_main_state_descriptions,
    validate_main_state_descriptions,
)
from mining_agents.utils.guideline_fact_grounding import sanitize_guideline_literal_facts
from mining_agents.utils.sop_document_parser import parse_sop_document
from mining_agents.utils.sop_requirement_manifest import (
    build_requirement_manifest,
    validate_journey_contract,
)
from mining_agents.steps.step8_validation import _check_journey_state_machine
from mining_agents.steps.step7_config_assembly import (
    _apply_observable_exit_conditions,
    _main_sop_corpus_text,
    _sanitize_global_canned_responses,
)
from mining_agents.steps.step3_global_guidelines import (
    _guard_refined_main_sop_node_count,
)
from mining_agents.utils.journey_quality_config import (
    independent_branch_anchor_patterns,
)
from mining_agents.utils.sop_llm_skeleton import _stages_to_nodes
from mining_agents.utils.sop_hierarchy_semantics import (
    _REJECTION_RE,
    _RETENTION_RE,
    _TERMINAL_RE,
    _terminal_class,
)


BANK_SOP = r"""# Procedure\ 欢迎语：您好，请问有什么能帮助您的
1.1 若客户表示非提前结清意图，则告知只能办理提前结清。
1.2 若客户表达提前结清意图，进入后续流程。
1.2.1 判断客户是否已登录，如果未登录则提示先登录。
1.2.2 若已登录则判断是否高危：如果是则转人工；若非高危则继续下一步1.2.3流程。
1.2.3 查询有效合同：若不存在则告知未查询到；若存在则继续。
2 判断客户名下合同类型
2.1 若同时存在自营和合作方合同，则询问选择；合作方引导外部办理；自营则进入自营合同流程。
2.2 若只有合作方合同，则告知到XXXAPP或联系XXX联系电话办理。
2.3 若只有自营合同，则进入自营合同流程。
3 自营合同流程
3.1 判断未结清合同数量：
3.1.1 如果数量大于1则选择合同；如果说出尾号则进入3.2合同提前结清办理流程；如果要求全部办理则告知只能单个办理。
3.1.2如果数量=0，则告知“合同全部结清，不需要办理”。
3.1.3如果数量等于1，则进入合同提前结清办理流程。
3.2合同提前结清办理流程
3.2.1判断是否已预约：如果已预约则发送超链接；如果未预约则进入3.2.2提前结清条件判断流程。
3.2.2判断是否满足条件：如果不满足则告知原因；如果满足则进入3.3挽留流程。
3.3 提前结清挽留流程
告知客户挽留话术“建议继续按期还款”；3.3.1客户表达继续结清，则播报第二次挽回话术“建议再考虑一下”；3.3.2客户仍坚持结清，则进入3.4提前结清预约阶段。
3.4 提前结清预约流程
告知客户“请点击卡片预约日期”；3.4.1客户点击卡片办理，则进入结束对话流程；3.4.2客户坚持立即结清，则安抚；如果仍坚持则转人工；如果点击卡片则进入结束对话流程。
4 结束对话流程
告知预约结果“已经预约了xxx日期”；4.1如果客户否认其他帮助，则给出再见话术“祝您生活愉快，下次再见”；4.2如果客户要求再次办理，则从流程3开始。

# Referance file:
无。"""


CAR_SOP = r"""# Procedure# 开场白：介绍自己，表明来意。
1.1 若客户表示肯定，则 -> 为客户介绍其感兴趣的车型（#车型#），并确认客户所在城市，参考话术：感谢您的关注哈。【介绍#车型#优惠政策】，您是在#常驻城市直播异地线索试点#对吧？
1.2 若客户拒绝，判断客户拒绝的原因并使用不同话术挽留：
1.2.1 客户以“没时间”为由拒绝，至少挽留一次，询问购车计划，参考话术：‘您今年有购车计划吗？‘若有可引导加微信，参考话术：‘方便加您微信吗？‘
1.2.2 客户以“资金不足”“贵”为由拒绝，主要介绍优惠政策，参考话术：‘不同车型优惠额度不一样。‘
1.2.3 客户表示已经买车且没有预定全新知音时，礼貌结束，参考话术：‘感谢支持，祝您生活愉快，再见！‘
1.2.4 客户表示已付定金时，引导转为大定，参考话术：‘2000元定金抵扣5000元车款，还有3.6万首销权益。‘若客户无进一步询问，礼貌挂机，参考话术：‘稍后销售顾问会联系您，再见！‘
1.2.5 客户以其他理由拒绝，分析原因并结合优惠政策挽留，参考话术：‘您是暂时不考虑买车，还是有其他疑问？‘
2. 为客户介绍其感兴趣的车型（#车型#），并确认客户所在城市：
2.1 若客户表示肯定，进一步询问所在区县，参考话术：‘是在#常驻城市直播异地线索试点#的哪个区呀？‘
2.2 若客户表示否定，则询问客户所在城市及区县
2.3 若客户拒绝，挽留客户，话术：您有什么顾虑呀？
2.4 若客户提及相关问题，按下列方式处理：
2.4.1 客户提问贷款、维保、售后、保险，根据知识回答，然后询问购车计划
2.4.2 客户问基础配置、试驾，根据知识回答，然后引导专属顾问或到店试驾
2.4.3 客户问细节配置，根据知识回答，然后引导门店销售解答
2.4.4 客户问竞品，介绍核心优势，尽量少提其他品牌，引导到店体验
3. 询问地址信息，参考话术：‘请问您目前在哪个城市呢？‘
3.1 客户回复具体地名，追问所在城市，参考话术：‘您在哪个城市的[xx地名]附近？‘
3.2 客户回复具体区县，确认具体地址，参考话术：‘您在[行政区]的哪个地方？‘
3.3 客户拒绝透露地址信息或未明确答复，不再继续追问
4. 礼貌结束对话：
4.1 完成地址信息收集，参考话术：‘登记好了，祝您生活愉快、再见！‘
4.2 未完成地址信息收集，参考话术：‘欢迎随时联系我们，祝您生活愉快、再见！‘

# Referance file:
无。"""


def _by_section(nodes: list[dict]) -> dict[str, dict]:
    return {str(node.get("section_path") or ""): node for node in nodes}


def _edge_targets(node: dict) -> set[str]:
    return {
        str(edge.get("target_state_id") or "")
        for edge in node.get("transitions") or []
        if isinstance(edge, dict)
    }


def _as_journey(compiled: dict) -> dict:
    states = []
    for node in compiled.get("main_sop_nodes") or []:
        state = dict(node)
        state["state_id"] = state.pop("node_id")
        state["state_name"] = state.get("node_name")
        states.append(state)
    return {"sop_states": states}


def _locked_from_source(nodes: list[dict]) -> tuple[list[dict], dict]:
    states = []
    for node in nodes:
        states.append(
            {
                "state_id": node["node_id"],
                "state_name": node.get("node_name"),
                "instruction": node.get("node_key_info"),
                "section_path": node.get("section_path"),
                "transitions": [],
            }
        )
    return lock_hierarchy_transitions_onto_states(states, backbone_nodes=nodes)


def verify_bank() -> None:
    doc = parse_sop_document(BANK_SOP)
    by_section = _by_section(doc.nodes)
    expected = {
        "1.1", "1.2", "1.2.1", "1.2.2", "1.2.3",
        "2", "2.1", "2.2", "2.3",
        "3", "3.1", "3.1.1", "3.1.2", "3.1.3",
        "3.2", "3.2.1", "3.2.2", "3.3", "3.3.1", "3.3.2",
        "3.4", "3.4.1", "3.4.2", "4", "4.1", "4.2",
    }
    assert expected <= set(by_section), sorted(expected - set(by_section))
    assert len(doc.nodes) == 27, len(doc.nodes)
    assert doc.parse_mode == "hierarchy_mixed_repaired", doc.parse_mode
    assert not doc.parse_diagnostics.get("residual_markers"), doc.parse_diagnostics

    compiled = apply_deterministic_hierarchy_transitions({"main_sop_nodes": doc.nodes})
    compiled_by_section = _by_section(compiled["main_sop_nodes"])
    assert len(compiled["main_sop_nodes"]) > len(doc.nodes)
    assert _edge_targets(compiled_by_section["1.2"]) == {
        compiled_by_section["1.2.1"]["node_id"]
    }
    assert _edge_targets(compiled_by_section["3"]) == {
        compiled_by_section["3.1"]["node_id"]
    }
    assert _edge_targets(compiled_by_section["3.3"]) == {
        compiled_by_section["3.3.1"]["node_id"]
    }
    assert compiled_by_section["3.3.2"]["node_id"] in _edge_targets(
        compiled_by_section["3.3.1"]
    )
    assert compiled_by_section["3.2"]["node_id"] in _edge_targets(compiled_by_section["3.1.1"])
    assert compiled_by_section["3.2"]["node_id"] in _edge_targets(compiled_by_section["3.1.3"])
    assert compiled_by_section["3.2.2"]["node_id"] in _edge_targets(compiled_by_section["3.2.1"])
    assert compiled_by_section["3.3"]["node_id"] in _edge_targets(compiled_by_section["3.2.2"])
    assert compiled_by_section["3.4"]["node_id"] in _edge_targets(compiled_by_section["3.3.2"])
    assert compiled_by_section["3"]["node_id"] in _edge_targets(compiled_by_section["4.2"])
    handoff = next(
        node for node in compiled["main_sop_nodes"]
        if node.get("semantic_terminal_class") == "handoff"
    )
    assert handoff["node_id"] in _edge_targets(compiled_by_section["1.2.2"])
    assert handoff["node_id"] in _edge_targets(compiled_by_section["3.4.2"])
    assert not _edge_targets(compiled_by_section["1.1"])
    assert not _edge_targets(compiled_by_section["2.2"])
    assert not _edge_targets(compiled_by_section["3.1.2"])
    assert len(_edge_targets(compiled_by_section["3.2.1"])) == 2
    assert len(_edge_targets(compiled_by_section["3.2.2"])) == 2

    locked, lock_meta = _locked_from_source(doc.nodes)
    locked_by_section = _by_section(locked)
    locked_handoff = next(
        state for state in locked
        if state.get("state_id") == handoff["node_id"]
    )
    assert locked_handoff.get("is_end_state") is True
    assert handoff["node_id"] in _edge_targets(locked_by_section["1.2.2"])
    assert handoff["node_id"] in _edge_targets(locked_by_section["3.4.2"])
    assert not _edge_targets(locked_by_section["1.1"])
    assert not _edge_targets(locked_by_section["2.2"])
    assert not _edge_targets(locked_by_section["3.1.2"])
    assert lock_meta.get("added_synthetic"), lock_meta
    assert lock_meta.get("reachable_ratio") == 1.0, lock_meta
    assert lock_meta.get("connectivity_passed") is True, lock_meta
    manifest = build_requirement_manifest(BANK_SOP, source_mode="hierarchy", nodes=doc.nodes)
    contract = validate_journey_contract(_as_journey(compiled), manifest)
    assert not contract.get("blockers"), json.dumps(contract, ensure_ascii=False)
    print("bank formatted semantic compiler: OK", doc.parse_diagnostics)


def verify_car() -> None:
    doc = parse_sop_document(CAR_SOP)
    by_section = _by_section(doc.nodes)
    assert len(doc.nodes) == 24, len(doc.nodes)
    assert doc.parse_mode == "hierarchy_clean", doc.parse_mode
    assert by_section["1.1"].get("reference_section_paths") == ["2"], by_section["1.1"]
    assert by_section["1.1"].get("semantic_role") == "branch_route"
    assert {node.get("node_name") for node in doc.nodes}.__len__() == len(doc.nodes)
    assert {"#车型#", "#常驻城市直播异地线索试点#"} <= set(by_section["1.1"].get("slots") or [])
    assert len(by_section["1.2.1"].get("fixed_scripts") or []) == 2

    compiled = apply_deterministic_hierarchy_transitions({"main_sop_nodes": doc.nodes})
    compiled_by_section = _by_section(compiled["main_sop_nodes"])
    assert len(compiled["main_sop_nodes"]) == 25
    assert _edge_targets(compiled_by_section["1.1"]) == {compiled_by_section["2"]["node_id"]}
    conditional_end = next(
        node for node in compiled["main_sop_nodes"]
        if node.get("semantic_terminal_class") == "end"
    )
    deposit_targets = _edge_targets(compiled_by_section["1.2.4"])
    assert conditional_end["node_id"] in deposit_targets
    assert compiled_by_section["2"]["node_id"] in deposit_targets
    conditional_edges = compiled_by_section["1.2.4"].get("transitions") or []
    assert any("无进一步询问" in str(edge.get("condition") or "") for edge in conditional_edges)
    assert any("有进一步询问" in str(edge.get("condition") or "") for edge in conditional_edges)
    diagnostics = compiled.get("semantic_diagnostics") or []
    assert any(item.get("code") == "BRANCH_OUTCOME_UNSPECIFIED" for item in diagnostics), diagnostics

    manifest = build_requirement_manifest(
        CAR_SOP,
        source_mode="hierarchy",
        nodes=doc.nodes,
    )
    terminal_requirements = [
        req for req in manifest.get("requirements") or []
        if req.get("type") == "branch"
        and "无进一步询问" in str(req.get("condition") or "")
    ]
    assert terminal_requirements, json.dumps(manifest, ensure_ascii=False)
    contract = validate_journey_contract(_as_journey(compiled), manifest)
    assert not contract.get("blockers"), json.dumps(contract, ensure_ascii=False)
    print("car formatted semantic compiler: OK", doc.parse_diagnostics)


def verify_gate_and_answer_grounding() -> None:
    duplicate = {
        "sop_states": [
            {"state_id": "a", "state_name": "重复", "instruction": "询问客户城市", "exit_condition": "客户提供城市", "transitions": [{"target_state_id": "b", "condition": "客户已提供城市"}]},
            {"state_id": "b", "state_name": "重复", "instruction": "结束服务", "exit_condition": "用户已明确确认本步处理完成，且满足进入下一节点条件", "transitions": [], "is_end_state": True},
        ]
    }
    report = validate_main_sop_quality(duplicate)
    codes = {item.get("rule_id") for item in report.get("issues") or []}
    assert "S011_duplicate_state_name" in codes, report
    assert "S012_generic_exit_condition" in codes, report
    step8_issues = _check_journey_state_machine(duplicate)
    assert any("duplicate state_name" in item for item in step8_issues), step8_issues
    assert any("generic exit_condition" in item for item in step8_issues), step8_issues

    observable = _apply_observable_exit_conditions(duplicate, primary_language="zh-CN")
    observable_issues = _check_journey_state_machine(observable)
    assert not any("generic exit_condition" in item for item in observable_issues), observable_issues
    assert observable["sop_states"][0]["exit_condition"] == "客户提供城市"
    assert observable["sop_states"][1]["exit_condition"].startswith("已执行「")

    matching_negative = {
        "sop_states": [
            {"state_id": "start", "state_name": "开场", "transitions": [
                {"target_state_id": "reject", "condition": "客户拒绝继续了解"},
                {"target_state_id": "incomplete", "condition": "未完成地址信息收集"},
            ]},
            {"state_id": "reject", "state_name": "拒绝原因判断", "instruction": "判断拒绝原因", "transitions": []},
            {"state_id": "incomplete", "state_name": "未完成地址信息收集", "instruction": "礼貌结束", "transitions": []},
        ]
    }
    polarity = validate_journey_contract(
        matching_negative,
        {"source_mode": "hierarchy", "requirements": [], "semantic_diagnostics": []},
    )
    assert "TRANSITION_POLARITY_CONFLICT" not in {
        item.get("code") for item in polarity.get("blockers") or []
    }, polarity

    branch_container = {
        "sop_states": [
            {
                "state_id": "address",
                "state_name": "确认具体地址",
                "transitions": [
                    {"target_state_id": "close_router", "condition": "地址信息收集完成"}
                ],
            },
            {
                "state_id": "close_router",
                "state_name": "礼貌结束对话",
                "exit_condition": "按完成或未完成结果分流",
                "transitions": [
                    {"target_state_id": "complete", "condition": "地址信息收集完成"},
                    {"target_state_id": "incomplete", "condition": "地址信息未完成"},
                ],
            },
            {"state_id": "complete", "state_name": "完成收尾", "transitions": []},
            {"state_id": "incomplete", "state_name": "未完成收尾", "transitions": []},
        ]
    }
    container_polarity = validate_journey_contract(
        branch_container,
        {"source_mode": "hierarchy", "requirements": [], "semantic_diagnostics": []},
    )
    assert "TRANSITION_POLARITY_CONFLICT" not in {
        item.get("code") for item in container_polarity.get("blockers") or []
    }, container_polarity

    assert ground_prefilled_answer(
        "办理时效是多久？", "3个工作日", source_text=BANK_SOP, reference_text="无。"
    ) == ""
    assert ground_prefilled_answer(
        "是否只能单个办理？", "只能单个办理", source_text=BANK_SOP, reference_text="无。"
    )
    assert "同时存在自营和合作方合同" in ground_prefilled_answer(
        "当客户名下同时存在自营和合作方合同时，优先处理哪一类？还是必须分开流程？",
        "",
        source_text=BANK_SOP,
        reference_text="无。",
    )
    assert ground_prefilled_answer(
        "查询合同信息时调用哪个系统或接口？",
        "",
        source_text=BANK_SOP,
        reference_text="无。",
    ) == ""
    assert ground_prefilled_answer(
        "客户拒绝透露地址的时候，最多能挽留几次？",
        "",
        source_text=CAR_SOP,
        reference_text="无。",
    ) == ""
    assert "不再继续追问" in ground_prefilled_answer(
        "客户拒绝透露地址时，应如何处理？",
        "",
        source_text=CAR_SOP,
        reference_text="无。",
    )
    assert ground_prefilled_answer(
        "自营合同和合作方合同的区别在哪里？怎么判断一份合同属于哪一类？",
        "",
        source_text=BANK_SOP,
        reference_text="无。",
    ) == ""
    assert ground_prefilled_answer(
        "挽留话术里的亲昵称呼是否合规？",
        "",
        source_text=BANK_SOP,
        reference_text="无。",
    ) == ""
    assert ground_prefilled_answer(
        "客户否认办理过，该怎么确认之前的操作？有没有记录凭证？",
        "",
        source_text=BANK_SOP,
        reference_text="无。",
    ) == ""
    assert "已经买车" in ground_prefilled_answer(
        "如果客户说自己已经买车或已提车，是直接结束对话吗？",
        "",
        source_text=CAR_SOP,
        reference_text="无。",
    )

    described, _ = build_main_state_descriptions(
        {
            "sop_states": [
                {
                    "state_id": "node_long",
                    "state_name": "多合同选择",
                    "instruction": "请客户从多个未结清合同中选择一个具体合同，并在客户要求全部办理时说明当前只能单个办理。",
                    "transitions": [],
                }
            ]
        }
    )
    description = described["sop_states"][0]["description"]
    assert "多个未结清合同中选择" not in description, description
    assert not validate_main_state_descriptions(described, required=True), description

    quote_cleaned, quote_patches = sanitize_main_sop_state_fields(
        {
            "sop_states": [
                {
                    "state_id": "node_quote",
                    "state_name": "无合同结果",
                    "instruction": "告知客户未查询到有效合同信息”",
                    "node_key_info": "保留成对话术“请确认业务归属”",
                    "transitions": [],
                }
            ]
        }
    )
    quote_state = quote_cleaned["sop_states"][0]
    assert quote_state["instruction"].endswith("信息"), quote_state
    assert "“请确认业务归属”" in quote_state["node_key_info"], quote_state
    assert any("remove_orphan_quote" in patch for patch in quote_patches), quote_patches

    grounded_guidelines, fact_patches = sanitize_guideline_literal_facts(
        [
            {
                "condition": "客户累计拒绝两次",
                "action": "停止主动挽留",
                "description": "客户两次拒绝后停止挽留。第三次不得再推。非命中：客户询问3万补贴。",
            },
            {
                "condition": "客户连续15秒无回应",
                "action": "结束通话",
                "description": "无回应时结束。",
            },
        ],
        grounded_text="至少挽留一次；第二次挽留后，客户仍然坚持则继续办理。",
    )
    assert len(grounded_guidelines) == 1, grounded_guidelines
    assert "第三次" not in grounded_guidelines[0]["description"], grounded_guidelines
    assert "补贴" not in grounded_guidelines[0]["description"], grounded_guidelines
    assert any("drop_guideline" in patch for patch in fact_patches), fact_patches

    canned_corpus = _main_sop_corpus_text(
        {
            "sop_states": [
                {
                    "state_id": "offer",
                    "state_name": "优惠介绍",
                    "instruction": "客户以无充足资金、贵等理由拒绝时，主要介绍优惠政策。",
                    "node_key_info": "岚图这边所有车型都有做活动的，不同车型优惠额度不一样，力度都蛮大。",
                    "transitions": [],
                }
            ]
        },
        {},
    )
    assert "优惠额度" in canned_corpus, canned_corpus
    cleaned_canned, canned_notes = _sanitize_global_canned_responses(
        [
            {
                "canned_response_id": "cr_offer",
                "content": "您放心，岚图全系车型都有活动，不同车型的补贴力度不同，整体很划算。",
                "bind_guideline_ids": ["gl_offer"],
            }
        ],
        business_desc="汽车客户服务",
        guidelines=[
            {
                "guideline_id": "gl_offer",
                "condition": "客户以无充足资金或价格贵为由拒绝",
                "action": "介绍岚图各车型优惠政策并询问车型偏好",
                "description": "针对价格异议介绍活动并继续了解车型偏好。",
                "bind_canned_response_ids": ["cr_offer"],
            }
        ],
        sop_corpus=canned_corpus,
    )
    assert cleaned_canned == [], cleaned_canned
    assert any("已移除" in note for note in canned_notes), canned_notes
    print("formatted gate + clarification grounding: OK")


def verify_dehardcode_guards() -> None:
    bank_labels = {
        label
        for _, label in independent_branch_anchor_patterns(
            "商业银行客户服务 贷款提前结清"
        )
    }
    car_labels = {
        label
        for _, label in independent_branch_anchor_patterns(
            "汽车销售 车型咨询与地址收集"
        )
    }
    assert "高危转人工" in bank_labels, bank_labels
    assert "无有效合同收尾" in bank_labels, bank_labels
    assert "高危转人工" not in car_labels, car_labels
    assert "无有效合同收尾" not in car_labels, car_labels
    assert "转人工处理" in bank_labels and "转人工处理" in car_labels

    stages = [
        {"node_name": f"阶段{i}", "body": f"执行第{i}阶段的来源业务动作。"}
        for i in range(1, 19)
    ]
    skeleton_nodes = _stages_to_nodes(stages)
    assert len(skeleton_nodes) == 18, len(skeleton_nodes)
    assert skeleton_nodes[-1]["node_name"] == "阶段18"

    overflow = {
        "main_sop_nodes": [
            {"node_id": f"node_{i:03d}", "node_name": f"节点{i}"}
            for i in range(1, 14)
        ]
    }
    guarded = _guard_refined_main_sop_node_count(
        overflow,
        seed_backbone={
            "main_sop_nodes": [
                {"node_id": f"seed_{i}", "node_name": f"来源节点{i}"}
                for i in range(1, 6)
            ]
        },
        expected_count=5,
    )
    assert len(guarded["main_sop_nodes"]) == 13
    assert any(
        item.get("code") == "NODE_COUNT_ABOVE_HEURISTIC_RANGE"
        for item in guarded.get("semantic_diagnostics") or []
    ), guarded

    neutral = _implicit_continue_condition(
        {
            "node_name": "拒绝原因处理",
            "source_body": "客户拒绝时分析原因并完成本分支规定动作。",
        },
        {"node_name": "车型与城市确认"},
    )
    assert "客户接受" not in neutral, neutral
    assert "规定的处理动作已完成" in neutral, neutral

    assert _TERMINAL_RE.search("无法在线完成时升级至专家专席")
    assert _terminal_class("无法在线完成时升级至专家专席") == "handoff"
    assert _TERMINAL_RE.search("材料不齐时终止本次受理")
    assert _terminal_class("材料不齐时终止本次受理") == "end"
    assert _REJECTION_RE.search("客户暂缓办理")
    assert _RETENTION_RE.search("先解决顾虑并保留意向")
    print("formatted dehardcode guards: OK")


def main() -> None:
    verify_bank()
    verify_car()
    verify_gate_and_answer_grounding()
    verify_dehardcode_guards()
    print("verify_formatted_sop_semantic_compiler: OK")


if __name__ == "__main__":
    main()
