"""从 API/CLI 注入 Step1 主 SOP 文本 + Step2 澄清问答，落盘到 output 目录供 Step3+ 续跑。"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List

from .sop_document_parser import parse_sop_document
from .sop_requirement_manifest import (
    build_requirement_manifest,
    source_sha256,
    write_requirement_manifest,
)


def collapse_unreferenced_flow_groups(backbone: Dict[str, Any]) -> Dict[str, Any]:
    """Keep documentation-only flow parents out of the executable graph."""
    from .business_text_utils import normalize_planned_transitions
    from .sop_hierarchy_semantics import extract_fixed_scripts

    nodes = [deepcopy(node) for node in (backbone.get("main_sop_nodes") or []) if isinstance(node, dict)]
    by_id = {
        str(node.get("node_id") or ""): node
        for node in nodes
        if node.get("node_id")
    }
    children: Dict[str, List[str]] = {}
    inbound = {
        str(edge.get("target_state_id") or "")
        for node in nodes
        for edge in node.get("transitions") or []
        if isinstance(edge, dict)
    }
    for node in nodes:
        parent = str(node.get("parent_node_id") or "")
        if parent in by_id:
            children.setdefault(parent, []).append(str(node.get("node_id") or ""))

    groups = {
        node_id
        for node_id, node in by_id.items()
        if node_id in children
        and node_id not in inbound
        and node_id != str(nodes[0].get("node_id") or "")
        and re.search(
            r"(?:流程|阶段|环节|flow|stage|process)",
            str(node.get("node_name") or ""),
            re.I,
        )
        and not node.get("is_end_state")
        and not (node.get("fixed_scripts") or extract_fixed_scripts(str(node.get("node_key_info") or "")))
    }
    if not groups:
        return backbone

    def descendants(group_id: str) -> set[str]:
        found: set[str] = set()
        pending = list(children.get(group_id) or [])
        while pending:
            child_id = pending.pop()
            if child_id in found:
                continue
            found.add(child_id)
            pending.extend(children.get(child_id) or [])
        return found

    for group_id in (node_id for node_id in by_id if node_id in groups):
        group = by_id[group_id]
        scoped = descendants(group_id)
        external_edges = [
            dict(edge)
            for edge in (group.get("transitions") or [])
            if isinstance(edge, dict)
            and str(edge.get("target_state_id") or "") not in scoped | groups
        ]
        for child_id in scoped - groups:
            child = by_id.get(child_id)
            if not child or child.get("is_end_state") is True:
                continue
            combined = [*(child.get("transitions") or []), *external_edges]
            child["transitions"] = normalize_planned_transitions(
                combined, valid_ids=set(by_id) - groups, self_id=child_id
            )

    remaining = [node for node in nodes if str(node.get("node_id") or "") not in groups]
    for node in remaining:
        parent = str(node.get("parent_node_id") or "")
        while parent in groups:
            parent = str((by_id.get(parent) or {}).get("parent_node_id") or "")
        if parent:
            node["parent_node_id"] = parent
            node["level"] = int((by_id.get(parent) or {}).get("level") or 1) + 1
        else:
            node.pop("parent_node_id", None)
            node["level"] = 1
    return {
        **backbone,
        "main_sop_nodes": remaining,
        "structural_group_node_ids": sorted(groups),
    }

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
    """统一走 sop_document_parser：Procedure 文档/Step1 markdown/@ 分隔/自由文字 → 标准节点 markdown。"""
    doc = parse_sop_document(step1_main_sop_file, title=title)
    return doc.normalized_markdown


def _finalize_seed_node(
    title: str,
    key_info_line: str,
    node_id: str,
    *,
    extra: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Prefer full node_name line over truncated markdown heading."""
    key_info = (key_info_line or title or "").strip()
    display_name = key_info if key_info else (title or node_id)
    node: Dict[str, Any] = {
        "node_id": node_id,
        "node_name": display_name,
        "node_key_info": key_info,
        "instruction": key_info,
        "exit_condition": "",
    }
    if extra:
        for key in (
            "section_path",
            "level",
            "parent_node_id",
            "hierarchy_kind",
            "semantic_role",
            "reference_section_paths",
            "source_unit_ids",
            "runtime_action",
            "runtime_directive",
            "business_outcome",
            "control_type",
            "semantic_terminal_class",
            "branch_marker",
            "is_end_state",
            "transitions",
            "instruction",
        ):
            if key in extra and extra[key] not in (None, ""):
                node[key] = extra[key]
    return node


