#!/usr/bin/env python3
"""Source-contract Gate mutation checks (no LLM/network)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from src.mining_agents.utils.parlant_resume_seed import (
    build_answers_document,
    build_main_sop_backbone_from_markdown,
    build_main_sop_markdown_from_text,
    write_step1_step2_seed_files,
)
from src.mining_agents.utils.sop_document_parser import parse_sop_document
from src.mining_agents.utils.sop_requirement_manifest import (
    build_requirement_manifest,
    extract_requirement_candidates_via_llm,
    merge_llm_requirement_candidates,
    source_sha256,
    validate_candidate_grounding,
    validate_journey_contract,
    validate_manifest_integrity,
    validate_repair_audit,
)
from src.mining_agents.utils.main_sop_state_description import (
    build_main_state_descriptions,
    resolve_main_state_description_policy,
    validate_main_state_descriptions,
)
from src.mining_agents.steps.step8_validation import step8_validation_handler


SOURCE = """# Procedure
1. 风险识别
1.1 若属于高风险情况，转人工处理
1.2 若不属于高风险情况，结束办理
2. 信息收集
2.1 必须核验客户身份
3. 统一收尾
3.1 固定话术：“感谢您的配合，本次服务已完成。”
# Reference file:
无。
"""


def _manifest() -> dict:
    document = parse_sop_document(SOURCE)
    return build_requirement_manifest(
        SOURCE,
        source_mode="hierarchy",
        nodes=document.nodes,
    )


def _journey() -> dict:
    return {
        "sop_type": "main",
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "风险识别",
                "instruction": "识别客户风险情况。",
                "transitions": [
                    {"target_state_id": "node_002", "condition": "客户属于高风险情况"},
                    {"target_state_id": "node_003", "condition": "客户不属于高风险情况"},
                ],
            },
            {
                "state_id": "node_002",
                "state_name": "高风险转人工",
                "instruction": "立即转人工处理。",
                "transitions": [],
                "is_end_state": True,
            },
            {
                "state_id": "node_003",
                "state_name": "普通结束",
                "instruction": "结束本次办理。",
                "transitions": [],
                "is_end_state": True,
            },
            {
                "state_id": "node_004",
                "state_name": "信息收集",
                "instruction": "必须核验客户身份。",
                "transitions": [{"target_state_id": "node_006", "condition": "身份核验完成"}],
            },
            {
                "state_id": "node_006",
                "state_name": "统一收尾",
                "instruction": "感谢您的配合，本次服务已完成。",
                "transitions": [],
                "is_end_state": True,
            },
        ],
    }


def _codes(result: dict, bucket: str = "blockers") -> set[str]:
    return {str(item.get("code") or "") for item in result.get(bucket) or []}


def verify_source_is_preserved_separately_from_planned() -> None:
    source_md = build_main_sop_markdown_from_text(SOURCE)
    planned_md = build_main_sop_markdown_from_text("先识别风险，再结束办理。")
    backbone = build_main_sop_backbone_from_markdown(planned_md)
    manifest = _manifest()
    with TemporaryDirectory(prefix="source_contract_seed_") as tmp:
        root = Path(tmp)
        write_step1_step2_seed_files(
            output_root=root,
            main_sop_markdown=planned_md,
            main_sop_backbone=backbone,
            answers_document=build_answers_document([], "测试"),
            business_desc="测试",
            business_scenario="测试",
            source_main_sop_text=SOURCE,
            source_main_sop_markdown=source_md,
            planned_main_sop_markdown=planned_md,
            source_mode="hierarchy",
            requirement_manifest=manifest,
        )
        step1 = root / "step1_objective_alignment_main_sop"
        assert (step1 / "main_sop.raw.txt").read_text(encoding="utf-8").strip() == SOURCE.strip()
        assert (step1 / "main_sop.source.md").read_text(encoding="utf-8").strip() == source_md.strip()
        assert (step1 / "main_sop.planned.md").read_text(encoding="utf-8").strip() == planned_md.strip()
        metadata = json.loads((step1 / "main_sop_source.json").read_text(encoding="utf-8"))
        assert metadata["source_sha256"] == source_sha256(SOURCE)
        persisted = json.loads((step1 / "sop_requirement_manifest.json").read_text(encoding="utf-8"))
        assert not validate_manifest_integrity(persisted, SOURCE)


def verify_branch_mutations_are_blocked() -> None:
    manifest = _manifest()
    correct = _journey()
    correct_result = validate_journey_contract(correct, manifest)
    assert not correct_result["blockers"], correct_result

    missing = _journey()
    missing["sop_states"][0]["transitions"] = missing["sop_states"][0]["transitions"][1:]
    assert "BRANCH_MISSING" in _codes(validate_journey_contract(missing, manifest))

    swapped = _journey()
    swapped["sop_states"][0]["transitions"][0]["target_state_id"] = "node_003"
    assert "BRANCH_TARGET_MISMATCH" in _codes(validate_journey_contract(swapped, manifest))

    wrong_terminal = _journey()
    wrong_terminal["sop_states"][1]["state_name"] = "预约办理"
    wrong_terminal["sop_states"][1]["instruction"] = "为客户登记预约。"
    assert "TERMINAL_CLASS_MISMATCH" in _codes(
        validate_journey_contract(wrong_terminal, manifest)
    )

    semantic_target_manifest = _manifest()
    high_risk = next(
        requirement
        for requirement in semantic_target_manifest["requirements"]
        if requirement.get("type") == "branch"
        and "高风险" in str(requirement.get("condition") or "")
        and "不属于" not in str(requirement.get("condition") or "")
    )
    high_risk["expected_target_node_id"] = ""
    high_risk["expected_target_ref"] = "人工处理"
    no_handoff = _journey()
    no_handoff["sop_states"][1]["state_name"] = "高风险复核"
    no_handoff["sop_states"][1]["instruction"] = "记录风险后结束办理。"
    semantic_result = validate_journey_contract(no_handoff, semantic_target_manifest)
    assert "TERMINAL_CLASS_MISMATCH" in _codes(semantic_result)
    assert "BRANCH_TARGET_MISMATCH" not in _codes(semantic_result)


def verify_transition_polarity_mutations_are_blocked() -> None:
    journey = {
        "sop_states": [
            {
                "state_id": "collect",
                "state_name": "信息收集",
                "instruction": "收集信息。",
                "transitions": [
                    {"target_state_id": "unfinished", "condition": "客户已完成信息收集"}
                ],
            },
            {
                "state_id": "unfinished",
                "state_name": "未完成收集结束",
                "instruction": "记录信息未完成。",
                "transitions": [],
                "is_end_state": True,
            },
        ]
    }
    assert "TRANSITION_POLARITY_CONFLICT" in _codes(
        validate_journey_contract(journey, {"requirements": [], "source_mode": "flat"})
    )

    legitimate = {
        "sop_states": [
            {
                "state_id": "offer",
                "state_name": "附加服务确认",
                "instruction": "确认客户是否需要附加服务。",
                "transitions": [
                    {"target_state_id": "main", "condition": "客户拒绝额外服务但继续原业务"}
                ],
            },
            {
                "state_id": "main",
                "state_name": "继续原业务办理",
                "instruction": "继续办理客户原业务。",
                "transitions": [],
                "is_end_state": True,
            },
        ]
    }
    assert "TRANSITION_POLARITY_CONFLICT" not in _codes(
        validate_journey_contract(legitimate, {"requirements": [], "source_mode": "flat"})
    )


def verify_unsupported_facts_and_claims_are_blocked() -> None:
    result = validate_candidate_grounding(
        [
            ("canned.content", "本月底前购车享2万元置换补贴和3年免息。"),
            ("journey.instruction", "续航和智能座舱方面有独特优势。"),
            ("journey.greeting", "您好，请问有什么可以帮您？"),
        ],
        source_text="介绍车型并确认客户需求。",
    )
    codes = _codes(result)
    assert "UNSUPPORTED_FACT" in codes, result
    assert "UNSUPPORTED_CLAIM" in codes, result
    assert not [item for item in result["blockers"] if item.get("path") == "journey.greeting"]

    grounded = validate_candidate_grounding(
        [("canned.content", "可申请2万元补贴，最长3年免息。")],
        source_text="活动明确提供2万元补贴，最长3年免息。",
    )
    assert not grounded["blockers"], grounded


def verify_repair_provenance_is_enforced() -> None:
    journey = {
        "sop_states": [
            {
                "state_id": "a",
                "state_name": "开始",
                "instruction": "开始。",
                "transitions": [
                    {
                        "target_state_id": "b",
                        "condition": "自动补边",
                        "source": "reachability_repair",
                    }
                ],
            },
            {
                "state_id": "b",
                "state_name": "结束",
                "instruction": "结束。",
                "transitions": [],
                "is_end_state": True,
            },
        ]
    }
    unsupported = validate_repair_audit(
        journey,
        {
            "records": [
                {
                    "from_state_id": "a",
                    "target_state_id": "b",
                    "evidence": "source_contract_blocked",
                    "applied": True,
                }
            ]
        },
    )
    assert "UNSUPPORTED_REPAIR_EDGE" in _codes(unsupported)

    supported = validate_repair_audit(
        journey,
        {
            "records": [
                {
                    "from_state_id": "a",
                    "target_state_id": "b",
                    "evidence": "source_contract",
                    "applied": True,
                }
            ]
        },
    )
    assert not supported["blockers"], supported


def verify_main_state_descriptions_are_contextual() -> None:
    formatted = {
        "sop_type": "main",
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "业务识别",
                "instruction": "询问客户需要办理的业务类型，并记录客户的明确诉求。",
                "node_key_info": "识别客户需要办理的业务类型；固定话术：“请问您需要办理什么业务？”",
                "transitions": [
                    {
                        "target_state_id": "node_002",
                        "condition": "客户明确需要办理提前结清",
                    }
                ],
            },
            {
                "state_id": "node_002",
                "state_name": "合同资格核验",
                "instruction": "核验客户身份与合同信息，确认当前合同是否满足办理条件。",
                "node_key_info": "需核验客户身份、合同类型和名下未结清合同数量。",
                "transitions": [
                    {
                        "target_state_id": "node_003",
                        "condition": "合同满足提前结清办理条件",
                    }
                ],
            },
            {
                "state_id": "node_003",
                "state_name": "预约登记",
                "instruction": "登记客户选择的预约日期，并向客户确认登记结果。",
                "description": "该节点只负责登记预约，不承诺最终办理结果。",
                "node_key_info": "记录预约日期和登记状态。",
                "transitions": [],
                "is_end_state": True,
            },
        ],
    }
    original_instructions = [state["instruction"] for state in formatted["sop_states"]]
    policy = resolve_main_state_description_policy(
        {
            "main_state_description_policy": {
                "enabled": True,
                "max_description_chars": 400,
            }
        }
    )
    described, patches = build_main_state_descriptions(
        formatted, policy=policy, primary_language="zh-CN"
    )
    states = described["sop_states"]
    assert len(patches) == len(states), patches
    assert [state["instruction"] for state in states] == original_instructions
    assert "主流程起始" in states[0]["description"]
    assert "客户明确需要办理提前结清" in states[1]["description"]
    assert "未结清合同数量" in states[1]["description"]
    assert "不承诺最终办理结果" in states[2]["description"]
    assert "请问您需要办理什么业务" not in states[0]["description"]
    assert all(len(state["description"]) <= 400 for state in states)
    assert not validate_main_state_descriptions(
        described, required=True, duplicate_threshold=0.9
    )

    described_again, second_patches = build_main_state_descriptions(
        described, policy=policy, primary_language="zh-CN"
    )
    assert described_again == described
    assert not second_patches

    repaired_graph = json.loads(json.dumps(described, ensure_ascii=False))
    repaired_graph["sop_states"][0]["transitions"].append(
        {
            "target_state_id": "node_003",
            "condition": "客户无需资格核验但需要登记预约",
        }
    )
    refreshed, refresh_patches = build_main_state_descriptions(
        repaired_graph, policy=policy, primary_language="zh-CN"
    )
    assert refresh_patches
    assert "客户无需资格核验但需要登记预约" in refreshed["sop_states"][2]["description"]
    assert "不承诺最终办理结果" in refreshed["sop_states"][2]["description"]

    flat = {
        "sop_type": "main",
        "sop_states": [
            {
                "state_id": "flat_001",
                "state_name": "诉求澄清",
                "instruction": "向客户澄清当前诉求，并确认期望解决的问题。",
                "node_key_info": "记录客户当前诉求、相关业务对象以及期望结果。",
                "transitions": [],
                "is_end_state": True,
            }
        ],
    }
    flat_described, _ = build_main_state_descriptions(
        flat, policy=policy, primary_language="zh-CN"
    )
    assert flat_described["sop_states"][0]["description"]
    assert (
        flat_described["sop_states"][0]["instruction"]
        == flat["sop_states"][0]["instruction"]
    )

    missing = json.loads(json.dumps(described, ensure_ascii=False))
    missing["sop_states"][1].pop("description")
    assert "STATE_DESCRIPTION_MISSING" in " ".join(
        validate_main_state_descriptions(missing, required=True)
    )
    assert not validate_main_state_descriptions(missing, required=False)

    duplicated = json.loads(json.dumps(described, ensure_ascii=False))
    duplicated["sop_states"][1]["description"] = duplicated["sop_states"][1]["instruction"]
    assert "STATE_DESCRIPTION_DUPLICATES_INSTRUCTION" in " ".join(
        validate_main_state_descriptions(duplicated, required=True)
    )


def verify_llm_candidates_require_exact_source_evidence() -> None:
    source = "客户明确拒绝本次邀约的情况下，直接结束本次沟通。"
    base = build_requirement_manifest(source, source_mode="flat", nodes=[])

    class FakeAgent:
        async def call_llm(self, prompt: str, context: dict | None = None) -> str:
            return json.dumps(
                {
                    "requirements": [
                        {
                            "type": "branch",
                            "source_quote": source,
                            "condition": "客户明确拒绝本次邀约",
                            "target_ref": "结束本次沟通",
                            "terminal_class": "end",
                        },
                        {
                            "type": "branch",
                            "source_quote": "原文不存在的分支",
                            "condition": "客户同意购买",
                            "target_ref": "成交",
                        },
                    ]
                },
                ensure_ascii=False,
            )

    candidates = asyncio.run(
        extract_requirement_candidates_via_llm(source, agent=FakeAgent())
    )
    merged = merge_llm_requirement_candidates(base, source, candidates)
    llm_items = [
        item
        for item in merged["requirements"]
        if item.get("extractor") == "llm_candidate_verified_v1"
    ]
    assert len(llm_items) == 1, llm_items
    assert llm_items[0]["enforcement"] == "block", llm_items[0]


def verify_step8_source_contract_bucket_is_blocking() -> None:
    manifest = _manifest()
    with TemporaryDirectory(prefix="source_contract_step8_") as tmp:
        base = Path(tmp)
        agent = base / "parlant_agent_config" / "agents" / "test_agent"
        journey_dir = agent / "02_journeys" / "main"
        journey_dir.mkdir(parents=True, exist_ok=True)
        (agent / "00_agent_base").mkdir(parents=True, exist_ok=True)
        (agent / "01_agent_rules").mkdir(parents=True, exist_ok=True)
        (agent / "00_agent_base" / "agent_metadata.json").write_text(
            json.dumps(
                {
                    "agent_id": "test_agent",
                    "agent_name": "test_agent",
                    "target_market": "test",
                    "primary_use_case": "test",
                    "variables": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (agent / "00_agent_base" / "agent_semantic.json").write_text(
            json.dumps({"agent_id": "test_agent", "variables": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        guidelines = [
            {
                "guideline_id": f"g{i}",
                "condition": f"当客户触发测试条件{i}时",
                "action": f"执行测试动作{i}",
                "bind_canned_response_ids": [],
            }
            for i in range(10)
        ]
        (agent / "01_agent_rules" / "agent_guidelines.json").write_text(
            json.dumps({"agent_guidelines": guidelines}, ensure_ascii=False), encoding="utf-8"
        )
        journey = _journey()
        journey["sop_id"] = "main"
        journey["sop_title"] = "测试主流程"
        journey["sop_states"][0]["instruction"] += " 可享2万元补贴。"
        (journey_dir / "sop.json").write_text(
            json.dumps(journey, ensure_ascii=False), encoding="utf-8"
        )
        (journey_dir / "sop_guidelines.json").write_text(
            json.dumps({"sop_id": "main", "sop_scoped_guidelines": []}, ensure_ascii=False),
            encoding="utf-8",
        )
        step1 = base / "step1_objective_alignment_main_sop"
        step1.mkdir(parents=True, exist_ok=True)
        (step1 / "main_sop.raw.txt").write_text(SOURCE, encoding="utf-8")
        (step1 / "sop_requirement_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        class DummyOrchestrator:
            config: dict = {}

        result = asyncio.run(
            step8_validation_handler(
                {
                    "output_dir": str(base / "step8_validation"),
                    "output_base_dir": str(base),
                    "raw_main_sop_text": SOURCE,
                    "sop_requirement_manifest": manifest,
                    "source_contract_expected": True,
                    "main_sop_backbone": {
                        "main_sop_nodes": parse_sop_document(SOURCE).nodes
                    },
                    "clarification_answers": {"questions": []},
                    "primary_language": "zh-CN",
                    "config": {
                        "system_config": {
                            "source_contract_gate": {"enabled": True, "mode": "enforce"},
                            "pipeline_steps": {
                                "step5_branch_sop_parallel": {"enabled": False},
                                "step6_edge_cases": {"enabled": False},
                            },
                            "relationship_policy": {
                                "require_guideline_response_links": False
                            },
                            "step9_validation_gate": {"enabled": False},
                        }
                    },
                },
                DummyOrchestrator(),
            )
        )
        assert result["passed"] is False, result
        samples = result["metadata"]["issue_samples"]["source_contract_issues"]
        assert any("UNSUPPORTED_FACT" in item for item in samples), samples
        assert any("STATE_DESCRIPTION_MISSING" in item for item in samples), samples


def main() -> None:
    verify_source_is_preserved_separately_from_planned()
    verify_branch_mutations_are_blocked()
    verify_transition_polarity_mutations_are_blocked()
    verify_unsupported_facts_and_claims_are_blocked()
    verify_repair_provenance_is_enforced()
    verify_main_state_descriptions_are_contextual()
    verify_llm_candidates_require_exact_source_evidence()
    verify_step8_source_contract_bucket_is_blocking()
    print("verify_source_contract_gate: OK")


if __name__ == "__main__":
    main()
