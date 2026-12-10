#!/usr/bin/env python3
"""无格式 SOP → LLM 骨架：触发条件 / JSON 解析 / markdown 语义保真（不调真实 LLM）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.utils.parlant_resume_seed import build_main_sop_backbone_from_markdown
from mining_agents.utils.sop_document_parser import build_normalized_markdown, parse_sop_document
from mining_agents.utils.sop_llm_skeleton import (
    parse_skeleton_llm_response,
    should_plan_sop_skeleton_via_llm,
)


def main() -> None:
    # 1) 有层级格式 → 不启用 LLM（确定性格式解析）
    doc_h = parse_sop_document(
        "# Procedure\n1. 开场\n2. 排查\n3. 收尾\n\n# Referance file:\n无。"
    )
    assert doc_h.hierarchy_detected
    assert not should_plan_sop_skeleton_via_llm(doc_h)

    # 1b) 深层编号（1.2.1）有格式 → 不走 LLM
    deep = (
        "# Procedure\n"
        "1. 开场\n1.1 意图确认\n1.2 办理准备\n1.2.1 判断是否登录\n"
        "1.2.2 高危转人工\n1.2.3 查询合同\n2. 合同分流\n2.1 自营\n2.2 合作方\n"
        "3. 办理与挽留\n3.1 选合同\n3.2 条件判断\n3.3 挽留\n3.4 预约\n4. 结束\n"
        "\n# Referance file:\n无。"
    )
    doc_deep = parse_sop_document(deep)
    assert doc_deep.hierarchy_detected
    assert not should_plan_sop_skeleton_via_llm(doc_deep)

    # 1c) 上游若把换行双重转义为字面量反斜杠+n，解析结果仍须与真实换行一致。
    escaped_deep = deep.replace("\n", "\\n")
    doc_escaped_deep = parse_sop_document(escaped_deep)
    assert doc_escaped_deep.hierarchy_detected
    assert len(doc_escaped_deep.nodes) == len(doc_deep.nodes)
    assert [node.get("section_path") for node in doc_escaped_deep.nodes] == [
        node.get("section_path") for node in doc_deep.nodes
    ]

    # 2) 无层级短文 → 不启用
    doc_short = parse_sop_document("# Procedure\n开场问候后收尾。\n\n# Referance file:\n无。")
    assert not doc_short.hierarchy_detected
    assert not should_plan_sop_skeleton_via_llm(doc_short)

    # 3) 无层级长文 → 启用
    long_proc = (
        "邮件与卡片未收到排障：先做问题分类；邮件排查查垃圾箱与白名单；"
        "卡密排查确认分开寄送与重寄；注册报错按三分支处理；"
        "人工升级收尾并全局建工单。禁止编造未授权补偿方案。"
    )
    assert len(long_proc) >= 80
    doc_f = parse_sop_document(
        f"# Procedure\n{long_proc}\n\n# Referance file:\n无。"
    )
    assert not doc_f.hierarchy_detected
    assert should_plan_sop_skeleton_via_llm(doc_f)

    # 4) LLM JSON → nodes
    raw = json.dumps(
        {
            "stages": [
                {
                    "node_name": "问题分类",
                    "body": "确认邮件/卡密/注册三类之一",
                    "level": 1,
                    "section_path": "1",
                },
                {
                    "node_name": "邮件未收到排查",
                    "body": "垃圾箱/白名单/重申",
                    "level": 1,
                    "section_path": "2",
                },
                {
                    "node_name": "卡密未收到排查",
                    "body": "分开寄送/重寄",
                    "level": 1,
                    "section_path": "3",
                },
                {
                    "node_name": "注册报错排查",
                    "body": "Not Found 等三分支",
                    "level": 1,
                    "section_path": "4",
                },
                {
                    "node_name": "人工升级收尾",
                    "body": "标准话术转人工并建单",
                    "level": 1,
                    "section_path": "5",
                },
            ]
        },
        ensure_ascii=False,
    )
    nodes = parse_skeleton_llm_response(raw)
    assert len(nodes) == 5
    assert nodes[0]["hierarchy_kind"] == "llm_skeleton"
    assert "垃圾箱" in str(nodes[1].get("node_key_info") or "")
    assert "邮件" in str(nodes[1].get("node_name") or "")

    # 5) markdown 写出 node_key_info，backbone 读回完整语义
    md = build_normalized_markdown(nodes, reference_text="无。", title="# Step1 主SOP（LLM 语义骨架）")
    assert "node_key_info:" in md
    bb = build_main_sop_backbone_from_markdown(md)
    bb_nodes = bb.get("main_sop_nodes") or []
    assert len(bb_nodes) == 5
    assert "建单" in str(bb_nodes[-1].get("node_key_info") or "")
    # 短标签保留在 node_name
    assert len(str(bb_nodes[0].get("node_name") or "")) <= 40

    print("verify_sop_llm_skeleton: OK")


if __name__ == "__main__":
    main()
