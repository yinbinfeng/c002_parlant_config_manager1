#!/usr/bin/env python3
"""Flat unformatted SOP contract/stage regression (email/card/register troubleshooting)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.utils.main_sop_business_rewriter import lock_flat_transition_targets
from mining_agents.utils.main_sop_hierarchy_graph import is_hierarchical_main_sop
from mining_agents.utils.sop_document_parser import parse_sop_document
from mining_agents.utils.sop_flat_stage_compiler import (
    compile_flat_procedure_stages,
    flat_block_branch_contracts,
)
from mining_agents.utils.sop_llm_skeleton import should_plan_sop_skeleton_via_llm
from mining_agents.utils.sop_requirement_manifest import build_requirement_manifest


FLAT_TROUBLESHOOT_SOP = (
    "# Procedure\\ 邮件与卡片未收到/注册报错排障流程：先定位客户问题类型；"
    "若邮件未收到则引导客户检查垃圾箱并确认注册邮箱是否正确，必要时申请重寄激活邮件；"
    "若现金卡密码明信片未收到则引导确认收件地址并排查物流，必要时重寄卡片；"
    "若在线注册报错则先区分错误类型：若提示账号已存在则引导登录或重置密码；"
    "若提示验证码错误则引导重新获取验证码；若系统异常则记录错误码并创建工单转人工；"
    "排查完成后若客户无其他问题则礼貌收尾；若仍无法解决则转人工处理。"
    "\n\n# Referance file:\n无。"
)

NARRATIVE_TROUBLESHOOT_SOP = (
    "# Procedure\\ 邮件与卡片未收到/注册报错排障流程：本分支流程用于处理邮件未收到、现金卡或密码明信片未收到、"
    "在线注册报错三类高频交付问题，逻辑为问题分类、分支自助排查、未解决按域转人工并创建工单。"
    "触发条件为用户反馈“开户申请后一直没收到邮件”“密码明信片到了但卡还没到”“在线注册显示请确认您输入的内容”"
    "“登录ID的通知邮件一直没来”等情况。流程始于定位问题类型，确认属于上述三类问题之一并记录；"
    "邮件未收到排查需区分类型，手续开始邮件未收到引导检查垃圾邮件箱、添加白名单、确认邮箱地址正确性，"
    "10分钟未到可重新申请，受理确认邮件未收到引导联系咨询窗口，登录ID通知邮件未收到参照初始化方法；"
    "卡与密码明信片排查需说明现金卡与密码明信片分开寄送、卡在明信片次日之后送达，两者均不可在网点领取且仅限本人签收，"
    "超期未领取可申请重寄；在线注册报错排查按错误类型三分支处理，Not Found错误引导完整复制URL至地址栏，"
    "“请确认输入内容”错误提示信息不符并记录错误代码引导至专用窗口，“已作为主账户使用”错误说明已注册过，"
    "引导使用既有ID登录或走忘记密码重置流程；最后人工升级与收尾，自助排查无效时必须使用绑定标准话术逐字输出对应咨询电话，"
    "禁止凭记忆生成号码，创建人工工单完整记录排查步骤与客户反馈，已解决则确认结果礼貌收尾。"
    "全局需确保所有对外信息基于知识库或工具调用，电话号码等关键信息严格使用标准话术，转人工必须创建工单，保障问题处理全过程可审计。"
    "\n\n# Referance file:\n无。"
)


def verify_same_line_procedure_and_branches() -> None:
    doc = parse_sop_document(FLAT_TROUBLESHOOT_SOP)
    assert doc.hierarchy_detected is False, doc.hierarchy_detected
    assert doc.parse_mode == "flat", doc.parse_mode
    assert should_plan_sop_skeleton_via_llm(doc) is True

    manifest = build_requirement_manifest(
        FLAT_TROUBLESHOOT_SOP,
        source_mode="flat",
        nodes=doc.nodes,
    )
    assert manifest.get("source_mode") == "flat"
    reqs = [r for r in (manifest.get("requirements") or []) if isinstance(r, dict)]
    assert reqs, "flat manifest requirements must be non-empty"
    branches = [r for r in reqs if r.get("type") == "branch"]
    assert branches, f"expected branch contracts, got types={[r.get('type') for r in reqs]}"
    blob = " ".join(
        f"{r.get('condition') or ''} {r.get('expected_target_ref') or ''} "
        f"{(r.get('source_ref') or {}).get('quote') or ''}"
        for r in branches
    )
    assert "邮件" in blob or "邮箱" in blob, blob[:400]
    assert "卡" in blob or "明信片" in blob, blob[:400]
    assert "注册" in blob or "验证码" in blob or "账号" in blob, blob[:400]
    assert any(
        "转人工" in str(r.get("expected_target_ref") or "")
        or "人工" in str((r.get("source_ref") or {}).get("quote") or "")
        or r.get("expected_terminal_class") == "handoff"
        for r in branches
    ), branches
    block_branches = flat_block_branch_contracts(manifest)
    assert block_branches, "flat block branch contracts required for Gate enforce"
    print(f"flat contract extract: OK (requirements={len(reqs)}, branches={len(branches)})")


def verify_flat_stage_compiler() -> None:
    doc = parse_sop_document(FLAT_TROUBLESHOOT_SOP)
    stages = compile_flat_procedure_stages(doc.procedure_text)
    assert len(stages) >= 3, stages
    names = " ".join(str(s.get("node_name") or "") for s in stages)
    assert "邮件" in names or "卡" in names or "注册" in names, names
    # Compiler stages must not be treated as hierarchy topology lock.
    nodes = [
        {
            "node_id": f"node_{i:03d}",
            "node_name": s.get("node_name"),
            "hierarchy_kind": "flat_stage_compiler",
            "level": s.get("level") or 1,
        }
        for i, s in enumerate(stages, start=1)
    ]
    assert is_hierarchical_main_sop(nodes) is False
    print(f"flat stage compiler: OK (stages={len(stages)})")


def verify_narrative_source_driven_quality() -> None:
    doc = parse_sop_document(NARRATIVE_TROUBLESHOOT_SOP)
    assert doc.hierarchy_detected is False
    stages = compile_flat_procedure_stages(doc.procedure_text)
    names = [str(stage.get("node_name") or "") for stage in stages]
    assert names and names[0] == "问题类型定位", names
    assert len(names) == len(set(names)), names
    for expected in ("邮件未收到排查", "卡与密码明信片排查", "在线注册报错排查", "人工升级与工单", "已解决礼貌收尾"):
        assert expected in names, (expected, names)
    stage_blob = " ".join(
        f"{stage.get('node_name') or ''} {stage.get('entry_condition') or ''} {stage.get('body') or ''}"
        for stage in stages
    )
    for expected in ("Not Found错误", "请确认输入内容", "已作为主账户使用"):
        assert expected in stage_blob, (expected, stage_blob)

    manifest = build_requirement_manifest(
        NARRATIVE_TROUBLESHOOT_SOP,
        source_mode="flat",
        nodes=doc.nodes,
    )
    requirements = [r for r in (manifest.get("requirements") or []) if isinstance(r, dict)]
    branches = [r for r in requirements if r.get("type") == "branch"]
    fixed_scripts = [r for r in requirements if r.get("type") == "fixed_script"]
    facts = [r for r in requirements if r.get("type") == "fact"]
    assert len(branches) >= 8, branches
    assert not fixed_scripts, fixed_scripts
    assert any("10分钟" in str(r.get("literal") or "") for r in facts), facts
    branch_blob = " ".join(
        f"{r.get('condition') or ''} {r.get('expected_target_ref') or ''}" for r in branches
    )
    for expected in ("邮件未收到", "卡与密码明信片", "在线注册报错", "自助排查无效", "已解决"):
        assert expected in branch_blob, (expected, branch_blob)
    print(
        "narrative source-driven quality: OK "
        f"(stages={len(stages)}, branches={len(branches)}, fixed_scripts={len(fixed_scripts)})"
    )


def verify_flat_target_lock() -> None:
    baseline = {
        "sop_states": [
            {
                "state_id": "s1",
                "state_name": "问题定位",
                "transitions": [
                    {"target_state_id": "s2", "condition": "客户反馈邮件未收到"},
                    {"target_state_id": "s3", "condition": "客户反馈卡片未收到"},
                ],
            },
            {"state_id": "s2", "state_name": "邮件排查", "transitions": []},
            {"state_id": "s3", "state_name": "卡片排查", "transitions": []},
            {"state_id": "s4", "state_name": "伪终态", "transitions": []},
        ]
    }
    rewritten = {
        "sop_states": [
            {
                "state_id": "s1",
                "state_name": "问题定位",
                "transitions": [
                    {"target_state_id": "s4", "condition": "客户反馈邮件未收到（润色）"},
                    {"target_state_id": "s3", "condition": "客户反馈卡片未收到（润色）"},
                ],
            },
            {"state_id": "s2", "state_name": "邮件排查", "transitions": []},
            {"state_id": "s3", "state_name": "卡片排查", "transitions": []},
            {"state_id": "s4", "state_name": "伪终态", "transitions": []},
        ]
    }
    locked, patches = lock_flat_transition_targets(baseline, rewritten, evidence_edges=set())
    t0 = locked["sop_states"][0]["transitions"][0]
    assert t0["target_state_id"] == "s2", t0
    assert "润色" in str(t0.get("condition") or "")
    assert patches, patches
    # Evidence edge may keep retarget.
    locked2, _ = lock_flat_transition_targets(
        baseline, rewritten, evidence_edges={("s1", "s4")}
    )
    assert locked2["sop_states"][0]["transitions"][0]["target_state_id"] == "s4"
    print("flat target lock: OK")


def verify_hierarchy_untouched_gates() -> None:
    """Hierarchy samples must still skip LLM skeleton planning."""
    bank_like = (
        "# Procedure\\ 欢迎语\n"
        "1.1 若客户表示非提前结清意图，则告知只能办理提前结清。\n"
        "1.2 若客户表达提前结清意图，进入后续流程。\n"
        "\n# Referance file:\n无。"
    )
    doc = parse_sop_document(bank_like)
    assert doc.hierarchy_detected is True
    assert should_plan_sop_skeleton_via_llm(doc) is False
    stages = compile_flat_procedure_stages(doc.procedure_text)
    # Even if compiler returns something, callers must gate on hierarchy_detected.
    assert doc.hierarchy_detected is True
    _ = stages
    print("hierarchy gates untouched: OK")


def main() -> None:
    verify_same_line_procedure_and_branches()
    verify_flat_stage_compiler()
    verify_narrative_source_driven_quality()
    verify_flat_target_lock()
    verify_hierarchy_untouched_gates()
    print("verify_flat_sop_contract_extract: OK")


if __name__ == "__main__":
    main()
