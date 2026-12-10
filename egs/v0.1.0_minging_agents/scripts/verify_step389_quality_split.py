#!/usr/bin/env python3
"""No-LLM checks for hierarchy sibling inbound, named-flat lock, and no invented 安全收尾."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.utils.main_sop_hierarchy_graph import (  # noqa: E402
    apply_deterministic_hierarchy_transitions,
)
from mining_agents.utils.sop_flat_stage_compiler import (  # noqa: E402
    explicit_stages_to_nodes,
    extract_explicit_flat_stages,
    merge_confirmed_nodes_with_enter_anchors,
)
from mining_agents.utils.sop_hierarchy_semantics import _child_relation  # noqa: E402


def _reachable(nodes: list[dict]) -> set[str]:
    ids = [str(n.get("node_id") or "") for n in nodes]
    edges: dict[str, list[str]] = {i: [] for i in ids}
    for n in nodes:
        sid = str(n.get("node_id") or "")
        for t in n.get("transitions") or []:
            tgt = str((t or {}).get("target_state_id") or "")
            if tgt:
                edges.setdefault(sid, []).append(tgt)
    seen = set()
    stack = [ids[0]] if ids else []
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(edges.get(cur) or [])
    return seen


def test_hierarchy_siblings() -> None:
    parent = {
        "node_id": "node_022",
        "node_name": "提前结清预约流程",
        "node_key_info": "告知客户需要先预约；3.4.1客户点击卡片办理，则进入结束对话流程",
        "parent_node_id": "node_016",
        "level": 2,
        "section_path": "3.4",
    }
    c1 = {
        "node_id": "node_023",
        "node_name": "客户点击卡片办理",
        "source_body": "3.4.1客户点击卡片办理，则进入结束对话流程",
        "parent_node_id": "node_022",
        "level": 3,
        "section_path": "3.4.1",
    }
    c2 = {
        "node_id": "node_024",
        "node_name": "客户坚持立即结清",
        "source_body": "3.4.2客户坚持立即结清，则给出一轮安抚话术",
        "parent_node_id": "node_022",
        "level": 3,
        "section_path": "3.4.2",
    }
    assert _child_relation(parent, [c1, c2]) == "branch", _child_relation(parent, [c1, c2])
    refined = apply_deterministic_hierarchy_transitions(
        {
            "main_sop_nodes": [
                {
                    "node_id": "node_001",
                    "node_name": "欢迎语",
                    "level": 1,
                    "section_path": "1",
                    "hierarchy_kind": "dotted_numeric",
                },
                {**parent, "parent_node_id": "node_001", "hierarchy_kind": "dotted_numeric"},
                {**c1, "hierarchy_kind": "dotted_numeric"},
                {**c2, "hierarchy_kind": "dotted_numeric"},
            ]
        },
        structure_mode="hierarchy",
    )
    nodes = refined["main_sop_nodes"]
    reached = _reachable(nodes)
    assert "node_024" in reached, reached
    parent_out = {
        str(t.get("target_state_id") or "")
        for n in nodes
        if n.get("node_id") == "node_022"
        for t in (n.get("transitions") or [])
    }
    assert "node_023" in parent_out and "node_024" in parent_out, parent_out


def test_named_flat_card() -> None:
    sop = """# Procedure
