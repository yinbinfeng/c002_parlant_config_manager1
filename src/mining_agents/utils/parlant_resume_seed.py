"""从 API/CLI 注入 Step1 主 SOP 文本 + Step2 澄清问答，落盘到 output 目录供 Step3+ 续跑。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List


def resolve_step1_main_sop_raw_for_seed(raw: str) -> str:
    """若入参为可读文件路径则读入内容，否则返回原字符串（与 Step2 对 step1_main_sop_file 的解析一致）。"""
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        p = Path(s).resolve()
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return s


def build_main_sop_markdown_from_text(step1_main_sop_file: str, *, title: str = "# Step1 主SOP（注入）") -> str:
    explicit_input = (step1_main_sop_file or "").strip()
    if not explicit_input:
        return ""
    if "\n" in explicit_input or "## " in explicit_input:
        return explicit_input.strip()
    parts = [p.strip() for p in explicit_input.split("@") if p and p.strip()]
    if not parts:
        return ""
    lines = [title, ""]
    for idx, text in enumerate(parts, start=1):
        semantic_title = " ".join(text.split())[:80] or f"Node {idx}"
        lines.extend(
            [
                f"## {idx}. {semantic_title}",
                f"- node_name: {text}",
                f"- node_id: `node_{idx:03d}`",
                "",
            ]
        )
    return "\n".join(lines).strip()


def build_main_sop_backbone_from_markdown(md_text: str, *, sop_id: str = "main_sop_backbone_from_seed") -> Dict[str, Any]:
    nodes: List[Dict[str, Any]] = []
    current_title = ""
    current_node_key_info = ""
    current_node_id = ""
    for raw in (md_text or "").splitlines():
        s = raw.strip()
        if s.startswith("## "):
            if current_node_id:
                nodes.append(
                    {
                        "node_id": current_node_id,
                        "node_name": current_title,
                        "node_key_info": current_node_key_info,
                    }
                )
            heading = s[3:].strip()
            if ". " in heading:
                parts = heading.split(". ", 1)
                current_title = parts[1].strip() if parts[0].isdigit() and len(parts) > 1 else heading
            else:
                current_title = heading
            current_node_key_info = ""
            current_node_id = ""
            continue
        if s.startswith("- node_name:"):
            current_node_key_info = s.split(":", 1)[1].strip()
            continue
        if s.startswith("- node_id:"):
            current_node_id = s.split(":", 1)[1].strip().strip("`").strip()
            continue
    if current_node_id:
        nodes.append(
            {
                "node_id": current_node_id,
                "node_name": current_title,
                "node_key_info": current_node_key_info,
            }
        )
    return {
        "sop_id": sop_id,
        "sop_type": "main",
        "frozen": True,
        "main_sop_nodes": nodes,
    }


def build_answers_document(questions: List[Dict[str, str]], business_desc: str) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"questions": [], "business_desc": (business_desc or "").strip()}
    for idx, item in enumerate(questions or [], start=1):
        payload["questions"].append(
            {
                "id": f"q{idx}",
                "question": str(item.get("question", "")).strip(),
                "category": "",
                "priority": "",
                "rationale": "",
                "answer": str(item.get("answer", "")).strip(),
            }
        )
    return payload


def write_step1_step2_seed_files(
    *,
    output_root: Path,
    main_sop_markdown: str,
    main_sop_backbone: Dict[str, Any],
    answers_document: Dict[str, Any],
    business_desc: str,
    business_scenario: str,
) -> None:
    step1_dir = output_root / "step1_objective_alignment_main_sop"
    step2_dir = output_root / "step2_requirement_clarification"
    step1_dir.mkdir(parents=True, exist_ok=True)
    step2_dir.mkdir(parents=True, exist_ok=True)

    (step1_dir / "main_sop.md").write_text(main_sop_markdown.strip() + "\n", encoding="utf-8")
    (step1_dir / "main_sop_backbone.json").write_text(
        json.dumps(main_sop_backbone, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (step1_dir / "result.json").write_text(
        json.dumps(
            {
                "source_business_desc": business_desc,
                "source_business_scenario": business_scenario,
                "main_sop_backbone": main_sop_backbone,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (step2_dir / "step2_clarification_answers.json").write_text(
        json.dumps(answers_document, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def seed_step1_step2_for_step3_resume(
    *,
    output_root: Path,
    step1_main_sop_text: str,
    business_desc: str,
    business_scenario: str,
    questions: List[Dict[str, str]],
) -> None:
    """写入 Step1/Step2 最小产物，供 `--start-step 3` 与 FastAPI question-confirm 使用。"""
    resolved = resolve_step1_main_sop_raw_for_seed(step1_main_sop_text)
    main_sop_markdown = build_main_sop_markdown_from_text(resolved)
    if not main_sop_markdown:
        raise ValueError("step1_main_sop_file / sop 不能为空")
    main_sop_backbone = build_main_sop_backbone_from_markdown(main_sop_markdown)
    if not (main_sop_backbone.get("main_sop_nodes") or []):
        raise ValueError("无法从主 SOP 文本解析出节点，请检查格式（markdown 或 A@B@C@）")
    answers_document = build_answers_document(questions, business_desc)
    write_step1_step2_seed_files(
        output_root=output_root,
        main_sop_markdown=main_sop_markdown,
        main_sop_backbone=main_sop_backbone,
        answers_document=answers_document,
        business_desc=business_desc,
        business_scenario=business_scenario,
    )


def parse_questions_json(raw: str) -> List[Dict[str, str]]:
    """解析 CLI `--questions` JSON 字符串，格式为 [{\"question\":\"\",\"answer\":\"\"}, ...]。"""
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("--questions 必须是 JSON 数组")
    out: List[Dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        q = str(item.get("question", "")).strip()
        a = str(item.get("answer", "")).strip()
        if not q:
            continue
        out.append({"question": q, "answer": a})
    if not out:
        raise ValueError("--questions 解析后无有效条目（至少需要 question 非空）")
    return out
