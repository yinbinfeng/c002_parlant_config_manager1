#!/usr/bin/env python3
"""
clarification_answers_parser.py
文件格式: Python 源码

从 Step2 生成的 `step2_clarification_questions.md`（或旧版 `step1_clarification_questions.md`）中解析「您的回答」代码块，
得到 question_id -> answer 文本，供 Step2+ 注入提示词。
"""

from __future__ import annotations

import re
import copy
from pathlib import Path
from typing import Any, Dict, List, Mapping, Union

# 与 step2_questions.json 同步落盘时，answer 的初始占位（人工替换为真实答案）
DEFAULT_ANSWER_PLACEHOLDER = "用户输入的答案"

_PLACEHOLDER_MARKERS = (
    "请填写您的回答",
    "（请填写）",
    "(请填写)",
    "请填写",
)


def _is_placeholder(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    if s == DEFAULT_ANSWER_PLACEHOLDER:
        return True
    for m in _PLACEHOLDER_MARKERS:
        if m in s and len(s) < 80:
            return True
    return False


def parse_clarification_answers_from_markdown(text: str) -> Dict[str, str]:
    """解析 Markdown 全文，返回 question_id -> 回答正文。

    期望结构（与 RequirementAnalystAgent 生成一致）::

        ### 🔴 1: 问题标题
        ...
        **您的回答**:

        ```
        用户填写内容
        ```
    """
    out: Dict[str, str] = {}
    if not (text or "").strip():
        return out

    # 按「### ... 数字:」分段，再在每段内找 **您的回答** 与紧随的 ``` 围栏
    section_re = re.compile(
        r"^###[^\n]*?(\d+)\s*:[^\n]*\n"
        r"(.*?)"
        r"(?=^###\s|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    for m in section_re.finditer(text):
        qid = m.group(1).strip()
        chunk = m.group(2) or ""
        # 优先匹配标准 fenced code block；若用户漏写闭合 ```，回退到分隔线/段末
        ans_m = re.search(
            r"\*\*您的回答\*\*\s*:\s*\n+\s*```\s*\n(.*?)```",
            chunk,
            re.DOTALL,
        )
        if ans_m:
            raw = (ans_m.group(1) or "").strip()
        else:
            fallback_m = re.search(
                r"\*\*您的回答\*\*\s*:\s*\n+\s*```\s*\n(.*?)(?=\n---\s*\n|\Z)",
                chunk,
                re.DOTALL,
            )
            if not fallback_m:
                continue
            raw = (fallback_m.group(1) or "").strip()
        if _is_placeholder(raw):
            continue
        out[qid] = raw

    return out


def build_step2_clarification_answers_document(
    *,
    questions_json_path: Path,
    questions_fallback: List[Mapping[str, Any]],
    business_desc: str,
    placeholder: str = DEFAULT_ANSWER_PLACEHOLDER,
) -> Dict[str, Any]:
    """生成与 ``step2_questions.json`` 同构的文档，仅多 ``answer`` 字段（默认占位文案）。

    优先从已落盘的 ``step2_questions.json`` 深拷贝结构，保证与问题文件完全一致。
    """
    doc: Dict[str, Any] = {"questions": [], "business_desc": (business_desc or "").strip()}
    if questions_json_path.exists():
        try:
            from .file_utils import read_json

            raw = read_json(str(questions_json_path))
            if isinstance(raw, dict) and isinstance(raw.get("questions"), list):
                doc["business_desc"] = (raw.get("business_desc") or business_desc or "").strip()
                for q in raw["questions"]:
                    if not isinstance(q, dict):
                        continue
                    item = {k: v for k, v in q.items() if k != "answer"}
                    item["answer"] = placeholder
                    doc["questions"].append(item)
                return doc
        except Exception:
            pass

    for q in questions_fallback or []:
        if not isinstance(q, dict):
            continue
        doc["questions"].append(
            {
                "id": str(q.get("id", "")),
                "question": q.get("question", ""),
                "category": q.get("category", ""),
                "priority": q.get("priority", ""),
                "rationale": q.get("rationale", ""),
                "answer": placeholder,
            }
        )
    return doc


def merge_flat_answers_into_document(
    doc: Dict[str, Any],
    id_to_answer: Dict[str, str],
    *,
    placeholder: str = DEFAULT_ANSWER_PLACEHOLDER,
) -> Dict[str, Any]:
    """将 Markdown 解析得到的 id->回答合并进答案文档。"""
    out = copy.deepcopy(doc) if doc else {"questions": [], "business_desc": ""}
    qs = out.get("questions")
    if not isinstance(qs, list):
        return out
    for item in qs:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id", "")).strip()
        if qid and qid in id_to_answer:
            val = (id_to_answer[qid] or "").strip()
            if val:
                item["answer"] = val
            else:
                item["answer"] = placeholder
    return out


def answers_document_to_flat_map(
    doc: Union[Dict[str, Any], None],
    *,
    placeholder: str = DEFAULT_ANSWER_PLACEHOLDER,
) -> Dict[str, str]:
    """从答案文档提取 id->回答，供后续步骤注入；占位或未填视为无回答。"""
    if not doc or not isinstance(doc, dict):
        return {}
    qs = doc.get("questions")
    if not isinstance(qs, list):
        return {}
    out: Dict[str, str] = {}
    for item in qs:
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id", "")).strip()
        ans = (item.get("answer") or "").strip()
        if not qid:
            continue
        if not ans or ans == placeholder:
            continue
        if _is_placeholder(ans):
            continue
        out[qid] = ans
    return out


def clarification_payload_to_flat_map(data: Any) -> Dict[str, str]:
    """兼容：新格式（含 questions 数组）、旧格式（扁平 id->str）。"""
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("questions"), list):
        return answers_document_to_flat_map(data)
    out: Dict[str, str] = {}
    for k, v in data.items():
        if k in ("business_desc", "questions") or isinstance(v, (dict, list)):
            continue
        if isinstance(v, str) and v.strip():
            sk = str(k).strip()
            if sk:
                out[sk] = v.strip()
    return out


def parse_clarification_answers_from_markdown_file(path: Path) -> Dict[str, str]:
    """从文件路径读取并解析。"""
    if not path.exists():
        return {}
    try:
        return parse_clarification_answers_from_markdown(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def load_clarification_answers_with_fallback(
    *,
    context: dict,
    step1_dir: Path,
) -> Dict[str, str]:
    """优先使用 context；否则读 step2_clarification_answers.json（或旧命名）；再否则解析 MD。

    参数名 ``step1_dir`` 历史遗留，实为「需求澄清」输出目录（现为 ``step2_requirement_clarification``）。
    """
    raw = context.get("clarification_answers")
    if isinstance(raw, dict) and raw:
        flat = clarification_payload_to_flat_map(raw)
        if flat:
            return flat
        # 旧：纯扁平且无 questions 键
        if "questions" not in raw:
            return {str(k): str(v).strip() for k, v in raw.items() if str(v).strip()}

    for json_name in ("step2_clarification_answers.json", "step1_clarification_answers.json"):
        json_path = step1_dir / json_name
        if json_path.exists():
            try:
                from .file_utils import read_json

                data = read_json(str(json_path))
                if isinstance(data, dict) and data:
                    flat = clarification_payload_to_flat_map(data)
                    if flat:
                        return flat
                    if "questions" not in data:
                        return {str(k): str(v).strip() for k, v in data.items() if str(v).strip()}
            except Exception:
                pass

    for md_name in ("step2_clarification_questions.md", "step1_clarification_questions.md"):
        md_path = step1_dir / md_name
        if md_path.exists():
            return parse_clarification_answers_from_markdown_file(md_path)
    return {}