身份核验节点：问候并报客户姓名，核验失败直接进入结束通话节点。
目的介绍节点：按绑定脚本告知专属账单分期权益。
单次挽留节点：针对首次轻度拒绝，温和说明缓解现金流压力。
需求唤醒节点：针对犹豫、需家人商议、费用顾虑、征信担忧做针对性回应。
问题处理节点：解答利率计算、提前还款规则。
人工转接确认节点：再次确认是否同意专员回呼。
人工转接节点：说明后续申请安排后结束流程。
结束通话节点：礼貌挂断，覆盖核验失败、挽留失败、需求唤醒/问题处理后拒绝、客户主动要求不再来电、要求留言等所有终止场景。
"""
    stages = extract_explicit_flat_stages(sop)
    names = [s["node_name"] for s in stages]
    assert "单次挽留节点" in names and "需求唤醒节点" in names, names
    assert "安全收尾" not in names and "问题类型定位" not in names, names
    nodes = explicit_stages_to_nodes(stages)
    assert all(n.get("hierarchy_kind") == "named_flat_lock" for n in nodes)
    reached = _reachable(nodes)
    assert reached == {str(n.get("node_id")) for n in nodes}, reached
    assert not any("安全收尾" in str(n.get("node_name")) for n in nodes)
    by_name = {str(n.get("node_name")): n for n in nodes}
    end_id = str(by_name["结束通话节点"].get("node_id"))
    verify_targets = {
        str(t.get("target_state_id"))
        for t in (by_name["身份核验节点"].get("transitions") or [])
    }
    assert end_id in verify_targets, verify_targets
    retain_targets = {
        str(t.get("target_state_id"))
        for t in (by_name["单次挽留节点"].get("transitions") or [])
    }
    assert end_id in retain_targets, retain_targets


def test_enter_mentioned_stages_lock() -> None:
    sop = (
        "流程始于外呼接通后的身份核实节点，核验未通过则进入结束通话节点；"
        "核验通过后进入来意介绍节点说明本次联系目的；"
        "若客户犹豫则进入挽留节点做一次挽留；"
        "挽留失败进入挽留拒绝节点后进入结束通话节点；"
        "客户同意则进入需求唤起节点；"
        "有疑问进入问题处理节点；"
        "客户同意专员回呼则进入人工承接确认节点会再次确认，再进入人工承接节点。"
    )
    stages = extract_explicit_flat_stages(sop)
    names = [s["node_name"] for s in stages]
    assert "来意介绍节点" in names, names
    assert "挽留节点" in names, names
    assert "结束通话节点" in names, names
    assert "安全收尾" not in names and "问题类型定位" not in names, names
    nodes = explicit_stages_to_nodes(stages)
    assert all(n.get("hierarchy_kind") == "named_flat_lock" for n in nodes)
    by_name = {str(n.get("node_name")): n for n in nodes}
    end_id = str(by_name["结束通话节点"].get("node_id"))
    verify_targets = {
        str(t.get("target_state_id"))
        for t in (by_name["身份核实节点"].get("transitions") or [])
    }
    assert end_id in verify_targets, verify_targets
    assert by_name["结束通话节点"].get("is_end_state") is True
    assert not (by_name["结束通话节点"].get("transitions") or [])


def test_confirmed_markdown_lock_and_enter_anchor_fill() -> None:
    from mining_agents.utils.sop_document_parser import (  # noqa: WPS433
        build_normalized_markdown,
        parse_sop_document,
    )
    from mining_agents.utils.sop_llm_skeleton import (  # noqa: WPS433
        should_plan_sop_skeleton_via_llm,
    )

    prose = (
        "流程始于外呼接通后的身份核实节点，核验未通过则进入结束通话节点；"
        "核验通过后进入来意介绍节点说明本次联系目的；"
        "若客户犹豫则进入挽留节点做一次挽留；"
        "客户同意则进入需求唤起节点。"
    )
    clause_nodes = [
        {
            "node_id": "node_001",
            "node_name": "座席先核验身份，核验通过后进入来意介绍节点说明目的，若客户犹豫则进入挽留节点",
            "node_key_info": "核验与介绍糊在一起",
        },
        {
            "node_id": "node_002",
            "node_name": "若客户同意则进入需求唤起节点并继续沟通",
            "node_key_info": "同意后续",
        },
        {
            "node_id": "node_003",
            "node_name": "核验未通过则进入结束通话节点并礼貌挂断",
            "node_key_info": "结束",
        },
    ]
    replaced, replace_diag = merge_confirmed_nodes_with_enter_anchors(clause_nodes, prose)
    replaced_names = [str(node.get("node_name") or "") for node in replaced]
    assert "身份核实节点" in replaced_names, replaced_names
    assert "来意介绍节点" in replaced_names, replaced_names
    assert "挽留节点" in replaced_names, replaced_names
    assert replace_diag.get("reason") == "enter_mentioned_replaces_clause_split"
    assert all(
        str(node.get("hierarchy_kind") or "") in {"named_flat_lock", "flat_source_lock"}
        for node in replaced
    )

    short_nodes = [
        {"node_id": "node_001", "node_name": "身份核实节点", "title": "身份核实节点", "level": 1},
        {"node_id": "node_002", "node_name": "来意介绍节点", "title": "来意介绍节点", "level": 1},
        {"node_id": "node_003", "node_name": "挽留节点", "title": "挽留节点", "level": 1},
        {
            "node_id": "node_004",
            "node_name": "结束通话节点",
            "title": "结束通话节点",
            "level": 1,
            "is_end_state": True,
        },
    ]
    short_md = build_normalized_markdown(short_nodes)
    short_doc = parse_sop_document(short_md)
    assert short_doc.source_format == "step1_markdown"
    assert short_doc.hierarchy_detected is False
    assert should_plan_sop_skeleton_via_llm(short_doc) is False
    filled, fill_diag = merge_confirmed_nodes_with_enter_anchors(short_doc.nodes, prose)
    filled_names = [str(node.get("node_name") or "") for node in filled]
    assert filled_names[:3] == ["身份核实节点", "来意介绍节点", "挽留节点"], filled_names
    assert "需求唤起节点" in filled_names, (filled_names, fill_diag)
    assert fill_diag.get("reason") == "confirmed_plus_enter_anchors"
    assert all(
        str(node.get("hierarchy_kind") or "") in {"named_flat_lock", "flat_source_lock"}
        for node in filled
    )

    locked_only, lock_diag = merge_confirmed_nodes_with_enter_anchors(short_nodes, "")
    assert lock_diag.get("reason") == "confirmed_markdown_lock"
    assert all(
        str(node.get("hierarchy_kind") or "") == "flat_source_lock" for node in locked_only
    )


def test_long_clause_titles_shorten_to_enter_anchors() -> None:
    from mining_agents.utils.business_text_utils import (  # noqa: WPS433
        NODE_DISPLAY_NAME_MAX_LEN,
    )

    long_nodes = [
        {
            "node_id": "node_001",
            "node_name": "共荣保险外呼主流程SOP始于外呼接通后的身份核实节点",
            "node_key_info": "坐席按姓氏问候并确认本人，通过后进入来意介绍节点",
        },
        {
            "node_id": "node_002",
            "node_name": "若客户表现犹豫、需商量或有保费顾虑则进入需求唤起节点针对性回应",
            "node_key_info": "犹豫后做需求唤起，同意则转人工",
        },
        {
            "node_id": "node_003",
            "node_name": "人工承接确认节点会再次征询客户是否同意负责人回电",
            "node_key_info": "同意则进入人工承接，不同意则结束",
        },
    ]
    locked, diag = merge_confirmed_nodes_with_enter_anchors(long_nodes, "")
    names = [str(node.get("node_name") or "") for node in locked]
    assert diag.get("reason") == "confirmed_markdown_lock"
    assert "身份核实节点" in names, names
    assert "需求唤起节点" in names, names
    assert "人工承接确认节点" in names, names
    assert all(len(name) <= NODE_DISPLAY_NAME_MAX_LEN for name in names), names
    first = next(node for node in locked if "身份核实" in str(node.get("node_name") or ""))
    parked = str(first.get("node_key_info") or "")
    assert "共荣保险外呼主流程" in parked or "坐席按姓氏问候" in parked, parked


def test_outcome_pair_is_not_serialized_as_sequence() -> None:
    from mining_agents.steps.step7_config_assembly import (  # noqa: WPS433
        _apply_source_contract_branch_edges,
    )
    from mining_agents.utils.sop_requirement_manifest import (  # noqa: WPS433
        build_requirement_manifest,
    )

    nodes = [
        {"node_id": "node_001", "node_name": "身份核验", "level": 1},
        {"node_id": "node_002", "node_name": "核验通过", "level": 1},
        {"node_id": "node_003", "node_name": "核验失败", "level": 1},
    ]
    source = "先做身份核验。核验通过后继续办理。核验失败则结束。"
    manifest = build_requirement_manifest(
        source,
        source_mode="flat",
        nodes=nodes,
        parse_diagnostics={"flat_sequence_eligible": True},
    )
    sequence_pairs = {
        (
            str(req.get("from_ref") or ""),
            str(req.get("expected_target_ref") or ""),
        )
        for req in manifest.get("requirements") or []
        if req.get("type") == "sequence"
    }
    assert ("核验通过", "核验失败") not in sequence_pairs, sequence_pairs
    assert ("身份核验", "核验通过") in sequence_pairs, sequence_pairs

    payload = {
        "sop_states": [
            {"state_id": "node_002", "state_name": "核验通过", "transitions": []},
            {"state_id": "node_003", "state_name": "核验失败", "transitions": []},
        ]
    }
    stale = {
        "source_mode": "flat",
        "requirements": [
            {
                "type": "sequence",
                "enforcement": "block",
                "from_node_id": "node_002",
                "from_ref": "核验通过",
                "expected_target_node_id": "node_003",
                "expected_target_ref": "核验失败",
                "condition": "已完成「核验通过」并进入「核验失败」",
            }
        ],
    }
    out, _patches = _apply_source_contract_branch_edges(payload, stale)
    targets = {
        str(item.get("target_state_id") or "")
        for item in (out["sop_states"][0].get("transitions") or [])
        if isinstance(item, dict)
    }
    assert "node_003" not in targets, targets


def test_strip_terminal_outbound() -> None:
    from mining_agents.utils.step3_graph_completion import (  # noqa: WPS433
        enforce_terminal_no_outbound,
    )

    sop = {
        "main_sop_nodes": [
            {"node_id": "node_006", "node_name": "收尾确认", "transitions": [{"target_state_id": "node_007"}]},
            {
                "node_id": "node_007",
                "node_name": "结束",
                "is_end_state": True,
                "transitions": [{"target_state_id": "node_006", "condition": "继续"}],
            },
        ]
    }
    out, stripped = enforce_terminal_no_outbound(sop)
    assert stripped == ["node_007"], stripped
    end = next(n for n in out["main_sop_nodes"] if n["node_id"] == "node_007")
    assert end.get("transitions") == []


def test_terminal_class_ignores_body() -> None:
    from mining_agents.utils.business_text_utils import main_sop_terminal_class  # noqa: WPS433

    mid = {
        "state_name": "需求唤起节点",
        "instruction": "客户犹豫则进入需求唤起；拒绝则进入结束通话节点。",
    }
    assert main_sop_terminal_class(mid) == ""
    confirm = {"state_name": "人工承接确认节点", "instruction": "转人工前再次确认"}
    assert main_sop_terminal_class(confirm) == ""
    handoff = {"state_name": "人工承接节点"}
    assert main_sop_terminal_class(handoff) == "handoff"
    end = {"state_name": "结束通话节点", "instruction": "继续介绍产品"}
    assert main_sop_terminal_class(end) == "end"
    audit = {"state_name": "结果确认与审计留痕", "instruction": "继续办理或转交团队"}
    assert main_sop_terminal_class(audit) == "end"
    assert main_sop_terminal_class("结果确认与审计") == "end"


def test_confirm_gate_does_not_block_audit_close() -> None:
    from mining_agents.utils.step3_graph_completion import validate_graph_ops  # noqa: WPS433

    states = [
        {"state_id": "node_006", "state_name": "多次核验失败", "transitions": []},
        {"state_id": "node_007", "state_name": "结果确认与审计留痕", "transitions": []},
        {"state_id": "node_008", "state_name": "人工承接确认节点", "is_end_state": True, "transitions": []},
    ]
    sop = "多次失败须升级；结果确认与审计留痕记录核验结果；人工承接确认节点再次确认是否回呼。"
    accepted, rejected = validate_graph_ops(
        [
            {
                "op": "mark_end",
                "from_state_id": "node_007",
                "evidence": "结果确认与审计留痕",
            },
            {
                "op": "mark_end",
                "from_state_id": "node_008",
                "evidence": "人工承接确认节点",
            },
            {
                "op": "unmark_end",
                "from_state_id": "node_007",
                "evidence": "结果确认与审计留痕",
            },
        ],
        nodes=states,
        sop_text=sop,
    )
    ops = {item.get("op") + ":" + item.get("from_state_id") for item in accepted}
    assert "mark_end:node_007" in ops, accepted
    assert any("cannot_mark_confirm_as_end:node_008" in item for item in rejected), rejected
    assert any("cannot_unmark_true_end:node_007" in item for item in rejected), rejected


def test_narrative_troubleshoot_locks_exclusive_leaves() -> None:
    from mining_agents.utils.sop_flat_stage_compiler import (  # noqa: WPS433
        compiled_stages_should_lock,
        compiled_stages_to_locked_nodes,
        compile_flat_procedure_stages,
        extract_explicit_flat_stages,
    )

    sop = (
        "邮件与卡片未收到/注册报错排障流程：本分支流程用于处理邮件未收到、现金卡或密码明信片未收到、"
        "在线注册报错三类高频交付问题，逻辑为问题分类、分支自助排查、未解决按域转人工并创建工单。"
        "流程始于定位问题类型，确认属于上述三类问题之一并记录；"
        "邮件未收到排查需区分类型，手续开始邮件未收到引导检查垃圾邮件箱，受理确认邮件未收到引导联系咨询窗口，"
        "登录ID通知邮件未收到参照初始化方法；"
        "卡与密码明信片排查需说明现金卡与密码明信片分开寄送；"
        "在线注册报错排查按错误类型三分支处理，Not Found错误引导完整复制URL至地址栏，"
        "“请确认输入内容”错误提示信息不符并记录错误代码引导至专用窗口，"
        "“已作为主账户使用”错误说明已注册过；"
        "最后人工升级与收尾，自助排查无效时创建人工工单，已解决则确认结果礼貌收尾。"
    )
    assert extract_explicit_flat_stages(sop) == []
    stages = compile_flat_procedure_stages(sop)
    assert compiled_stages_should_lock(stages) is True
    names = [str(s.get("node_name") or "") for s in stages]
    assert "人工升级与工单" in names and "已解决礼貌收尾" in names, names
    nodes = compiled_stages_to_locked_nodes(stages)
    by_name = {str(n.get("node_name") or ""): n for n in nodes}
    blob = " ".join(names)
    assert "Not Found" in blob, names
    handoff = by_name["人工升级与工单"]
    close = by_name["已解决礼貌收尾"]
    assert handoff.get("is_end_state") is True
    assert close.get("is_end_state") is True
    assert not (handoff.get("transitions") or [])
    assert not (close.get("transitions") or [])
    classify = next(n for n in nodes if "定位" in str(n.get("node_name") or ""))
    classify_tgts = {
        str(t.get("target_state_id"))
        for t in (classify.get("transitions") or [])
    }
    mail = next(
        n
        for n in nodes
        if "邮件" in str(n.get("node_name") or "") and int(n.get("level") or 1) == 1
    )
    assert str(mail.get("node_id")) in classify_tgts


def test_prose_without_triage_does_not_invent_template_stages() -> None:
    from mining_agents.utils.sop_flat_stage_compiler import compile_flat_procedure_stages  # noqa: WPS433

    settle = (
        "提前结清办理从欢迎开始，坐席问候客户并询问需求。"
        "若客户表示并非提前结清相关意图，则告知当前助手只能帮助办理提前结清业务。"
        "若客户未登录，则提示客户先登录才能进入办理流程。"
        "如果是高危高敏感客群，则直接发起转人工。"
        "若客户坚持立即结清，则再安抚一轮，若仍坚持立即结清则转人工。"
        "结束对话时告知预约办理结果，若客户否认，则礼貌道别结束。"
    )
    live = (
        "直播线索外呼从开场白开始，坐席介绍自己并表明来意。"
        "若客户表示肯定，则为客户介绍其感兴趣的车型并确认所在城市。"
        "若客户拒绝，则判断拒绝原因并分别处理。"
        "若客户表示已经买车或已经是车主，则礼貌结束并引导联系原销售顾问。"
        "完成地址信息收集时告知已登记后道别；未完成地址信息收集时感谢接听后道别。"
    )
    invented = ("问题类型定位", "已解决礼貌收尾", "人工升级与工单")
    for sop in (settle, live):
        names = [str(item.get("node_name") or "") for item in compile_flat_procedure_stages(sop)]
        for banned in invented:
            assert banned not in names, (sop[:24], names)
    settle_names = [str(item.get("node_name") or "") for item in compile_flat_procedure_stages(settle)]
    assert len(settle_names) <= 8, settle_names


def test_llm_skeleton_keeps_dropped_compiler_leaves() -> None:
    from mining_agents.utils.sop_flat_stage_compiler import (  # noqa: WPS433
        has_flat_topology_lock,
        merge_llm_skeleton_with_compiler_evidence,
    )

    llm_nodes = [
        {
            "node_id": "node_001",
            "node_name": "在线注册报错排查",
            "hierarchy_kind": "llm_skeleton",
            "transitions": [],
        },
        {
            "node_id": "node_002",
            "node_name": "礼貌收尾",
            "hierarchy_kind": "llm_skeleton",
            "is_end_state": True,
            "transitions": [],
        },
    ]
    compiled = [
        {
            "node_id": "node_009",
            "node_name": "在线注册报错排查",
            "parent_name": "",
        },
        {
            "node_id": "node_010",
            "node_name": "Not Found错误处理",
            "parent_name": "在线注册报错排查",
            "entry_condition": "Not Found错误",
        },
    ]
    merged = merge_llm_skeleton_with_compiler_evidence(llm_nodes, compiled)
    names = [str(n.get("node_name") or "") for n in merged]
    assert "Not Found错误处理" in names, names
    parent = next(n for n in merged if n.get("node_name") == "在线注册报错排查")
    child = next(n for n in merged if "Not Found" in str(n.get("node_name") or ""))
    targets = {
        str(t.get("target_state_id"))
        for t in (parent.get("transitions") or [])
    }
    assert str(child.get("node_id")) in targets
    child["hierarchy_kind"] = "flat_source_lock"
    assert has_flat_topology_lock(merged) is True


def test_fidelity_ops_and_entry_loop() -> None:
    from mining_agents.utils.step3_graph_completion import (  # noqa: WPS433
        apply_graph_ops,
        enforce_terminal_no_outbound,
        validate_graph_ops,
    )

    states = [
        {"state_id": "node_001", "state_name": "入口", "transitions": [{"target_state_id": "node_002"}]},
        {
            "state_id": "node_002",
            "state_name": "需求唤起节点",
            "is_end_state": True,
            "transitions": [{"target_state_id": "node_001", "condition": "客户提问"}],
        },
        {"state_id": "node_003", "state_name": "结束通话节点", "is_end_state": True, "transitions": []},
    ]
    sop = "客户提问则进入问题处理节点。拒绝则进入结束通话节点。不得回到开场。"
    accepted, rejected = validate_graph_ops(
        [
            {
                "op": "unmark_end",
                "from_state_id": "node_002",
                "evidence": "进入问题处理节点",
            },
            {
                "op": "add_edge",
                "from_state_id": "node_002",
                "to_state_id": "node_001",
                "condition": "客户提问",
                "evidence": "进入问题处理节点",
            },
            {
                "op": "add_edge",
                "from_state_id": "node_002",
                "to_state_id": "node_003",
                "condition": "客户拒绝",
                "evidence": "进入结束通话节点",
            },
        ],
        nodes=states,
        sop_text=sop,
    )
    assert any("ENTRY_LOOP" in item for item in rejected), rejected
    assert any(item.get("op") == "unmark_end" for item in accepted), accepted
    assert any(item.get("to_state_id") == "node_003" for item in accepted), accepted
    out, applied = apply_graph_ops({"sop_states": states}, accepted)
    evoke = next(n for n in out["sop_states"] if n["state_id"] == "node_002")
    assert evoke.get("is_end_state") is not True
    out, stripped = enforce_terminal_no_outbound(out)
    end = next(n for n in out["sop_states"] if n["state_id"] == "node_003")
    assert end.get("transitions") == []
    assert end.get("is_end_state") is True


def test_named_flat_lantu() -> None:
    sop = (
        "温暖问候并确认身份;系统化探询用户购车预算、用途场景、家庭结构、偏好倾向等核心需求维度;"
        "基于用户需求智能匹配岚途FREE、梦想家、追光等车型，推荐1-3款并说明核心优势;"
        "引导用户进入下一转化环节，例如预约试驾、获取报价或添加专属顾问，实现服务闭环"
    )
    stages = extract_explicit_flat_stages(sop)
    assert len(stages) == 4, stages
    nodes = explicit_stages_to_nodes(stages)
    assert len(nodes) == 4
    assert nodes[-1].get("is_end_state") is True
    assert not any("安全收尾" in str(n.get("node_name")) for n in nodes)
    assert _reachable(nodes) == {str(n.get("node_id")) for n in nodes}


def test_restore_numbered_child_edges() -> None:
    from mining_agents.utils.main_sop_hierarchy_graph import (  # noqa: WPS433
        restore_numbered_child_edges_on_states,
    )

    backbone = [
        {"node_id": "node_022", "node_name": "提前结清预约流程", "parent_node_id": ""},
        {
            "node_id": "node_023",
            "node_name": "客户点击卡片办理",
            "parent_node_id": "node_022",
            "source_body": "3.4.1客户点击卡片办理",
        },
        {
            "node_id": "node_024",
            "node_name": "客户坚持立即结清",
            "parent_node_id": "node_022",
            "source_body": "3.4.2客户坚持立即结清",
        },
    ]
    states = [
        {
            "state_id": "node_022",
            "state_name": "提前结清预约流程",
            "transitions": [
                {
                    "target_state_id": "node_031",
                    "condition": "点击卡片; 坚持立即结清",
                    "source": "terminal_class_route",
                }
            ],
        },
        {"state_id": "node_023", "state_name": "客户点击卡片办理", "transitions": []},
        {"state_id": "node_024", "state_name": "客户坚持立即结清", "transitions": []},
        {
            "state_id": "node_031",
            "state_name": "已预约处理",
            "is_end_state": True,
            "transitions": [],
        },
    ]
    out, patched = restore_numbered_child_edges_on_states(states, backbone)
    assert patched >= 2, patched
    targets = {
        str(t.get("target_state_id") or "")
        for s in out
        if s.get("state_id") == "node_022"
        for t in (s.get("transitions") or [])
    }
    assert "node_023" in targets and "node_024" in targets, targets


def test_restore_sequence_parent_does_not_fanout() -> None:
    from mining_agents.utils.main_sop_hierarchy_graph import (  # noqa: WPS433
        restore_numbered_child_edges_on_states,
    )

    backbone = [
        {
            "node_id": "node_010",
            "node_name": "顺序子流程",
            "parent_node_id": "",
            "child_relation": "sequence",
        },
        {"node_id": "node_011", "node_name": "第一步", "parent_node_id": "node_010"},
        {"node_id": "node_012", "node_name": "第二步", "parent_node_id": "node_010"},
    ]
    states = [
        {"state_id": "node_010", "state_name": "顺序子流程", "transitions": []},
        {"state_id": "node_011", "state_name": "第一步", "transitions": []},
        {"state_id": "node_012", "state_name": "第二步", "transitions": []},
    ]
    out, patched = restore_numbered_child_edges_on_states(states, backbone)
    assert patched == 1, patched
    targets = {
        str(t.get("target_state_id") or "")
        for s in out
        if s.get("state_id") == "node_010"
        for t in (s.get("transitions") or [])
    }
    assert "node_011" in targets and "node_012" not in targets, targets


def test_graph_ops_validators() -> None:
    from mining_agents.utils.step3_graph_completion import (  # noqa: WPS433
        apply_graph_ops,
        validate_graph_ops,
    )

    nodes = [
        {
            "node_id": "p",
            "child_relation": "sequence",
            "transitions": [{"target_state_id": "c1", "condition": "完成本步"}],
        },
        {"node_id": "c1", "parent_node_id": "p", "transitions": []},
        {"node_id": "c2", "parent_node_id": "p", "transitions": []},
        {"node_id": "end", "is_end_state": True, "transitions": []},
    ]
    sop = "第一步完成后进入第二步。若核验失败则结束。"
    accepted, rejected = validate_graph_ops(
        [
            {
                "op": "add_edge",
                "from_state_id": "p",
                "to_state_id": "c2",
                "condition": "进入第二步",
                "evidence": "进入第二步",
            },
            {
                "op": "add_edge",
                "from_state_id": "c1",
                "to_state_id": "end",
                "condition": "核验失败",
                "evidence": "若核验失败则结束",
            },
            {"op": "delete_node", "from_state_id": "c2", "to_state_id": "end", "evidence": "核验失败"},
        ],
        nodes=nodes,
        sop_text=sop,
    )
    assert any("SEQUENCE_FANOUT" in item for item in rejected), rejected
    assert any("forbidden_op" in item for item in rejected), rejected
    assert any(item.get("to_state_id") == "end" for item in accepted), accepted
    sop_obj, applied = apply_graph_ops({"main_sop_nodes": nodes}, accepted)
    assert any("add_edge:c1->end" in item for item in applied), applied
    c1 = next(n for n in sop_obj["main_sop_nodes"] if n["node_id"] == "c1")
    assert any(t.get("target_state_id") == "end" for t in c1["transitions"])


def test_short_name_strips_quoted_speech() -> None:
    from mining_agents.utils.business_text_utils import shorten_node_display_name  # noqa: WPS433

    short = shorten_node_display_name('告知客户"亲亲，您的诉求已经收到，我们高度重视')
    assert "亲亲" not in short, short
    assert short.startswith("告知客户")
    qty = shorten_node_display_name("10分钟未到处理")
    assert qty.startswith("10分钟"), qty
    audit = shorten_node_display_name("6. 结果确认与审计留痕")
    assert "留痕" in audit, audit
    assert "10" not in audit


def test_container_parent_not_terminal() -> None:
    from mining_agents.utils.step3_graph_completion import (  # noqa: WPS433
        enforce_terminal_no_outbound,
        validate_graph_ops,
    )

    sop = {
        "main_sop_nodes": [
            {
                "node_id": "node_022",
                "node_name": "礼貌结束对话",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "node_id": "node_023",
                "node_name": "完成地址信息收集",
                "parent_node_id": "node_022",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "node_id": "node_024",
                "node_name": "未完成地址信息收集",
                "parent_node_id": "node_022",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, _stripped = enforce_terminal_no_outbound(sop)
    parent = next(n for n in out["main_sop_nodes"] if n["node_id"] == "node_022")
    assert parent.get("is_end_state") is not True, parent
    targets = {
        str(t.get("target_state_id") or "")
        for t in (parent.get("transitions") or [])
    }
    assert "node_023" in targets and "node_024" in targets, targets
    for kid_id in ("node_023", "node_024"):
        kid = next(n for n in out["main_sop_nodes"] if n["node_id"] == kid_id)
        assert kid.get("is_end_state") is True
        assert not (kid.get("transitions") or [])

    accepted, rejected = validate_graph_ops(
        [
            {
                "op": "mark_end",
                "from_state_id": "node_022",
                "evidence": "礼貌结束对话",
            },
            {
                "op": "unmark_end",
                "from_state_id": "node_022",
                "evidence": "礼貌结束对话",
            },
        ],
        nodes=out["main_sop_nodes"],
        sop_text="4. 礼貌结束对话：4.1 完成地址信息收集；4.2 未完成地址信息收集",
    )
    assert any("cannot_mark_container_as_end:node_022" in item for item in rejected), rejected
    assert any(item.get("op") == "unmark_end" for item in accepted), accepted


def test_semicolon_mixed_reject_complete_splits() -> None:
    sop = (
        "完成用户接入问候，识别咨询意图与初步学习需求，建立沟通基础;"
        "根据用户需求精准推荐适配课程，突出课程价值与独特优势;"
        "清晰说明费用结构、优惠政策及支付方式，消除价格疑虑;"
        "在建立价值认知的基础上，引导用户留下联系方式或预约体验，完成转化;"
        "根据用户拒绝信号或流程完成状态，礼貌结束对话并记录结果"
    )
    stages = extract_explicit_flat_stages(sop)
    names = [str(s.get("node_name") or "") for s in stages]
    assert "拒绝结束对话" in names and "完成结束对话" in names, names
    assert not any("根据用户拒绝信号或流程完成状态" in name for name in names), names
    nodes = explicit_stages_to_nodes(stages)
    ends = [n for n in nodes if n.get("is_end_state") is True]
    assert len(ends) == 2, [n.get("node_name") for n in ends]
    convert = next(
        n
        for n in nodes
        if "引导用户留下联系方式"
        in f"{n.get('node_name') or ''}{n.get('instruction') or ''}{n.get('node_key_info') or ''}"
    )
    tgts = {str(t.get("target_state_id") or "") for t in (convert.get("transitions") or [])}
    end_ids = {str(n.get("node_id") or "") for n in ends}
    assert end_ids <= tgts, (tgts, end_ids)
    assert _reachable(nodes) == {str(n.get("node_id")) for n in nodes}


def test_contract_advisories() -> None:
    from mining_agents.utils.sop_requirement_manifest import (  # noqa: WPS433
        extract_literal_facts,
        validate_journey_contract,
    )

    facts = extract_literal_facts("针对首次轻度拒绝做一次挽留")
    once = [f for f in facts if f.get("unit") == "次"]
    assert once, facts
    assert all(f.get("confidence") == "medium" for f in once), once

    journey = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "目的介绍节点",
                "is_end_state": False,
                "transitions": [{"target_state_id": "node_002", "condition": "介绍完成"}],
            },
            {
                "state_id": "node_002",
                "state_name": "结束通话节点",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    manifest = {
        "source_mode": "flat",
        "requirements": [
            {
                "type": "branch",
                "enforcement": "block",
                "from_node_id": "node_001",
                "from_ref": "目的介绍节点",
                "condition": "目的介绍节点",
            },
            {
                "type": "sequence",
                "enforcement": "block",
                "from_node_id": "node_002",
                "from_ref": "结束通话节点",
                "expected_target_ref": "结束",
            },
        ],
    }
    result = validate_journey_contract(journey, manifest)
    assert not result["blockers"], result["blockers"]
    codes = {item.get("code") for item in result["advisories"]}
    assert "BRANCH_MISSING" in codes or "SEQUENCE_EDGE_MISSING" in codes, result


def test_safety_transition_skips_handoff() -> None:
    from mining_agents.utils.main_sop_quality_gate import (  # noqa: WPS433
        ensure_pre_terminal_safety_transition,
    )

    sop = {
        "sop_states": [
            {"state_id": "node_001", "state_name": "身份核验", "transitions": [{"target_state_id": "node_002", "condition": "通过"}]},
            {"state_id": "node_002", "state_name": "目的介绍", "transitions": [{"target_state_id": "node_003", "condition": "介绍完成"}]},
            {
                "state_id": "node_003",
                "state_name": "人工转接确认",
                "transitions": [{"target_state_id": "node_004", "condition": "同意回呼"}],
            },
            {"state_id": "node_004", "state_name": "人工转接", "transitions": [{"target_state_id": "node_005", "condition": "完成"}]},
            {"state_id": "node_005", "state_name": "结束通话", "is_end_state": True, "transitions": []},
        ]
    }
    out, patched = ensure_pre_terminal_safety_transition(sop)
    assert patched is False, out["sop_states"][2].get("transitions")
    targets = {
        str(t.get("target_state_id") or "")
        for t in (out["sop_states"][2].get("transitions") or [])
    }
    assert "node_005" not in targets, targets


def test_fidelity_named_stage_paraphrase() -> None:
    from mining_agents.steps.step8_validation import _check_sop_fidelity  # noqa: WPS433

    sop_text = (
        "温暖问候并确认身份;系统化探询用户购车预算、用途场景、家庭结构、偏好倾向等核心需求维度;"
        "基于用户需求智能匹配岚途FREE、梦想家、追光等车型，推荐1-3款并说明核心优势;"
        "引导用户进入下一转化环节，例如预约试驾、获取报价或添加专属顾问，实现服务闭环"
    )
    journey = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "问候并核实身份",
                "instruction": "坐席以温暖、专业的语气问候客户，并确认客户是否为本人。",
                "transitions": [{"target_state_id": "node_002", "condition": "确认本人"}],
            },
            {
                "state_id": "node_002",
                "state_name": "探询购车需求",
                "instruction": "围绕预算、用途场景、家庭结构、偏好倾向提问。",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    issues = _check_sop_fidelity(journey, sop_text)
    weak = [item for item in issues if "weakly grounded" in item]
    assert not weak, weak


def test_no_invented_safe_end() -> None:
    sys.path.insert(0, str(ROOT))
    from src.mining_agents.steps.step7_config_assembly import (  # noqa: WPS433
        _ensure_main_backbone_safe_end_node,
    )

    bb = {
        "main_sop_nodes": [
            {"node_id": "node_001", "node_name": "问候确认身份"},
            {"node_id": "node_002", "node_name": "探询需求"},
            {"node_id": "node_003", "node_name": "推荐车型"},
            {"node_id": "node_004", "node_name": "引导转化"},
        ]
    }
    out = _ensure_main_backbone_safe_end_node(bb)
    names = [n.get("node_name") for n in out["main_sop_nodes"]]
    assert "安全收尾" not in names, names
    assert out["main_sop_nodes"][-1].get("is_end_state") is True


def test_restore_missing_verify_failure_unit() -> None:
    from mining_agents.utils.step8_graph_polish import (  # noqa: WPS433
        diagnose_assembled_graph,
        restore_missing_source_nodes,
    )

    sop = (
        "创建客户身份核验流程：\n"
        "1. 信息收集：向客户索取全名。\n"
        "2. 系统核验：与账户档案比对。\n"
        "3. 核验通过：允许继续办理。\n"
        "4. 核验失败（信息不匹配/不完整）：要求补充验证信息二次确认。\n"
        "5. 多次核验失败：升级至安全团队。\n"
        "6. 结果确认与审计留痕：记录核验结果。"
    )
    payload = {
        "sop_states": [
            {"state_id": "node_001", "state_name": "信息收集", "section_path": "1", "transitions": [{"target_state_id": "node_002"}]},
            {"state_id": "node_002", "state_name": "系统核验", "section_path": "2", "transitions": [{"target_state_id": "node_003"}]},
            {"state_id": "node_003", "state_name": "核验通过", "section_path": "3", "transitions": [{"target_state_id": "node_005"}]},
            {"state_id": "node_004", "state_name": "升级处理", "section_path": "5", "instruction": "多次核验失败须升级至安全团队", "transitions": [{"target_state_id": "node_005"}]},
            {"state_id": "node_005", "state_name": "结果留痕收尾", "section_path": "6", "is_end_state": True, "transitions": []},
        ]
    }
    out, restored = restore_missing_source_nodes(payload, sop)
    names = [
        str(s.get("state_name") or s.get("node_name") or "")
        for s in out["sop_states"]
    ]
    assert restored, restored
    assert any("核验失败" in name and "多次" not in name for name in names), names
    assert sum("审计留痕" in name or "留痕" in name for name in names) == 1, names
    assert not any("首次核验未通过" in name or "仍无法验证" in name for name in names), names
    defects = diagnose_assembled_graph(out, sop)
    missing = [d for d in defects if d.get("code") == "MISSING_SOURCE_UNIT"]
    assert not any("核验失败" in str(d.get("detail") or "") and "多次" not in str(d.get("detail") or "") for d in missing), missing


def test_restore_unlogin_negative_clause() -> None:
    from mining_agents.utils.step8_graph_polish import restore_missing_source_nodes  # noqa: WPS433

    sop = (
        "1. 欢迎\n"
        "1.2 办理校验\n"
        "1.2.1 判断客户是否已登录，如果未登录，则提示客户先登录，才能进入办理流程。\n"
        "1.2.2 若客户已登录，则继续下一步。"
    )
    payload = {
        "main_sop_nodes": [
            {
                "node_id": "node_001",
                "node_name": "判断客户是否已登录",
                "section_path": "1.2.1",
                "instruction": "判断客户是否已登录，如果未登录，则提示客户先登录",
                "transitions": [{"target_state_id": "node_002", "condition": "客户已登录"}],
            },
            {"node_id": "node_002", "node_name": "已登录继续办理", "section_path": "1.2.2", "is_end_state": True, "transitions": []},
        ]
    }
    out, restored = restore_missing_source_nodes(payload, sop)
    names = [str(n.get("node_name") or "") for n in out["main_sop_nodes"]]
    assert restored, (restored, names)
    assert any("未登录" in name for name in names), names
    parent = next(n for n in out["main_sop_nodes"] if n["node_id"] == "node_001")
    tgts = {str(t.get("target_state_id") or "") for t in (parent.get("transitions") or [])}
    new_ids = set(restored)
    assert tgts & new_ids, (tgts, restored)


def test_restore_sop_states_uses_legal_keys() -> None:
    from mining_agents.utils.main_sop_quality_gate import (  # noqa: WPS433
        _MAIN_STATE_ALLOWED_KEYS,
        sanitize_main_sop_state_fields,
        validate_main_sop_quality,
    )
    from mining_agents.utils.step8_graph_polish import restore_missing_source_nodes  # noqa: WPS433

    sop = (
        "1. 信息收集：向客户索取全名。\n"
        "2. 系统核验：与账户档案比对。\n"
        "3. 核验通过：允许继续办理。\n"
        "4. 核验失败：要求补充验证信息二次确认。\n"
        "5. 结果确认与审计留痕：记录核验结果。"
    )
    payload = {
        "sop_states": [
            {"state_id": "node_001", "state_name": "信息收集", "section_path": "1", "transitions": [{"target_state_id": "node_002", "condition": "收集完成"}]},
            {"state_id": "node_002", "state_name": "系统核验", "section_path": "2", "transitions": [{"target_state_id": "node_003", "condition": "核验完成"}]},
            {"state_id": "node_003", "state_name": "核验通过", "section_path": "3", "transitions": [{"target_state_id": "node_005", "condition": "进入收尾"}]},
            {"state_id": "node_005", "state_name": "结果留痕收尾", "section_path": "5", "is_end_state": True, "transitions": []},
        ]
    }
    out, restored = restore_missing_source_nodes(payload, sop)
    assert restored, restored
    for state in out["sop_states"]:
        unknown = [key for key in state if key not in _MAIN_STATE_ALLOWED_KEYS]
        assert not unknown, (state.get("state_id"), unknown)
    cleaned, _patches = sanitize_main_sop_state_fields(out)
    gate = validate_main_sop_quality(cleaned, threshold=60)
    unknown_issues = [
        item for item in (gate.get("issues") or []) if item.get("rule_id") == "S007_unknown_state_keys"
    ]
    assert not unknown_issues, unknown_issues


def test_own_duty_if_clause_is_advisory() -> None:
    from mining_agents.utils.sop_requirement_manifest import validate_journey_contract  # noqa: WPS433

    journey = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "系统核验",
                "transitions": [
                    {"target_state_id": "node_002", "condition": "核验通过"},
                    {"target_state_id": "node_003", "condition": "核验失败"},
                ],
            },
            {"state_id": "node_002", "state_name": "核验通过", "is_end_state": True, "transitions": []},
            {
                "state_id": "node_003",
                "state_name": "核验失败",
                "instruction": "若首次核验未通过，则要求补充验证信息二次确认。",
                "transitions": [{"target_state_id": "node_004", "condition": "二次确认完成"}],
            },
            {"state_id": "node_004", "state_name": "结果留痕", "is_end_state": True, "transitions": []},
        ]
    }
    own_duty = {
        "source_mode": "flat",
        "requirements": [
            {
                "type": "branch",
                "enforcement": "block",
                "from_node_id": "node_003",
                "from_ref": "核验失败",
                "condition": "首次核验未通过",
            }
        ],
    }
    result = validate_journey_contract(journey, own_duty)
    blockers = {item.get("code") for item in result.get("blockers") or []}
    advisories = {item.get("code") for item in result.get("advisories") or []}
    assert "BRANCH_MISSING" not in blockers, result
    assert "BRANCH_MISSING" in advisories, result

    decision = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "判断是否已登录",
                "instruction": "判断客户是否已登录，如果未登录，则提示客户先登录。",
                "transitions": [{"target_state_id": "node_002", "condition": "客户已登录"}],
            },
            {"state_id": "node_002", "state_name": "已登录继续办理", "is_end_state": True, "transitions": []},
        ]
    }
    missing_exit = {
        "source_mode": "flat",
        "requirements": [
            {
                "type": "branch",
                "enforcement": "block",
                "from_node_id": "node_001",
                "from_ref": "判断是否已登录",
                "condition": "未登录",
            }
        ],
    }
    missing = validate_journey_contract(decision, missing_exit)
    assert "BRANCH_MISSING" in {item.get("code") for item in missing.get("blockers") or []}, missing


def test_second_repair_connects_closing_cluster() -> None:
    from mining_agents.utils.main_sop_reachability_repair import (  # noqa: WPS433
        repair_unreachable_after_polish,
    )

    sop = (
        "办理完成后结束对话。"
        "若客户仍要沟通则礼貌道别结束；"
        "若客户要改期则预约之后再联系。"
    )
    payload = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "办理合同",
                "transitions": [{"target_state_id": "node_002", "condition": "办理完成"}],
            },
            {
                "state_id": "node_002",
                "state_name": "结束对话",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "state_id": "node_003",
                "state_name": "礼貌道别结束",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "state_id": "node_004",
                "state_name": "预约之后再联系",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_unreachable_after_polish(payload, sop_text=sop, evidence_edges=set())
    states = out["sop_states"]
    by_id = {s["state_id"]: s for s in states}
    assert any("add_edge:node_002->node_003" in item for item in notes), notes
    assert any("add_edge:node_003->node_004" in item for item in notes), notes
    assert by_id["node_002"].get("is_end_state") is not True

    seen = {"node_001"}
    stack = ["node_001"]
    while stack:
        cur = stack.pop()
        for t in by_id[cur].get("transitions") or []:
            nxt = str(t.get("target_state_id") or "")
            if nxt and nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    assert seen == set(by_id), seen

    invented = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "办理合同",
                "transitions": [{"target_state_id": "node_002", "condition": "办理完成"}],
            },
            {
                "state_id": "node_002",
                "state_name": "结束对话",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "state_id": "node_003",
                "state_name": "无关收口节点",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    skipped, skip_notes = repair_unreachable_after_polish(
        invented,
        sop_text="办理完成后结束对话。",
        evidence_edges=set(),
    )
    assert not skip_notes, skip_notes
    assert skipped["sop_states"][2].get("transitions") in (None, [])


def test_exclusive_exit_splits_mixed_handoff() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "即时回应处理",
                "transitions": [
                    {
                        "target_state_id": "node_003",
                        "condition": "客户直接同意负责人联系或提及留言、忙碌、硬拒绝等情况",
                    }
                ],
            },
            {
                "state_id": "node_002",
                "state_name": "结束通话",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "state_id": "node_003",
                "state_name": "人工转接中",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    edges = {
        str(item.get("target_state_id")): str(item.get("condition") or "")
        for item in (out["sop_states"][0].get("transitions") or [])
    }
    assert "node_002" in edges, (edges, notes)
    assert "硬拒绝" in edges["node_002"] or "reject" in " ".join(notes)
    handoff_cond = edges.get("node_003") or ""
    assert "硬拒绝" not in handoff_cond, edges


def test_continue_edge_for_negative_only_gate() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_000",
                "state_name": "身份核验",
                "transitions": [
                    {"target_state_id": "node_007", "condition": "客户身份核验失败。"}
                ],
            },
            {
                "state_id": "node_001",
                "state_name": "目的介绍",
                "transitions": [
                    {"target_state_id": "node_007", "condition": "客户明确拒绝继续沟通。"}
                ],
            },
            {
                "state_id": "node_007",
                "state_name": "礼貌结束通话",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][0].get("transitions") or [])
    }
    assert "node_001" in targets, (targets, notes)
    assert any(note.startswith("continue:node_000") for note in notes), notes


def test_confirm_gate_gets_decline_exit() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_005",
                "state_name": "转接确认",
                "transitions": [
                    {"target_state_id": "node_006", "condition": "客户明确同意专员回呼。"}
                ],
            },
            {
                "state_id": "node_006",
                "state_name": "人工转接收尾",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "state_id": "node_007",
                "state_name": "礼貌结束通话",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(
        payload, allow_sequential_continue=False
    )
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][0].get("transitions") or [])
    }
    assert "node_007" in targets, (targets, notes)
    assert any(note.startswith("confirm_decline:") for note in notes), notes


def test_no_continue_from_agree_end_to_failure_sibling() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_003",
                "state_name": "系统核验",
                "transitions": [
                    {"target_state_id": "node_004", "condition": "系统核验匹配成功。"},
                    {"target_state_id": "node_005", "condition": "系统核验失败。"},
                ],
            },
            {
                "state_id": "node_004",
                "state_name": "核验通过",
                "transitions": [
                    {
                        "target_state_id": "node_007",
                        "condition": "客户身份验证已通过，允许继续办理。",
                    }
                ],
            },
            {
                "state_id": "node_005",
                "state_name": "核验失败",
                "transitions": [],
            },
            {
                "state_id": "node_007",
                "state_name": "结果确认与留痕",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][1].get("transitions") or [])
    }
    assert "node_005" not in targets, (targets, notes)
    assert not any("continue:node_004" in note for note in notes), notes


def test_no_continue_across_fanout_siblings() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "问题分类",
                "transitions": [
                    {"target_state_id": "node_002", "condition": "邮件未收到"},
                    {"target_state_id": "node_003", "condition": "卡片未收到"},
                ],
            },
            {
                "state_id": "node_002",
                "state_name": "重新申请邮件发送",
                "transitions": [
                    {
                        "target_state_id": "node_004",
                        "condition": "用户确认收到邮件或问题已解决。",
                    }
                ],
            },
            {
                "state_id": "node_003",
                "state_name": "卡与密码明信片排查",
                "transitions": [],
            },
            {
                "state_id": "node_004",
                "state_name": "流程收尾",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][1].get("transitions") or [])
    }
    assert "node_003" not in targets, (targets, notes)
    assert not any("continue:node_002" in note for note in notes), notes


def test_drop_default_close_when_business_edges_exist() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "身份核实",
                "transitions": [
                    {
                        "target_state_id": "node_004",
                        "condition": "客户完成当前节点目标并满足进入下一节点的条件",
                        "source": "p0_close",
                    },
                    {
                        "target_state_id": "node_002",
                        "condition": "客户在来意介绍后表现犹豫。",
                    },
                    {
                        "target_state_id": "node_003",
                        "condition": "客户直接同意负责人联系",
                    },
                ],
            },
            {
                "state_id": "node_002",
                "state_name": "需求唤起",
                "transitions": [],
            },
            {
                "state_id": "node_003",
                "state_name": "人工承接确认",
                "transitions": [],
            },
            {
                "state_id": "node_004",
                "state_name": "结束通话",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    edges = out["sop_states"][0].get("transitions") or []
    targets = {str(item.get("target_state_id")) for item in edges}
    sources = {str(item.get("source") or "") for item in edges}
    assert "node_004" not in targets, (targets, notes)
    assert "p0_close" not in sources, (sources, notes)
    assert "node_002" in targets and "node_003" in targets
    assert any(note.startswith("drop_default_close:") for note in notes), notes


def test_weiguo_is_not_agree() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        condition_polarities,
    )

    poles = condition_polarities("客户身份核实未通过")
    assert "agree" not in poles, poles
    assert "reject_stop" in poles, poles
    assert "agree" in condition_polarities("客户身份核验通过")


def test_reject_does_not_land_on_confirm() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_001",
                "state_name": "身份核实",
                "transitions": [
                    {
                        "target_state_id": "node_005",
                        "condition": "客户身份核实未通过",
                    }
                ],
            },
            {
                "state_id": "node_005",
                "state_name": "人工承接确认",
                "transitions": [],
            },
            {
                "state_id": "node_006",
                "state_name": "结束通话",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][0].get("transitions") or [])
    }
    assert "node_005" not in targets, (targets, notes)
    assert "node_006" in targets, (targets, notes)


def test_first_fail_lands_on_existing_fail_node() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_003",
                "state_name": "系统核验",
                "transitions": [
                    {
                        "target_state_id": "node_007",
                        "condition": "信息不完整导致首次核验未通过或客户同意转人工",
                    }
                ],
            },
            {
                "state_id": "node_004",
                "state_name": "核验通过",
                "transitions": [],
            },
            {
                "state_id": "node_005",
                "state_name": "核验失败处理",
                "transitions": [],
            },
            {
                "state_id": "node_007",
                "state_name": "结果确认与留痕",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][0].get("transitions") or [])
    }
    assert "node_005" in targets, (targets, notes)
    assert "node_007" not in targets, (targets, notes)


def test_variable_description_values_language_merge() -> None:
    from mining_agents.utils.variable_values_enrichment import (  # noqa: WPS433
        apply_translated_variable_texts,
        variable_texts_need_language_rewrite,
    )

    source = [
        {
            "id": "issue_type",
            "name": "issue_type",
            "title": "issue_type",
            "description": "客户主要诉求或问题类型",
            "values": ["邮件未收到", "true", "注册报错"],
        }
    ]
    assert variable_texts_need_language_rewrite(source, primary_language="en-US") is True
    assert variable_texts_need_language_rewrite(source, primary_language="zh-CN") is False

    merged = apply_translated_variable_texts(
        source,
        [
            {
                "id": "issue_type",
                "description": "Primary customer request or issue category.",
                "values": ["Mail not received", "wahr", "Registration error"],
            }
        ],
    )
    row = merged[0]
    assert row["title"] == "issue_type"
    assert row["name"] == "issue_type"
    assert row["description"] == "Primary customer request or issue category."
    assert row["values"] == ["Mail not received", "true", "Registration error"]
    assert variable_texts_need_language_rewrite(merged, primary_language="en-US") is False


def test_english_sanitize_does_not_blank_condition() -> None:
    from mining_agents.utils.language_utils import (  # noqa: WPS433
        condition_text_is_blank,
        restore_emptied_transition_conditions,
        sanitize_main_sop_payload_for_primary,
    )
    from mining_agents.utils.main_sop_quality_gate import (  # noqa: WPS433
        sanitize_main_sop_state_fields,
    )

    original = {
        "sop_states": [
            {
                "state_id": "node_004",
                "state_name": "核验通过",
                "transitions": [
                    {
                        "target_state_id": "node_007",
                        "condition": "信息匹配成功，允许继续执行敏感操作",
                    }
                ],
            },
            {
                "state_id": "node_007",
                "state_name": "结果确认与审计留痕",
                "transitions": [],
            },
        ]
    }
    rewritten = {
        "sop_states": [
            {
                "state_id": "node_004",
                "state_name": "Verification passed",
                "transitions": [{"target_state_id": "node_007", "condition": ""}],
            },
            {
                "state_id": "node_007",
                "state_name": "Result confirmation and audit trail",
                "transitions": [],
            },
        ]
    }
    restored = restore_emptied_transition_conditions(rewritten, original)
    assert restored["sop_states"][0]["transitions"][0]["condition"] == (
        "信息匹配成功，允许继续执行敏感操作"
    )
    sanitized = sanitize_main_sop_payload_for_primary(restored, "en-US")
    cond = sanitized["sop_states"][0]["transitions"][0]["condition"]
    assert not condition_text_is_blank(cond)
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in cond)

    leftover = {
        "sop_states": [
            {
                "state_id": "node_004",
                "state_name": "Verification passed",
                "transitions": [{"target_state_id": "node_007", "condition": "「」"}],
            },
            {
                "state_id": "node_007",
                "state_name": "Result confirmation and audit trail",
                "transitions": [],
            },
        ]
    }
    leftover_out = sanitize_main_sop_payload_for_primary(leftover, "en-US")
    leftover_cond = leftover_out["sop_states"][0]["transitions"][0]["condition"]
    assert not condition_text_is_blank(leftover_cond)
    assert "Result confirmation and audit trail" in leftover_cond

    empty_zh, patches = sanitize_main_sop_state_fields(
        {
            "sop_states": [
                {
                    "state_id": "node_004",
                    "state_name": "Verification passed",
                    "transitions": [{"target_state_id": "node_007", "condition": ""}],
                },
                {
                    "state_id": "node_007",
                    "state_name": "Result confirmation and audit trail",
                    "transitions": [],
                },
            ]
        },
        primary_language="en-US",
    )
    filled = empty_zh["sop_states"][0]["transitions"][0]["condition"]
    assert any(item.startswith("fill_empty_transition:") for item in patches)
    assert filled.startswith("The routing signal to enter")
    assert "进入" not in filled


def test_willing_continue_keeps_business_not_handoff() -> None:
    from mining_agents.utils.journey_exit_polarity import (  # noqa: WPS433
        repair_exclusive_exits_and_continue_edges,
    )

    payload = {
        "sop_states": [
            {
                "state_id": "node_002",
                "state_name": "系统化需求探询",
                "transitions": [
                    {
                        "target_state_id": "node_007",
                        "condition": "用户明确拒绝部分维度但仍愿意继续选车",
                    }
                ],
            },
            {
                "state_id": "node_003",
                "state_name": "智能车型匹配",
                "transitions": [],
            },
            {
                "state_id": "node_007",
                "state_name": "转化记录收尾",
                "is_end_state": True,
                "transitions": [],
            },
            {
                "state_id": "node_009",
                "state_name": "转人工处理",
                "is_end_state": True,
                "transitions": [],
            },
        ]
    }
    out, notes = repair_exclusive_exits_and_continue_edges(payload)
    targets = {
        str(item.get("target_state_id"))
        for item in (out["sop_states"][0].get("transitions") or [])
    }
    assert "node_003" in targets, (targets, notes)
    assert "node_009" not in targets, (targets, notes)


def main() -> None:
    test_hierarchy_siblings()
    test_named_flat_card()
    test_enter_mentioned_stages_lock()
    test_confirmed_markdown_lock_and_enter_anchor_fill()
    test_long_clause_titles_shorten_to_enter_anchors()
    test_outcome_pair_is_not_serialized_as_sequence()
    test_strip_terminal_outbound()
    test_terminal_class_ignores_body()
    test_confirm_gate_does_not_block_audit_close()
    test_narrative_troubleshoot_locks_exclusive_leaves()
    test_prose_without_triage_does_not_invent_template_stages()
    test_llm_skeleton_keeps_dropped_compiler_leaves()
    test_fidelity_ops_and_entry_loop()
    test_named_flat_lantu()
    test_restore_numbered_child_edges()
    test_restore_sequence_parent_does_not_fanout()
    test_graph_ops_validators()
    test_short_name_strips_quoted_speech()
    test_container_parent_not_terminal()
    test_semicolon_mixed_reject_complete_splits()
    test_contract_advisories()
    test_safety_transition_skips_handoff()
    test_fidelity_named_stage_paraphrase()
    test_no_invented_safe_end()
    test_restore_missing_verify_failure_unit()
    test_restore_unlogin_negative_clause()
    test_restore_sop_states_uses_legal_keys()
    test_own_duty_if_clause_is_advisory()
    test_second_repair_connects_closing_cluster()
    test_exclusive_exit_splits_mixed_handoff()
    test_continue_edge_for_negative_only_gate()
    test_confirm_gate_gets_decline_exit()
    test_no_continue_from_agree_end_to_failure_sibling()
    test_no_continue_across_fanout_siblings()
    test_drop_default_close_when_business_edges_exist()
    test_weiguo_is_not_agree()
    test_reject_does_not_land_on_confirm()
    test_first_fail_lands_on_existing_fail_node()
    test_willing_continue_keeps_business_not_handoff()
    test_variable_description_values_language_merge()
    test_english_sanitize_does_not_blank_condition()
    print("verify_step389_quality_split: ok")


if __name__ == "__main__":
    main()