def build_main_sop_backbone_from_markdown(md_text: str, *, sop_id: str = "main_sop_backbone_from_seed") -> Dict[str, Any]:
    nodes: List[Dict[str, Any]] = []
    current_title = ""
    current_fields: Dict[str, Any] = {}

    def _flush() -> None:
        nonlocal current_title, current_fields
        node_id = str(current_fields.get("node_id") or "").strip().strip("`").strip()
        if not node_id:
            current_title = ""
            current_fields = {}
            return
        extra: Dict[str, Any] = {}
        for key in (
            "section_path",
            "parent_node_id",
            "hierarchy_kind",
            "semantic_role",
            "runtime_action",
            "runtime_directive",
            "business_outcome",
            "control_type",
            "semantic_terminal_class",
            "branch_marker",
        ):
            val = str(current_fields.get(key) or "").strip().strip("`").strip()
            if val:
                extra[key] = val
        refs = str(current_fields.get("reference_section_paths") or "").strip().strip("`").strip()
        if refs:
            extra["reference_section_paths"] = [x.strip() for x in refs.split(",") if x.strip()]
        source_units = str(current_fields.get("source_unit_ids") or "").strip().strip("`").strip()
        if source_units:
            extra["source_unit_ids"] = [
                value.strip() for value in source_units.split(",") if value.strip()
            ]
        transitions = str(current_fields.get("transitions_json") or "").strip()
        if transitions:
            try:
                parsed_transitions = json.loads(transitions)
                if isinstance(parsed_transitions, list):
                    extra["transitions"] = [
                        item for item in parsed_transitions if isinstance(item, dict)
                    ]
            except Exception:
                pass
        if str(current_fields.get("is_end_state") or "").strip().lower() in {"true", "1", "yes"}:
            extra["is_end_state"] = True
        instruction = str(current_fields.get("instruction") or "").strip()
        if instruction:
            extra["instruction"] = instruction
        level_raw = str(current_fields.get("level") or "").strip()
        if level_raw.isdigit():
            extra["level"] = int(level_raw)
        # 优先完整语义（node_key_info/instruction），短标签仅作展示名
        key_line = (
            str(current_fields.get("node_key_info") or "").strip()
            or str(current_fields.get("instruction") or "").strip()
            or str(current_fields.get("node_name") or "").strip()
        )
        display_name = str(current_fields.get("node_name") or "").strip() or key_line
        seed = _finalize_seed_node(
            current_title,
            key_line,
            node_id,
            extra=extra or None,
        )
        if display_name and display_name != key_line:
            seed["node_name"] = display_name
        nodes.append(seed)
        current_title = ""
        current_fields = {}

    for raw in (md_text or "").splitlines():
        s = raw.strip()
        if s.startswith("## "):
            if current_fields.get("node_id"):
                _flush()
            heading = s[3:].strip()
            heading_match = re.match(
                r"^\d+(?:\.\d+)*\.\s+(?P<title>.+)$", heading
            )
            current_title = (
                heading_match.group("title").strip()
                if heading_match
                else heading
            )
            current_fields = {}
            continue
        m = re.match(r"^-\s*([A-Za-z0-9_]+)\s*:\s*(.*)$", s)
        if m:
            current_fields[m.group(1)] = m.group(2).strip()
            continue
    if current_fields.get("node_id"):
        _flush()
    inline_flow_tree = any(
        str(node.get("hierarchy_kind") or "").strip().lower()
        in {"inline_flow", "inline_flow_tree"}
        or bool(node.get("source_unit_ids"))
        for node in nodes
        if isinstance(node, dict)
    )
    if (
        any(str(node.get("parent_node_id") or "") for node in nodes)
        and not inline_flow_tree
    ):
        from .sop_hierarchy_semantics import annotate_hierarchy_semantics

        nodes, semantic_diagnostics = annotate_hierarchy_semantics(nodes)
    else:
        semantic_diagnostics = []
    return {
        "sop_id": sop_id,
        "sop_type": "main",
        "frozen": True,
        "main_sop_nodes": nodes,
        "semantic_diagnostics": semantic_diagnostics,
    }


def build_answers_document(questions: List[Dict[str, str]], business_desc: str) -> Dict[str, Any]:
    from .clarification_semantics import detect_clarification_low_signal

    payload: Dict[str, Any] = {
        "questions": [],
        "business_desc": (business_desc or "").strip(),
        "clarification_low_signal": detect_clarification_low_signal(questions),
    }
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
    source_main_sop_text: str = "",
    source_main_sop_markdown: str = "",
    planned_main_sop_markdown: str = "",
    source_mode: str = "",
    requirement_manifest: Dict[str, Any] | None = None,
) -> None:
    step1_dir = output_root / "step1_objective_alignment_main_sop"
    step2_dir = output_root / "step2_requirement_clarification"
    step1_dir.mkdir(parents=True, exist_ok=True)
    step2_dir.mkdir(parents=True, exist_ok=True)

    source_text = (source_main_sop_text or source_main_sop_markdown or main_sop_markdown).strip()
    source_markdown = (source_main_sop_markdown or main_sop_markdown).strip()
    source_doc = parse_sop_document(source_text)
    mode = str(source_mode or "").strip().lower()
    if mode not in {"flat", "hierarchy"}:
        mode = "hierarchy" if source_doc.hierarchy_detected else "flat"
    manifest = requirement_manifest if isinstance(requirement_manifest, dict) else None
    if manifest is None:
        source_backbone = build_main_sop_backbone_from_markdown(source_markdown)
        manifest = build_requirement_manifest(
            source_text,
            source_mode=mode,
            nodes=source_backbone.get("main_sop_nodes") or [],
            parse_diagnostics=source_doc.parse_diagnostics,
        )

    # main_sop.md remains the generation input for compatibility. Gate source is immutable.
    (step1_dir / "main_sop.md").write_text(main_sop_markdown.strip() + "\n", encoding="utf-8")
    (step1_dir / "main_sop.raw.txt").write_text(source_text + "\n", encoding="utf-8")
    (step1_dir / "main_sop.source.md").write_text(source_markdown + "\n", encoding="utf-8")
    if planned_main_sop_markdown.strip():
        (step1_dir / "main_sop.planned.md").write_text(
            planned_main_sop_markdown.strip() + "\n", encoding="utf-8"
        )
    source_metadata = {
        "source_mode": mode,
        "source_sha256": source_sha256(source_text),
        "source_markdown_sha256": source_sha256(source_markdown),
        "generation_sha256": source_sha256(main_sop_markdown),
        "planned": bool(planned_main_sop_markdown.strip()),
        "parse_mode": source_doc.parse_mode,
        "parse_diagnostics": source_doc.parse_diagnostics,
    }
    (step1_dir / "main_sop_source.json").write_text(
        json.dumps(source_metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_requirement_manifest(step1_dir / "sop_requirement_manifest.json", manifest)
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
                "main_sop_source": source_metadata,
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
        source_main_sop_text=resolved,
        source_main_sop_markdown=main_sop_markdown,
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
