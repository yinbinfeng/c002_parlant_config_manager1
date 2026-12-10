"""SOP 输入文本统一解析。

支持四种输入形态，统一产出「标准节点 markdown + 节点列表 + 参考文本」：

1. ``# Procedure`` / ``# Referance file:`` 文档（新契约）：Procedure 段为 SOP
   纯文本，Referance 段为附加参考说明；Procedure 文本经确定性启发式分段为
   语义步骤，转成标准节点 markdown；Referance 原文随 markdown 末尾保留，
   并单独以 ``reference_text`` 透出供 prompt 使用。
2. Step1 结构化 markdown（含 ``- node_id:`` 字段行）：原样透传。
3. ``A@B@C@`` 分隔文本（旧契约，兼容保留）。
4. 其他自由文字：整体视为 Procedure 文本处理。

层级关系（多类型）：
- 点分数字：``1`` / ``1.1`` / ``1.2.1``
- 中文序号：``一、`` / ``（一）`` / ``(1)``
- Step 标记：``第N步`` / ``Step N``
- 字母序号：``a.`` / ``A)``
- 项目符号缩进：``-`` / ``*``（按前导空白分层）
- Markdown 标题：``#`` / ``##`` / ``###``（排除 Procedure/Referance）

解析过程为确定性启发式（不调用 LLM），保证接口2/接口3 对同一输入产出一致。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

# 兼容历史契约拼写 "Referance file:" 与正确拼写 "Reference file:"，大小写不敏感。
# 注意：标题后若与正文同一行（如「# Procedure\ 流程描述…」），只吃掉标题前缀，
# 正文必须留给后续分段；禁止用 [^\n]*$ 吞掉整行（会导致 procedure 为空、sopMarkdown=""）。
_PROCEDURE_HEADING_RE = re.compile(
    r"^\s*#\s*procedure\b\s*[\\:：]?\s*",
    re.IGNORECASE | re.MULTILINE,
)
_REFERENCE_HEADING_RE = re.compile(
    r"^\s*#\s*refer[ea]nce\s*file\b\s*[\\:：]?\s*",
    re.IGNORECASE | re.MULTILINE,
)

# 点分数字：优先匹配完整 1.2.1，再匹配 1. / 1、
_NODE_HEADING_RE = re.compile(
    r"^\s*节点\s*(?P<marker>\d+(?:\.\d+)*)"
    r"(?:\s*[:：]\s*|\s+)(?P<body>\S.*)$"
)
_BRACKET_NODE_HEADING_RE = re.compile(
    r"^\s*\[\s*节点\s*(?P<marker>\d+)\s*[:：]\s*(?P<title>[^\]]+?)\s*\]\s*$"
)
_NUMBERED_ACTION_HEADING_RE = re.compile(
    r"^\s*##\s+(?P<marker>\d{1,3})\.\s+(?P<title>[^\n]+?)\s*$"
)
_NUMBERED_FIXED_SCRIPT_LABEL_RE = re.compile(
    r"\*\*固定话术(?:（[^）]{1,24}）)?[：:]\*\*"
)
_BRACKET_NODE_TARGET_RE = re.compile(
    r"\[\s*节点\s*(?P<marker>\d+)\s*(?:[:：]\s*(?P<title>[^\]]+?))?\s*\]"
)
_BRACKET_ROBOT_RE = re.compile(r"^\s*机器人(?:（[^）]*）)?\s*[:：]\s*(?P<speech>.+)$")
_BRACKET_SPEECH_RE = re.compile(r"^[“\"「](?P<speech>.+?)[”\"」]\s*$")
_DOTTED_NUM_RE = re.compile(
    r"^\s*(?P<marker>\d+(?:\.\d+)+)\s*[.、)）:：]?\s*"
    r"(?P<body>(?![万亿元年月日%％])\S.*)$"
)
_SINGLE_NUM_RE = re.compile(
    r"^\s*(?P<marker>\d{1,3})(?:(?:\s*[.、)）:：]\s*)|\s+)"
    r"(?P<body>\S.*)$"
)
_CN_CHAPTER_RE = re.compile(
    r"^\s*(?P<marker>[一二三四五六七八九十百零两]{1,4})\s*、\s*(?P<body>\S.*)$"
)
_CN_PAREN_RE = re.compile(
    r"^\s*(?P<marker>[（(][一二三四五六七八九十百零两\d]{1,4}[）)])\s*(?P<body>\S.*)$"
)
_STEP_RE = re.compile(
    r"^\s*(?P<marker>第\s*[一二三四五六七八九十百零两\d]+\s*(?:步|阶段|环节)|step\s*\d+)\s*[:：.]?\s*(?P<body>\S.*)$",
    re.IGNORECASE,
)
_LETTER_RE = re.compile(
    r"^\s*(?P<marker>[A-Za-z])\s*[.)）]\s+(?P<body>\S.*)$"
)
_CIRCLED_RE = re.compile(
    r"^\s*(?P<marker>[①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳])\s*(?P<body>\S.*)$"
)
_BULLET_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<marker>[-*•·▪◦])\s+(?P<body>\S.*)$"
)
_MD_HEADING_RE = re.compile(
    r"^(?P<marker>#{1,6})\s+(?P<body>\S.*)$"
)
_INLINE_NODE_BOUNDARY_RE = re.compile(
    r"(?P<prefix>^|[；;。]\s*|[”’'\"‘]\s+|\s+)"
    r"(?P<marker>节点\s*\d+(?:\.\d+)*\s*[:：])\s*"
    r"(?=\S)"
)
_INLINE_DOTTED_BOUNDARY_RE = re.compile(
    r"(?P<prefix>^|[；;。]\s*|[”’'\"‘]\s+)"
    r"(?P<marker>\d+(?:\.\d+){1,4})\s*[.、)）:：]?\s*"
    r"(?=(?![万亿元年月日%％])\S)"
)
_RESIDUAL_NODE_MARKER_RE = re.compile(
    r"(?:^|[；;。]\s*|[”’'\"‘]\s+|\s+)"
    r"(?P<marker>节点\s*\d+(?:\.\d+)*\s*[:：])\s*"
    r"(?=\S)"
)
_RESIDUAL_MARKER_RE = re.compile(
    r"(?:^|[；;。]\s*|[”’'\"‘]\s+)"
    r"(?P<marker>\d+(?:\.\d+){1,4})\s*[.、)）:：]?\s*"
    r"(?=(?![万亿元年月日%％])\S)"
)
_TITLE_ROUTE_HINT_RE = re.compile(
    r"^(?:进入|返回|回到|转入|跳转|继续|根据|确认后|话术|说明|直接进入|节点\s*\d|若|如果|当)",
    re.IGNORECASE,
)
_BRANCH_DECLARATION_LEAD_RE = re.compile(
    r"^(?:若|如果|当|否则|"
    r"商家|商户|客户|用户|接听方|对方|系统|页面|坐席|客服|"
    r"[\u4e00-\u9fff]{0,8}(?:回复|回答|表示|反馈|选择|要求|询问|无回应)|"
    r"(?:再次|继续|第[一二三四五六七八九十\d]+次).{0,8}(?:拒绝|确认|同意|表示))"
)
_SHARED_POLICY_RE = re.compile(
    r"^(?:特殊流程|通用流程|通用处理|异常处理|全局规则|统一规则)"
)
_SHARED_POLICY_SCOPE_RE = re.compile(
    r"(?:任意节点|所有节点|各节点|办单过程中|办理过程中|全流程|全过程)"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；!?;])\s*")

_FLAT_MAX_STEPS = 12
_HIER_MAX_STEPS = 200
_LEGACY_CLOSING_NODE = "礼貌完成安全收尾，记录关键结果、后续动作和不再联系等用户要求"

_CN_NUM_MAP = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


@dataclass
class SopDocument:
    source_format: str  # procedure_document | step1_markdown | at_separated | free_text
    procedure_text: str
    reference_text: str
    nodes: List[Dict[str, Any]] = field(default_factory=list)
    normalized_markdown: str = ""
    hierarchy_detected: bool = False
    parse_mode: str = "flat"
    parse_diagnostics: Dict[str, Any] = field(default_factory=dict)
    primary_layout: str = "plain_flat"
    features: Dict[str, bool] = field(default_factory=dict)
    segments: List[Dict[str, Any]] = field(default_factory=list)
    source_units: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Metadata is additive and must never make a legacy parse fail.
        try:
            refresh_sop_document_metadata(self)
        except Exception:
            pass


SopStructureMode = Literal["auto", "flat", "hierarchy"]


def classify_sop_structure(
    nodes: List[Dict[str, Any]] | None,
    *,
    requested_mode: SopStructureMode | str = "auto",
) -> Literal["flat", "hierarchy"]:
    """Return one authoritative structure mode for the whole pipeline.

    ``llm_skeleton`` levels describe semantic grouping produced by Step2; they
    are not evidence that the source document has an explicit hierarchy.
    """
    mode = str(requested_mode or "auto").strip().lower()
    if mode in {"flat", "hierarchy"}:
        return mode  # type: ignore[return-value]
    if mode != "auto":
        raise ValueError("sopStructureMode must be one of: auto, flat, hierarchy")

    items = [node for node in (nodes or []) if isinstance(node, dict)]
    if not items:
        return "flat"
    if len(items) >= 2 and all(
        str(node.get("hierarchy_kind") or "").strip().lower() == "bracketed_node"
        and "**执行动作" in str(node.get("source_body") or "")
        and "**处理分支" in str(node.get("source_body") or "")
        for node in items
    ):
        return "hierarchy"
    kinds = {
        str(node.get("hierarchy_kind") or "").strip().lower()
        for node in items
        if str(node.get("hierarchy_kind") or "").strip()
    }
    if kinds and all(kind.startswith("inline_flow") for kind in kinds):
        return "flat"
    if kinds and kinds <= {
        "llm_skeleton",
        "flat",
        "flat_stage_compiler",
        "named_flat_lock",
        "flat_compiler_lock",
        "flat_source_lock",
    }:
        return "flat"

    explicit_parent_links = sum(
        1
        for node in items
        if str(node.get("parent_node_id") or "").strip()
        and str(node.get("hierarchy_kind") or "").strip().lower() != "llm_skeleton"
    )
    explicit_deep_nodes = sum(
        1
        for node in items
        if int(node.get("level") or 1) > 1
        and str(node.get("hierarchy_kind") or "").strip().lower() != "llm_skeleton"
    )
    return "hierarchy" if explicit_parent_links and explicit_deep_nodes else "flat"


@dataclass
class _HierLine:
    kind: str
    marker: str
    level: int
    body: str


def normalize_sop_line_breaks(raw_text: str) -> str:
    """统一 SOP 换行，并在整段文本疑似被 JSON 双重转义时解码一层。"""
    normalized = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    # Some API clients serialize the first Markdown node as
    # ``# Procedure\ ## 1. ...``.  The backslash is a line-break escape, not
    # part of the business title; keep numbered node boundaries intact.
    normalized = re.sub(
        r"(?im)(^#[ \t]*procedure\b)[ \t]*\\[ \t]*(?=##[ \t]+\d{1,3}\.)",
        r"\1\n",
        normalized,
    )
    normalized = re.sub(
        r"(?m)^([ \t]*)\\(?=##[ \t]+\d{1,3}\.)",
        r"\1",
        normalized,
    )
    escaped_count = normalized.count("\\n") + normalized.count("\\r")
    actual_count = normalized.count("\n")
    if escaped_count < 2 or (
        actual_count > 1 and escaped_count < actual_count * 2
    ):
        return normalized
    return (
        normalized.replace("\\r\\n", "\n")
        .replace("\\n", "\n")
        .replace("\\r", "\n")
    )


def _read_if_file_path(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        p = Path(s).resolve()
        if p.is_file():
            return normalize_sop_line_breaks(
                p.read_text(encoding="utf-8")
            ).strip()
    except Exception:
        pass
    return normalize_sop_line_breaks(s)


def _split_procedure_reference(text: str) -> tuple[str, str, bool]:
    """切分 Procedure / Referance 段。返回 (procedure, reference, matched)。

    注意：标题正则末尾 ``\\s*`` 可能吞掉 Procedure 与 Referance 之间的空行，
    使 ``proc_m.end()`` 落到 Referance 标题上；此时必须钳制到 ``ref_m.start()``，
    否则空 Procedure 会被误判为正文 ``# Procedure``。
    """
    proc_m = _PROCEDURE_HEADING_RE.search(text)
    ref_m = _REFERENCE_HEADING_RE.search(text)
    if not proc_m and not ref_m:
        return text, "", False

    if proc_m and ref_m and proc_m.start() <= ref_m.start():
        proc_body_start = proc_m.end()
        if proc_body_start > ref_m.start():
            proc_body_start = ref_m.start()
        procedure = text[proc_body_start:ref_m.start()]
        reference = text[ref_m.end():]
    elif ref_m and proc_m and ref_m.start() < proc_m.start():
        ref_body_start = ref_m.end()
        if ref_body_start > proc_m.start():
            ref_body_start = proc_m.start()
        reference = text[ref_body_start:proc_m.start()]
        procedure = text[proc_m.end():]
    elif ref_m:
        procedure = text[: ref_m.start()]
        reference = text[ref_m.end():]
    else:
        procedure = text[proc_m.end():]
        reference = ""
    return procedure.strip(), reference.strip(), True


_EMPTY_REFERENCE_MARKERS = frozenset(
    {"", "无", "无。", "none", "n/a", "na", "null", "-", "—", "－"}
)


def _is_empty_reference_text(text: str) -> bool:
    return str(text or "").strip().lower() in _EMPTY_REFERENCE_MARKERS


def promote_thin_procedure_from_reference(
    raw: str,
    *,
    min_procedure_chars: int = 5,
) -> tuple[str, bool]:
    """Procedure 正文过短/为空时，用 Referance file 正文回填。

    规则（接口2 契约）：
    - Procedure 段去空白后长度 < ``min_procedure_chars``（默认 5）或为空；
    - 且 Referance file 段非空（且不是「无」类占位）；
    - 则输出：``# Procedure\\n{reference}\\n\\n# Referance file:\\n无。``

    Returns:
        (normalized_sop, promoted)
    """
    text = normalize_sop_line_breaks(str(raw or "")).strip()
    if not text:
        return text, False
    procedure, reference, matched = _split_procedure_reference(text)
    if not matched:
        return text, False
    if len(procedure.strip()) >= int(min_procedure_chars):
        return text, False
    if _is_empty_reference_text(reference):
        return text, False
    promoted = (
        f"# Procedure\n{reference.strip()}\n\n"
        f"# Referance file:\n无。"
    )
    return promoted, True


def _cn_num_to_int(token: str) -> int:
    t = (token or "").strip()
    if not t:
        return 0
    if t.isdigit():
        return int(t)
    if t == "十":
        return 10
    if "十" in t:
        left, _, right = t.partition("十")
        hi = _CN_NUM_MAP.get(left, 1) if left else 1
        lo = _CN_NUM_MAP.get(right, 0) if right else 0
        return hi * 10 + lo
    return _CN_NUM_MAP.get(t, 0)


def _title_basis_text(step_text: str) -> str:
    text = " ".join(str(step_text or "").split()).strip()
    if not text:
        return ""
    arrow = re.search(r"(?:->|→)", text)
    if not arrow:
        return text
    left, right = re.split(r"(?:->|→)", text, maxsplit=1)
    left = left.strip()
    right = right.strip()
    right_head = re.split(r"[，,。；;：:]", right, maxsplit=1)[0].strip()
    if right_head and _TITLE_ROUTE_HINT_RE.search(right_head):
        return left or right
    if left and len(left) >= len(right_head or ""):
        return left
    return right or left


def _match_hierarchy_line(raw_line: str) -> Optional[_HierLine]:
    """识别一行的层级标记；无法识别则返回 None。"""
    line = raw_line.rstrip("\n")
    if not line.strip():
        return None

    m = _NODE_HEADING_RE.match(line)
    if m:
        marker = m.group("marker")
        return _HierLine(
            kind="named_node",
            marker=marker,
            level=marker.count(".") + 1,
            body=m.group("body").strip(),
        )

    # Markdown 标题（排除 Procedure / Referance）
    m = _MD_HEADING_RE.match(line)
    if m:
        body = m.group("body").strip()
        low = body.lower()
        if low.startswith("procedure") or re.match(r"^refer[ea]nce\s*file\b", low):
            return None
        numbered = re.match(
            r"^(?P<section>\d+(?:\.\d+){0,4})[.、)）:：]?\s+(?P<title>.+)$",
            body,
        )
        if numbered:
            section = numbered.group("section")
            return _HierLine(
                kind="markdown_heading",
                marker=section,
                level=section.count(".") + 1,
                body=numbered.group("title").strip(),
            )
        hashes = m.group("marker")
        return _HierLine(
            kind="markdown_heading",
            marker=hashes,
            level=len(hashes),
            body=body,
        )

    m = _DOTTED_NUM_RE.match(line)
    if m:
        marker = m.group("marker")
        return _HierLine(
            kind="dotted_numeric",
            marker=marker,
            level=marker.count(".") + 1,
            body=m.group("body").strip(),
        )

    m = _SINGLE_NUM_RE.match(line)
    if m:
        marker = m.group("marker")
        return _HierLine(
            kind="dotted_numeric",
            marker=marker,
            level=1,
            body=m.group("body").strip(),
        )

    m = _CN_CHAPTER_RE.match(line)
    if m:
        return _HierLine(
            kind="cn_chapter",
            marker=m.group("marker") + "、",
            level=1,
            body=m.group("body").strip(),
        )

    m = _CN_PAREN_RE.match(line)
    if m:
        return _HierLine(
            kind="cn_paren",
            marker=m.group("marker"),
            level=2,
            body=m.group("body").strip(),
        )

    m = _STEP_RE.match(line)
    if m:
        return _HierLine(
            kind="step_marker",
            marker=re.sub(r"\s+", "", m.group("marker")),
            level=1,
            body=m.group("body").strip(),
        )

    m = _LETTER_RE.match(line)
    if m:
        return _HierLine(
            kind="letter",
            marker=m.group("marker"),
            level=2,
            body=m.group("body").strip(),
        )

    m = _CIRCLED_RE.match(line)
    if m:
        return _HierLine(
            kind="circled_numeric",
            marker=m.group("marker"),
            level=1,
            body=m.group("body").strip(),
        )

    m = _BULLET_RE.match(line)
    if m:
        indent = m.group("indent") or ""
        # 每 2 个空格 / 1 个 tab 升一层；至少 level=1
        level = max(1, (indent.count("\t") + (len(indent.replace("\t", "")) // 2)) + 1)
        return _HierLine(
            kind="bullet_indent",
            marker=m.group("marker"),
            level=level,
            body=m.group("body").strip(),
        )

    return None


def _derive_step_title(step_text: str, idx: int, *, section_path: str = "") -> str:
    title_source = _title_basis_text(step_text)
    first_clause = re.split(r"[，,。；;：:]", title_source or "", maxsplit=1)[0].strip()
    first_clause = " ".join(first_clause.split())
    try:
        from .business_text_utils import shorten_node_display_name

        first_clause = shorten_node_display_name(first_clause, max_len=48)
    except Exception:
        pass
    if section_path:
        # 标题里保留原层级号，便于人眼核对
        base = first_clause or f"Step {idx}"
        clipped = base[:36] + ("…" if len(base) > 36 else "")
        return f"{section_path} {clipped}".strip()
    if not first_clause:
        return f"Step {idx}"
    return first_clause[:30] + ("…" if len(first_clause) > 30 else "")


def _segment_flat_fallback(procedure_text: str) -> List[str]:
    """无层级标记时的旧逻辑：分行 / 句读切分。"""
    text = (procedure_text or "").strip()
    if not text:
        return []
    non_empty_lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(non_empty_lines) >= 2:
        steps = non_empty_lines
    else:
        steps = [p.strip() for p in _SENTENCE_SPLIT_RE.split(text) if p.strip()]
    if len(steps) > _FLAT_MAX_STEPS:
        head, tail = steps[: _FLAT_MAX_STEPS - 1], steps[_FLAT_MAX_STEPS - 1 :]
        merged = "".join(tail) if re.search(r"[。；]$", (tail[0] or "")) else " ".join(tail)
        steps = head + [merged]
    return steps


def _expand_hierarchy_segments(procedure_text: str) -> List[Dict[str, Any]]:
    """Split dotted declarations at line start or strong inline boundaries.

    Numeric references inside prose (for example ``进入3.2``) are intentionally not
    split. Business literals such as ``3.6万`` are excluded by the boundary regex.
    """
    segments: List[Dict[str, Any]] = []
    for line_number, raw_line in enumerate(str(procedure_text or "").splitlines(), start=1):
        if not raw_line.strip():
            continue
        marker_starts = sorted(
            {
                match.start("marker")
                for pattern in (_INLINE_NODE_BOUNDARY_RE, _INLINE_DOTTED_BOUNDARY_RE)
                for match in pattern.finditer(raw_line)
                if not re.search(
                    r"(?:->|→|进入|转入|回到|返回|跳转到|则进入)\s*$",
                    raw_line[: match.start("marker")],
                )
            }
        )
        if not marker_starts:
            segments.append(
                {
                    "text": raw_line,
                    "source_line_start": line_number,
                    "source_line_end": line_number,
                    "source_column": 0,
                    "inline_repaired": False,
                }
            )
            continue

        if marker_starts[0] > 0:
            prefix = raw_line[:marker_starts[0]].strip()
            if prefix:
                segments.append(
                    {
                        "text": prefix,
                        "source_line_start": line_number,
                        "source_line_end": line_number,
                        "source_column": 0,
                        "inline_repaired": False,
                    }
                )
        for idx, marker_start in enumerate(marker_starts):
            end = marker_starts[idx + 1] if idx + 1 < len(marker_starts) else len(raw_line)
            value = raw_line[marker_start:end].strip()
            if value:
                segments.append(
                    {
                        "text": value,
                        "source_line_start": line_number,
                        "source_line_end": line_number,
                        "source_column": marker_start,
                        "inline_repaired": marker_start > 0,
                    }
                )
    return segments


def _marker_needs_repair(segment: str, hier: _HierLine, *, inline_repaired: bool) -> bool:
    if inline_repaired:
        return True
    if hier.kind == "named_node":
        return False
    value = str(segment or "").lstrip()
    if hier.kind == "dotted_numeric":
        tail = value[len(hier.marker):]
        # Canonical: marker followed by whitespace, or punctuation followed by whitespace.
        return not bool(re.match(r"^(?:\s+|[.、)）:：]\s+)", tail))
    if hier.kind == "single_numeric":
        tail = value[len(hier.marker):]
        return not bool(re.match(r"^[.、)）:：]\s*", tail))
    return False


def _segment_hierarchical_items(
    procedure_text: str,
) -> Tuple[List[Dict[str, Any]], bool, Dict[str, Any]]:
    """按多类型层级标记切分；返回 (items, hierarchy_detected)。

    每个 item: {kind, marker, level, section_path, body}
    """
    text = (procedure_text or "").strip()
    if not text:
        return [], False, {
            "marker_candidates": 0,
            "marker_hits": 0,
            "residual_markers": [],
            "repaired_markers": 0,
        }

    items: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    marker_hits = 0
    repaired_markers = 0
    markdown_heading_count = 0

    segments = _expand_hierarchy_segments(text)
    marker_candidates = sum(
        1 for segment in segments if _match_hierarchy_line(str(segment.get("text") or ""))
    )
    for segment in segments:
        raw_line = str(segment.get("text") or "")
        hier = _match_hierarchy_line(raw_line)
        if hier:
            marker_hits += 1
            repaired = _marker_needs_repair(
                raw_line,
                hier,
                inline_repaired=bool(segment.get("inline_repaired")),
            )
            repaired_markers += int(repaired)
            if current and str(current.get("body") or "").strip():
                items.append(current)
            section_path = hier.marker
            # bullet 的 marker 只是 "-"，用缩进层表示路径更清晰
            if hier.kind == "bullet_indent":
                section_path = f"L{hier.level}"
            elif hier.kind == "markdown_heading":
                markdown_heading_count += 1
                if not re.fullmatch(r"\d+(?:\.\d+){0,4}", section_path):
                    section_path = f"H{hier.level}_{markdown_heading_count}"
            current = {
                "kind": hier.kind,
                "marker": hier.marker,
                "level": hier.level,
                "section_path": section_path,
                "body": hier.body,
                "source_line_start": int(segment.get("source_line_start") or 0),
                "source_line_end": int(segment.get("source_line_end") or 0),
                "source_column": int(segment.get("source_column") or 0),
                "marker_repaired": repaired,
            }
        else:
            line = raw_line.strip()
            if current is None:
                current = {
                    "kind": "preamble",
                    "marker": "",
                    "level": 1,
                    "section_path": "",
                    "body": line,
                    "source_line_start": int(segment.get("source_line_start") or 0),
                    "source_line_end": int(segment.get("source_line_end") or 0),
                    "source_column": int(segment.get("source_column") or 0),
                    "marker_repaired": False,
                }
            else:
                current["body"] = (str(current.get("body") or "") + " " + line).strip()
                current["source_line_end"] = int(segment.get("source_line_end") or current.get("source_line_end") or 0)

    if current and str(current.get("body") or "").strip():
        items.append(current)

    hierarchy_detected = marker_hits >= 2
    residual_markers: List[Dict[str, Any]] = []
    for item in items:
        body = str(item.get("body") or "")
        for pattern in (_RESIDUAL_NODE_MARKER_RE, _RESIDUAL_MARKER_RE):
            for match in pattern.finditer(body):
                if re.search(
                    r"(?:->|→|进入|转入|回到|返回|跳转到|则进入)\s*$",
                    body[: match.start("marker")],
                ):
                    continue
                residual_markers.append(
                    {
                        "marker": match.group("marker"),
                        "source_line": int(item.get("source_line_start") or 0),
                        "context": body[max(0, match.start() - 30):match.end() + 60],
                    }
                )
    diagnostics = {
        "marker_candidates": marker_candidates,
        "marker_hits": marker_hits,
        "residual_markers": residual_markers,
        "repaired_markers": repaired_markers,
        "truncated": len(items) > _HIER_MAX_STEPS,
    }
    if not hierarchy_detected:
        return [], False, diagnostics

    # 同文档内混用多种标记时，按出现顺序用栈校正父子 level：
    # 若后项 level 未相对前项递增/跳级不合理，仍保留其声明 level（数字点分层最可靠）。
    return items[:_HIER_MAX_STEPS], True, diagnostics


def extract_hierarchy_source_units(procedure_text: str) -> List[Dict[str, Any]]:
    """Numbered SOP units only. Empty when the document is not hierarchical."""
    items, detected, _diag = _segment_hierarchical_items(procedure_text)
    if not detected:
        return []
    units: List[Dict[str, Any]] = []
    skip_kinds = {"preamble", "bullet_indent", "markdown_heading"}
    section_to_id: Dict[str, str] = {}
    for item in items:
        if str(item.get("kind") or "") in skip_kinds:
            continue
        body = " ".join(str(item.get("body") or "").split())
        compact = re.sub(r"\s+", "", body)
        if len(compact) < 4:
            continue
        title = re.split(r"[，,。；;：:]", body, maxsplit=1)[0].strip()[:36]
        unit_no = len(units) + 1
        section_path = str(item.get("section_path") or "").strip()
        parent_path = section_path.rsplit(".", 1)[0] if "." in section_path else ""
        source_unit_id = f"hier_{unit_no:03d}"
        units.append(
            {
                "source_unit_id": source_unit_id,
                "parent_id": section_to_id.get(parent_path, ""),
                "source_order": unit_no,
                "section_path": section_path,
                "level": int(item.get("level") or 1),
                "kind": str(item.get("kind") or ""),
                "role": "FLOW_STEP",
                "confidence": "high",
                "title": title or body[:24],
                "body": body[:500],
                "content": body[:500],
                "source_quote": body[:500],
            }
        )
        if section_path:
            section_to_id[section_path] = source_unit_id
    return units


def extract_flat_source_units(procedure_text: str) -> List[Dict[str, Any]]:
    """Return lossless, ordered source clauses for an unformatted SOP.

    This intentionally does not apply ``_FLAT_MAX_STEPS``.  Source units are an
    audit/coverage IR, not Journey nodes, so merging the tail would hide omitted
    requirements from the later quality gates.
    """
    source = str(procedure_text or "").strip()
    if not source:
        return []
    clauses: List[str] = []
    for raw_line in source.splitlines() or [source]:
        line = raw_line.strip()
        if not line:
            continue
        parts = [
            part.strip()
            for part in re.findall(r"[^。！？；!?;]+(?:[。！？；!?;]+|$)", line)
            if part.strip()
        ]
        clauses.extend(parts or [line])

    units: List[Dict[str, Any]] = []
    for index, clause in enumerate(clauses, start=1):
        body = " ".join(clause.split()).strip()
        if len(re.sub(r"\s+", "", body)) < 4:
            continue
        title = re.split(r"[，,。；;：:]", body, maxsplit=1)[0].strip()
        role = "FLOW_STEP"
        confidence = "medium"
        try:
            from .sop_clause_roles import classify_sop_clause

            classified = classify_sop_clause(body)
            role = str(classified.get("role") or role)
            confidence = str(classified.get("confidence") or confidence)
        except Exception:
            pass
        unit_no = len(units) + 1
        units.append(
            {
                "source_unit_id": f"flat_{unit_no:03d}",
                "parent_id": "",
                "section_path": f"F{unit_no}",
                "source_order": unit_no,
                "level": 1,
                "kind": "flat_clause",
                "role": role,
                "confidence": confidence,
                "title": (title or body)[:36],
                "body": body[:1000],
                "content": body[:1000],
                "source_quote": body[:1000],
            }
        )
    return units


def extract_sop_source_units(procedure_text: str) -> List[Dict[str, Any]]:
    """Extract source-backed units for both formatted and unformatted SOPs."""
    hierarchy_units = extract_hierarchy_source_units(procedure_text)
    if hierarchy_units:
        return hierarchy_units
    return extract_flat_source_units(procedure_text)


def refresh_sop_document_metadata(document: SopDocument) -> SopDocument:
    """Populate the additive multi-layout IR without changing legacy nodes."""

    procedure = str(document.procedure_text or "").strip()
    hierarchy_items, hierarchy_found, _ = _segment_hierarchical_items(procedure)
    inline_ir = (document.parse_diagnostics or {}).get("inline_flow_ir")
    inline_units = (
        list(inline_ir.get("units") or []) if isinstance(inline_ir, dict) else []
    )
    inline_feature = bool(inline_units)
    if procedure and not inline_feature:
        try:
            from .sop_inline_flow import looks_like_inline_flow

            inline_feature = looks_like_inline_flow(procedure)
        except Exception:
            inline_feature = False
    # Mixed documents often contain a smaller arrow-flow segment which does
    # not meet the strict whole-document inline-flow detector threshold.
    inline_feature = inline_feature or bool(
        re.search(r"(?:->|→)", procedure) and "|" in procedure
    )

    named_stages = bool((document.parse_diagnostics or {}).get("named_flat_lock"))
    if procedure and not named_stages and not hierarchy_found:
        named_lines = [
            line
            for line in procedure.splitlines()
            if re.match(r"^\s*[^：:\n]{2,48}(?:节点|阶段|环节)?[：:]\s*\S+", line)
        ]
        named_stages = len(named_lines) >= 2

    primary_layout = (
        "hierarchy" if hierarchy_found or document.hierarchy_detected
        else ("named_flat" if named_stages else "plain_flat")
    )
    document.primary_layout = primary_layout
    document.features = {
        "inline_flow": inline_feature,
        "numbered_hierarchy": primary_layout == "hierarchy",
        "named_stages": named_stages,
        "mixed_layout": inline_feature and primary_layout != "plain_flat",
    }

    units: List[Dict[str, Any]] = []
    if inline_units and document.parse_mode == "inline_flow":
        for index, unit in enumerate(inline_units, start=1):
            if not isinstance(unit, dict):
                continue
            body = str(unit.get("body") or unit.get("source_text") or "").strip()
            units.append(
                {
                    **unit,
                    "source_unit_id": str(unit.get("source_unit_id") or f"inline_{index:03d}"),
                    "parent_id": str(unit.get("parent_source_unit_id") or ""),
                    "source_order": index,
                    "section_path": str(unit.get("source_unit_id") or f"I{index}"),
                    "level": 1,
                    "kind": "inline_flow_unit",
                    "role": "FLOW_STEP",
                    "confidence": "high",
                    "title": str(unit.get("label") or body)[:36],
                    "body": body,
                    "content": body,
                    "source_quote": str(unit.get("source_text") or body),
                }
            )
    elif inline_units and document.parse_mode == "hierarchy_inline_mixed":
        hierarchy_text = "\n".join(
            line
            for line in procedure.splitlines()
            if not (re.search(r"(?:->|→)", line) and "|" in line)
        ).strip()
        units = extract_hierarchy_source_units(hierarchy_text)
        source_order = len(units)
        for index, unit in enumerate(inline_units, start=1):
            if not isinstance(unit, dict):
                continue
            body = str(unit.get("body") or unit.get("source_text") or "").strip()
            units.append(
                {
                    **unit,
                    "source_unit_id": str(
                        unit.get("source_unit_id") or f"mixed_inline_{index:03d}"
                    ),
                    "parent_id": "",
                    "source_order": source_order + index,
                    "section_path": f"I{index}",
                    "level": 1,
                    "kind": "inline_flow_unit",
                    "role": "FLOW_STEP",
                    "confidence": "high",
                    "title": str(unit.get("label") or body)[:36],
                    "body": body,
                    "content": body,
                    "source_quote": str(unit.get("source_text") or body),
                }
            )
    elif (document.source_format == "step1_markdown" or document.parse_mode == "bracketed_nodes") and document.nodes:
        unit_prefix = "bracketed" if document.parse_mode == "bracketed_nodes" else "confirmed"
        node_to_source_id = {
            str(node.get("node_id") or ""): f"{unit_prefix}_{index:03d}"
            for index, node in enumerate(document.nodes, start=1)
            if isinstance(node, dict) and str(node.get("node_id") or "")
        }
        for index, node in enumerate(document.nodes, start=1):
            if not isinstance(node, dict):
                continue
            body = str(
                node.get("node_key_info")
                or node.get("instruction")
                or node.get("node_name")
                or ""
            ).strip()
            if not body:
                continue
            units.append(
                {
                    "source_unit_id": f"{unit_prefix}_{index:03d}",
                    "parent_id": node_to_source_id.get(
                        str(node.get("parent_node_id") or ""), ""
                    ),
                    "source_order": index,
                    "section_path": str(node.get("section_path") or index),
                    "level": int(node.get("level") or 1),
                    "kind": "bracketed_node" if unit_prefix == "bracketed" else "confirmed_node",
                    "role": "FLOW_STEP",
                    "confidence": "high",
                    "title": str(node.get("node_name") or node.get("title") or body)[:36],
                    "body": body,
                    "content": body,
                    "source_quote": body,
                    "node_id": str(node.get("node_id") or ""),
                }
            )
    else:
        units = extract_sop_source_units(procedure)
    known_unit_ids = {
        str(unit.get("source_unit_id") or "")
        for unit in units
        if str(unit.get("source_unit_id") or "")
    }
    units_by_section = {
        str(unit.get("section_path") or ""): str(unit.get("source_unit_id") or "")
        for unit in units
        if str(unit.get("section_path") or "")
        and str(unit.get("source_unit_id") or "")
    }
    for index, node in enumerate(document.nodes or []):
        if not isinstance(node, dict):
            continue
        declared = [
            str(value).strip()
            for value in (node.get("source_unit_ids") or [])
            if str(value).strip() in known_unit_ids
        ]
        singular = str(node.get("source_unit_id") or "").strip()
        if not declared and singular in known_unit_ids:
            declared = [singular]
        section_match = units_by_section.get(
            str(node.get("section_path") or "").strip(), ""
        )
        if not declared and section_match:
            declared = [section_match]
        if not declared and len(document.nodes or []) == len(units) and index < len(units):
            positional = str(units[index].get("source_unit_id") or "").strip()
            if positional:
                declared = [positional]
        if declared:
            node["source_unit_ids"] = declared
    document.source_units = units

    segments: List[Dict[str, Any]] = []
    for index, unit in enumerate(units, start=1):
        body = str(unit.get("content") or unit.get("body") or "")
        parser_kind = primary_layout
        if re.search(r"(?:->|→)", body) and "|" in body:
            parser_kind = "inline_flow"
        segments.append(
            {
                "segment_id": f"segment_{index:03d}",
                "source_order": index,
                "parser_kind": parser_kind,
                "source_unit_ids": [str(unit.get("source_unit_id") or "")],
                "content": body,
            }
        )
    document.segments = segments
    return document


def _assign_parents(nodes: List[Dict[str, Any]]) -> None:
    """按显式 section_path 优先分配 parent_node_id，缺失时回退到 level 栈。"""
    section_to_id = {
        str(node.get("section_path") or "").strip(): str(node.get("node_id") or "")
        for node in nodes
        if str(node.get("section_path") or "").strip()
        and str(node.get("node_id") or "").strip()
    }
    stack: List[Tuple[int, str]] = []  # (level, node_id)
    for node in nodes:
        level = int(node.get("level") or 1)
        section_path = str(node.get("section_path") or "").strip()
        parent_id = ""
        if re.match(r"^\d+(?:\.\d+)+$", section_path):
            parent_section = section_path.rsplit(".", 1)[0]
            parent_id = section_to_id.get(parent_section, "")
        if not parent_id:
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                parent_id = stack[-1][1]
        if parent_id:
            node["parent_node_id"] = parent_id
        else:
            node.pop("parent_node_id", None)
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, str(node.get("node_id") or "")))


def _promote_markdown_branch_actions(items: List[Dict[str, Any]]) -> None:
    """Keep labeled actions under the Markdown decision that introduces them."""
    used_sections = {str(item.get("section_path") or "") for item in items}
    for index, owner in enumerate(items):
        if str(owner.get("kind") or "") != "markdown_heading":
            continue
        section = str(owner.get("section_path") or "")
        if not re.fullmatch(r"\d+(?:\.\d+)*", section):
            continue
        if not str(owner.get("body") or "").rstrip().endswith(("：", ":")):
            continue
        if not re.search(
            r"(?:分支|条件|情况|结果|反馈|选择|类型|意向|如下|若|如果)",
            str(owner.get("body") or ""),
        ):
            continue
        followers: List[Tuple[Dict[str, Any], str]] = []
        for item in items[index + 1 :]:
            if str(item.get("kind") or "") != "bullet_indent":
                break
            body = str(item.get("body") or "").strip()
            match = re.match(r"^([^：:；;]{2,40})[：:]\s*(\S.+)$", body)
            if (
                match
                and not re.search(r"(?:->|→)", body)
                and re.search(r"(?:记录|结束|询问|说明|引导|匹配|回答|处理|确认|提供|核对|转入|播报|查看)", match.group(2))
            ):
                followers.append((item, match.group(1).strip()))
        if len(followers) < 2:
            continue
        child_number = 1
        for item, condition in followers:
            while f"{section}.{child_number}" in used_sections:
                child_number += 1
            child_section = f"{section}.{child_number}"
            used_sections.add(child_section)
            item["section_path"] = child_section
            item["level"] = int(owner.get("level") or 1) + 1
            item["branch_list_condition"] = condition
            child_number += 1


def _materialize_named_prose_routes(nodes: List[Dict[str, Any]]) -> None:
    """Resolve explicit prose routes only when their destination is unique."""
    terminals = [
        node for node in nodes
        if re.search(r"(?:结束|收尾|挂机|终止|end|closing)", str(node.get("node_name") or ""), re.IGNORECASE)
        and not node.get("parent_node_id")
    ]
    terminal_id = str(terminals[0].get("node_id") or "") if len(terminals) == 1 else ""
    next_main: Dict[str, str] = {}
    for index, node in enumerate(nodes):
        if node.get("parent_node_id"):
            continue
        following = next(
            (candidate for candidate in nodes[index + 1 :] if not candidate.get("parent_node_id")),
            None,
        )
        if following:
            next_main[str(node.get("node_id") or "")] = str(following.get("node_id") or "")
    for node in nodes:
        node_id = str(node.get("node_id") or "")
        if node_id == terminal_id:
            continue
        edges = [dict(edge) for edge in (node.get("transitions") or []) if isinstance(edge, dict)]
        for clause in re.split(r"[；;。]", str(node.get("source_body") or "")):
            clause = clause.strip()
            if not clause:
                continue
            route = re.search(r"(?:进入|转入|回到|返回|跳转到)\s*([^，,；;。]{2,40})", clause)
            target_id = ""
            condition = ""
            if route:
                target_text = route.group(1).strip()
                candidates = [
                    candidate for candidate in nodes
                    if candidate is not node
                    and len(label := str(candidate.get("node_name") or "").split(" ", 1)[0]) >= 2
                    and (label in target_text or target_text in label)
                ]
                if len(candidates) == 1:
                    target_id = str(candidates[0].get("node_id") or "")
                    condition = clause[: route.start()].strip(" ，,：:")
            elif (
                not node.get("parent_node_id")
                and re.search(r"(?:继续|进入下一步|进入后续流程)$", clause)
                and re.search(r"(?:确认|同意|愿意|未明确拒绝|答应|接受)", clause)
                and re.search(r"(?:时|后|则)", clause)
            ):
                target_id = next_main.get(node_id, "")
                condition = re.sub(r"(?:则)?(?:继续|进入下一步|进入后续流程)$", "", clause).strip(" ，,：:")
            elif terminal_id and re.search(r"(?:礼貌结束|结束(?:本次)?(?:沟通|对话)?|礼貌挂机|终止)", clause):
                target_id = terminal_id
                condition = clause.split("时", 1)[0].strip(" ，,：:") if "时" in clause else ""
                if condition:
                    condition += "时"
            if not target_id or not condition or target_id == node_id:
                continue
            if any(
                str(edge.get("target_state_id") or "") == target_id
                and str(edge.get("condition") or "") == condition
                for edge in edges
            ):
                continue
            edges.append({
                "target_state_id": target_id,
                "condition": condition,
                "source": "sop_explicit_prose_route",
                "evidence": clause,
            })
        if edges:
            node["transitions"] = edges


def _materialize_markdown_arrow_routes(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Materialize explicit Markdown feedback arrows without changing other SOP layouts."""
    by_section = {
        str(node.get("section_path") or ""): str(node.get("node_id") or "")
        for node in nodes
    }
    used_ids = {str(node.get("node_id") or "") for node in nodes}
    sink_id = ""
    terminal_evidence: List[str] = []

    for node in nodes:
        if str(node.get("hierarchy_kind") or "") != "markdown_heading":
            continue
        body = str(node.get("source_body") or "")
        branch_part = re.split(r"处理分支\s*[:：](?:\s*\*\*)?", body, maxsplit=1)
        if len(branch_part) != 2:
            continue
        edges = [dict(edge) for edge in (node.get("transitions") or []) if isinstance(edge, dict)]
        for clause in re.split(r"[；;]", branch_part[1]):
            if not re.search(r"(?:->|→)", clause):
                continue
            condition, target = re.split(r"(?:->|→)", clause, maxsplit=1)
            condition = condition.strip(" *-，,：:")
            target = target.strip(" *-，,：:。.")
            if not condition or not target:
                continue
            if re.match(r"^(?:直接)?(?:礼貌结束|结束|挂机|终止)(?=$|[，,；;\s])", target):
                if not sink_id:
                    suffix = 1
                    while f"node_source_terminal_{suffix:03d}" in used_ids:
                        suffix += 1
                    sink_id = f"node_source_terminal_{suffix:03d}"
                    used_ids.add(sink_id)
                terminal_evidence.append(clause.strip())
                candidates = [(sink_id, condition)]
            else:
                target_match = re.fullmatch(
                    r"(?:对应|相应)?节点\s*\d+(?:\.\d+)*(?:\s*[、或]\s*(?:节点\s*)?\d+(?:\.\d+)*)+",
                    target,
                )
                if not target_match:
                    continue
                target_ids = [by_section.get(number, "") for number in re.findall(r"\d+(?:\.\d+)*", target)]
                if not all(target_ids):
                    continue
                prefix_match = re.match(r"^(.*(?:提出|希望|要求|选择|需要))(.+)$", condition)
                if not prefix_match:
                    continue
                prefix, options = prefix_match.groups()
                suffix = next(
                    (ending for ending in ("需求", "意愿", "问题") if options.endswith(ending)),
                    "",
                )
                if suffix:
                    options = options[: -len(suffix)]
                choices = [choice.strip() for choice in re.split(r"[、或]", options) if choice.strip()]
                if len(choices) != len(target_ids):
                    continue
                # The source pairs each listed outcome with the target in the same position.
                candidates = [
                    (target_id, f"{prefix}{choice}{suffix}")
                    for target_id, choice in zip(target_ids, choices)
                ]
            for target_id, branch_condition in candidates:
                if not any(
                    str(edge.get("target_state_id") or "") == target_id
                    and str(edge.get("condition") or "") == branch_condition
                    for edge in edges
                ):
                    edges.append(
                        {
                            "target_state_id": target_id,
                            "condition": branch_condition,
                            "source": "sop_explicit_reference",
                        }
                    )
        node["transitions"] = edges

    if sink_id:
        nodes.append(
            {
                "node_id": sink_id,
                "node_name": "流程结束",
                "section_path": "source_terminal_end",
                "level": 1,
                "hierarchy_kind": "source_terminal",
                "semantic_role": "terminal",
                "semantic_terminal_class": "end",
                "control_type": "terminal",
                "node_key_info": "；".join(dict.fromkeys(terminal_evidence)),
                "instruction": "完成当前节点的结束动作后终止流程。",
                "is_end_state": True,
                "transitions": [],
            }
        )
    return nodes


def _build_nodes_from_hier_items(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    from .business_text_utils import apply_short_node_names_preserving_semantics

    _promote_markdown_branch_actions(items)
    prepared: List[Dict[str, Any]] = []
    section_paths = {
        str(item.get("section_path") or "").strip()
        for item in items
        if str(item.get("section_path") or "").strip()
    }
    attachments: Dict[str, List[str]] = {}
    attached_markdown_branches: set[int] = set()

    def _has_declared_child(section: str) -> bool:
        return bool(section) and any(
            candidate.startswith(section + ".") for candidate in section_paths
        )

    def _nearest_owner(section: str) -> str:
        current = str(section or "").strip()
        while "." in current:
            current = current.rsplit(".", 1)[0]
            if current in section_paths:
                return current
        return ""

    def _item_label(body: str) -> str:
        before_script = re.split(r"\s*话术\s*\d*\s*[:：”’‘'\"“]?", body, maxsplit=1)[0].strip()
        if re.match(r"^(?:特殊流程|通用流程|异常处理)\s*[:：]", before_script):
            before_script = re.split(r"[:：]", before_script, maxsplit=1)[1].strip()
        if "→" in before_script or "->" in before_script:
            left, right = re.split(r"(?:->|→)", before_script, maxsplit=1)
            right = right.strip(" ，,：:；;")
            before_script = left.strip() or right
        label = re.split(r"[；;。]", before_script, maxsplit=1)[0].strip(" ，,：:；;。")
        return label or body

    # A bullet list nested under a Markdown step heading is often the heading's
    # customer-feedback routing table. Keep arrow-backed outcomes with their
    # owner so they compile as transitions instead of extra business states.
    markdown_stack: List[Tuple[int, str]] = []
    for item_index, item in enumerate(items):
        kind = str(item.get("kind") or "").strip()
        level = int(item.get("level") or 1)
        section = str(item.get("section_path") or "").strip()
        if kind == "markdown_heading":
            while markdown_stack and markdown_stack[-1][0] >= level:
                markdown_stack.pop()
            if section:
                markdown_stack.append((level, section))
            continue
        if kind != "bullet_indent" or not markdown_stack:
            continue
        body = " ".join(str(item.get("body") or "").split())
        owner = markdown_stack[-1][1]
        if (
            owner in section_paths
            and _BRANCH_DECLARATION_LEAD_RE.match(body)
            and re.search(r"(?:->|→|进入|转入|转人工|结束|挂机)", body)
        ):
            attachments.setdefault(owner, []).append(body)
            attached_markdown_branches.add(item_index)

    for item_index, item in enumerate(items):
        if item_index in attached_markdown_branches:
            continue
        # Text before the first numbered node carries role, background, and
        # business objectives. It remains available in procedure_text as
        # generation context, but it is not an executable Journey state.
        if str(item.get("kind") or "").strip() == "preamble":
            continue
        body = " ".join(str(item.get("body") or "").split())
        section = str(item.get("section_path") or "").strip()
        is_leaf = not _has_declared_child(section)
        is_branch_declaration = bool(
            is_leaf
            and re.search(r"(?:->|→)", body)
            and _BRANCH_DECLARATION_LEAD_RE.match(body)
        )
        is_shared_policy = bool(
            _SHARED_POLICY_RE.match(body)
            and _SHARED_POLICY_SCOPE_RE.search(body)
        )
        if is_branch_declaration or is_shared_policy:
            owner = _nearest_owner(section)
            if owner:
                attachments.setdefault(owner, []).append(
                    body if is_branch_declaration else f"共享策略：{body}"
                )
                continue
        prepared.append(dict(item))

    for item in prepared:
        section = str(item.get("section_path") or "").strip()
        attached = attachments.get(section) or []
        if attached:
            original = " ".join(str(item.get("body") or "").split())
            item["body"] = "；".join([original, *attached])

    nodes: List[Dict[str, Any]] = []
    for idx, it in enumerate(prepared, start=1):
        body = " ".join(str(it.get("body") or "").split())
        if not body:
            continue
        section_path = str(it.get("section_path") or "").strip()
        kind = str(it.get("kind") or "").strip() or "unknown"
        level = int(it.get("level") or 1)
        node_id = f"node_{idx:03d}"
        label = _item_label(body)
        if kind == "markdown_heading":
            label = re.sub(r"\s*\*{1,2}[^*]*$", "", label).strip(" *")
            label = re.sub(r"^\d+(?:\.\d+){0,4}[.、)）:]?\s*", "", label).strip()
        # Full source prose stays in key_info; display names carry only the
        # executable stage label, not a quoted script or route expression.
        if section_path and kind not in {
            "bullet_indent",
            "markdown_heading",
            "preamble",
        }:
            full_name = f"{section_path} {label}".strip()
            title_path = section_path
        else:
            full_name = label
            title_path = ""
        nodes.append(
            {
                "node_id": node_id,
                "node_name": full_name,
                "title": _derive_step_title(label, idx, section_path=title_path),
                "section_path": section_path,
                "level": level,
                "hierarchy_kind": kind,
                # 保真：完整行进 key_info，短名只做标签
                "node_key_info": body,
                "source_body": body,
                "source_line_start": int(it.get("source_line_start") or 0),
                "source_line_end": int(it.get("source_line_end") or 0),
                "source_column": int(it.get("source_column") or 0),
            }
        )
    _assign_parents(nodes)
    shortened = apply_short_node_names_preserving_semantics(nodes)
    from .sop_hierarchy_semantics import annotate_hierarchy_semantics

    annotated, _ = annotate_hierarchy_semantics(shortened)
    by_id = {str(node.get("node_id") or ""): node for node in annotated}
    for item, node in zip(prepared, annotated):
        condition = str(item.get("branch_list_condition") or "").strip()
        parent = by_id.get(str(node.get("parent_node_id") or ""))
        if not condition or not parent:
            continue
        edges = [dict(edge) for edge in (parent.get("transitions") or []) if isinstance(edge, dict)]
        if not any(str(edge.get("target_state_id") or "") == node["node_id"] for edge in edges):
            edges.append({
                "target_state_id": node["node_id"],
                "condition": condition,
                "source": "sop_explicit_branch_list",
                "evidence": str(node.get("source_body") or ""),
            })
            parent["transitions"] = edges
    if any(item.get("branch_list_condition") for item in prepared):
        _materialize_named_prose_routes(annotated)
    for node in annotated:
        if node.get("semantic_role") == "terminal" and not node.get("transitions"):
            node["is_end_state"] = True
    for node in annotated:
        if str(node.get("hierarchy_kind") or "") != "markdown_heading":
            continue
        source_body = str(node.get("source_body") or "")
        local_body = re.split(
            r"(?:\*\*\s*)?处理分支\s*[:：](?:\s*\*\*)?",
            source_body,
            maxsplit=1,
        )[0].strip(" ；;，,")
        if local_body and local_body != source_body:
            from .sop_hierarchy_semantics import derive_execution_instruction

            local_node = dict(node)
            local_node["source_body"] = local_body
            local_node["node_key_info"] = local_body
            local_node.pop("instruction", None)
            instruction = derive_execution_instruction(local_node)
            if instruction:
                node["instruction"] = instruction
    if annotated and all(
        str(node.get("hierarchy_kind") or "") == "dotted_numeric"
        for node in annotated
    ):
        by_id = {
            str(node.get("node_id") or ""): node
            for node in annotated
        }
        source_section_to_id = {
            str(node.get("section_path") or ""): str(node.get("node_id") or "")
            for node in annotated
            if str(node.get("section_path") or "")
        }
        parent_ids = {
            str(node.get("parent_node_id") or "")
            for node in annotated
            if str(node.get("parent_node_id") or "")
        }
        resolved_leaf = re.compile(
            r"(?:不需要再办理|无需再办理|请到.{0,80}(?:APP|应用|页面).{0,60}办理|"
            r"联系.{0,80}(?:电话|热线|合作方).{0,60}办理)"
        )
        terminal_evidence: List[str] = []

        def _branch_condition(value: str, source: str) -> str:
            condition = str(value or "").strip()
            if condition in {"如果是", "若是", "是", "如果否", "若否", "否则"}:
                decision = re.search(
                    r"(?:判断|确认|核验|检查)(?P<subject>[^，,。；;：:]{1,60}?)"
                    r"是否(?:为|属于)?(?P<value>[^，,。；;：:]{2,60})",
                    source,
                )
                if decision:
                    subject = decision.group("subject").strip()
                    target = decision.group("value").strip()
                    if subject and target:
                        negative = condition in {"如果否", "若否", "否则"}
                        return f"{subject}{'不' if negative else ''}属于{target}"
            return re.sub(r"^(?:如果|若|当)\s*", "", condition).strip()

        for node in annotated:
            node_id = str(node.get("node_id") or "")
            source = str(node.get("source_body") or "")
            existing_edges = [
                edge for edge in (node.get("transitions") or [])
                if isinstance(edge, dict)
            ]
            if (
                node_id not in parent_ids
                and not existing_edges
                and not (node.get("reference_edges") or [])
                and not (node.get("branch_outcomes") or [])
                and (
                    node.get("semantic_role") == "terminal"
                    or resolved_leaf.search(source)
                )
            ):
                node["is_end_state"] = True
                parent = by_id.get(str(node.get("parent_node_id") or ""))
                lead = re.match(
                    r"^(?:若|如果|当)\s*(?P<condition>[^，,。；;：:]{2,80})",
                    source,
                )
                if parent and lead:
                    parent_edges = [
                        edge for edge in (parent.get("transitions") or [])
                        if isinstance(edge, dict)
                    ]
                    if not any(
                        str(edge.get("target_state_id") or "") == node_id
                        for edge in parent_edges
                    ):
                        parent_edges.append(
                            {
                                "target_state_id": node_id,
                                "condition": lead.group("condition").strip(),
                                "source": "sop_explicit_terminal_child",
                            }
                        )
                        parent["transitions"] = parent_edges

            for terminal in node.get("terminal_branches") or []:
                if not isinstance(terminal, dict):
                    continue
                if str(terminal.get("terminal_class") or "") != "handoff":
                    continue
                condition = _branch_condition(terminal.get("condition") or "", source)
                evidence = str(terminal.get("evidence") or "").strip()
                if not condition or not evidence:
                    continue
                terminal_evidence.append(evidence)
                edges = [
                    edge for edge in (node.get("transitions") or [])
                    if isinstance(edge, dict)
                ]
                for reference in node.get("reference_edges") or []:
                    if not isinstance(reference, dict):
                        continue
                    target_id = source_section_to_id.get(
                        str(reference.get("target_section_path") or ""), ""
                    )
                    reference_condition = str(reference.get("condition") or "").strip()
                    if (
                        target_id
                        and target_id != node_id
                        and reference_condition
                        and not any(
                            str(edge.get("target_state_id") or "") == target_id
                            and str(edge.get("condition") or "") == reference_condition
                            for edge in edges
                        )
                    ):
                        edges.append(
                            {
                                "target_state_id": target_id,
                                "condition": reference_condition,
                                "source": "sop_explicit_reference",
                            }
                        )
                if not any(
                    str(edge.get("target_state_id") or "") == "node_source_terminal_001"
                    and str(edge.get("condition") or "") == condition
                    for edge in edges
                ):
                    edges.append(
                        {
                            "target_state_id": "node_source_terminal_001",
                            "condition": condition,
                            "source": "sop_explicit_terminal_branch",
                        }
                    )
                    node["transitions"] = edges
        if terminal_evidence:
            annotated.append(
                {
                    "node_id": "node_source_terminal_001",
                    "node_name": "转人工处理",
                    "title": "转人工处理",
                    "section_path": "T1",
                    "level": 1,
                    "hierarchy_kind": "source_terminal",
                    "semantic_role": "terminal",
                    "control_type": "handoff",
                    "node_key_info": "；".join(dict.fromkeys(terminal_evidence)),
                    "instruction": "按原文条件转人工处理",
                    "is_end_state": True,
                    "transitions": [],
                }
            )
    by_section = {
        str(node.get("section_path") or ""): str(node.get("node_id") or "")
        for node in annotated
    }

    def _branch_action(node: Dict[str, Any], edge: Dict[str, Any]) -> str:
        condition = str(edge.get("condition") or "").strip()
        evidence = str(edge.get("evidence") or "").strip()
        for clause in re.split(r"[；;]", str(node.get("source_body") or "")):
            if condition not in clause or evidence not in clause:
                continue
            start = clause.find(condition)
            end = clause.find(evidence, start + len(condition))
            if end < 0:
                continue
            route_parts = re.split(r"(?:->|→)", clause[start:end])
            if len(route_parts) < 3:
                continue
            action = " → ".join(route_parts[1:]).strip(" ，,；;：:")
            return action if action and len(action) < 500 else ""
        return ""

    for node in annotated:
        if node.get("transitions") or node.get("semantic_role") == "terminal":
            continue
        node["transitions"] = [
            {
                "target_state_id": by_section[target],
                "condition": str(edge.get("condition") or "").strip(),
                "source": "sop_explicit_reference",
                **(
                    {"branch_action": action}
                    if (action := _branch_action(node, edge))
                    else {}
                ),
            }
            for edge in node.get("reference_edges") or []
            if (target := str(edge.get("target_section_path") or "")) in by_section
            and by_section[target] != node.get("node_id")
            and str(edge.get("condition") or "").strip()
        ]
    return _materialize_markdown_arrow_routes(annotated)


def _repair_numbered_markdown_script_list(
    procedure: str, legacy_nodes: List[Dict[str, Any]]
) -> Optional[List[Dict[str, Any]]]:
    """Recover numbered stages when conditional scripts became peer bullet nodes."""
    headings = list(re.finditer(
        r"(?m)^\s*##\s+(?P<section>\d+)[.、)）:：]?\s+(?P<title>[^\n]+)$",
        procedure,
    ))
    source_stages = [
        node for node in legacy_nodes
        if node.get("hierarchy_kind") == "markdown_heading"
    ]
    misplaced_scripts = [
        node for node in legacy_nodes
        if node.get("hierarchy_kind") == "bullet_indent"
        and re.match(r"^(?:客户|用户|商家|接听方).+[：:]\s*[“\"「]", str(node.get("source_body") or ""))
    ]
    if (
        len(headings) < 3
        or len(headings) != len(source_stages)
        or len(misplaced_scripts) < 2
        or len(source_stages) + len(misplaced_scripts) != len(legacy_nodes)
    ):
        return None

    sections = [match.group("section") for match in headings]
    if len(set(sections)) != len(sections) or sections != [
        str(node.get("section_path") or "") for node in source_stages
    ]:
        return None
    blocks = [
        procedure[match.end():headings[index + 1].start() if index + 1 < len(headings) else len(procedure)]
        for index, match in enumerate(headings)
    ]
    if sum("固定话术" in block and "处理分支" in block for block in blocks) < 2:
        return None

    section_to_id = {section: f"node_{index:03d}" for index, section in enumerate(sections, 1)}
    nodes: List[Dict[str, Any]] = []
    branch_blocks: List[str] = []
    conditional_scripts: List[Dict[str, str]] = []
    for index, (match, block) in enumerate(zip(headings, blocks), start=1):
        title = match.group("title").strip(" *：:")
        parts = re.split(r"(?m)^\s*处理分支\s*[:：]\s*$", block, maxsplit=1)
        script_part, branch_part = parts[0], parts[1] if len(parts) == 2 else ""
        branch_blocks.append(branch_part)
        scripts = []
        for line in script_part.splitlines():
            scripted = re.match(
                r"^\s*[-*]\s*(?P<condition>(?:客户|用户|商家|接听方).+?)[：:]\s*[“\"「](?P<script>.+?)[”\"」]\s*$",
                line,
            )
            if scripted:
                scripts.append({key: scripted.group(key).strip() for key in ("condition", "script")})
        conditional_scripts.append(scripts)
        spoken = re.search(r"(?m)^\s*[“\"「](.+?)[”\"」]\s*$", script_part)
        fixed_script = spoken.group(1).strip() if spoken else ""
        key_parts = [title]
        if fixed_script:
            key_parts.append(f"固定话术：“{fixed_script}”")
        if scripts:
            key_parts.append("按客户反馈选用对应表达")
        branch_lines = [line.strip() for line in branch_part.splitlines() if line.strip()]
        is_terminal = bool(re.search(r"结束|收尾|挂机|终止", title)) and not branch_lines
        instruction = title
        if fixed_script:
            instruction += f"；固定话术：“{fixed_script}”"
        elif scripts:
            instruction += "；按客户反馈选择对应表达：" + "；".join(
                f"{item['condition']}时说“{item['script']}”" for item in scripts
            )
        elif is_terminal:
            instruction += "；完成礼貌收尾并结束沟通"
        source_node = source_stages[index - 1]
        nodes.append({
            "node_id": section_to_id[match.group("section")],
            "node_name": title,
            "title": title,
            "section_path": match.group("section"),
            "level": 1,
            "hierarchy_kind": "markdown_heading",
            "semantic_role": "terminal" if is_terminal else "stage",
            "node_key_info": "；".join(key_parts),
            "source_body": "；".join(key_parts),
            "instruction": instruction,
            "fixed_scripts": [fixed_script] if fixed_script else [],
            "conditional_scripts": scripts,
            "transitions": [],
            "is_end_state": is_terminal,
            "source_line_start": source_node.get("source_line_start", 0),
            "source_line_end": source_node.get("source_line_end", 0),
        })

    terminal_actions: Dict[str, str] = {}
    found_branches = 0
    for node, branch_part, scripts in zip(nodes, branch_blocks, conditional_scripts):
        for line in branch_part.splitlines():
            match = re.match(r"^\s*[-*]\s*(?P<condition>.+?)\s*(?:→|->)\s*(?P<target>.+?)\s*$", line)
            if not match:
                continue
            found_branches += 1
            condition = match.group("condition").strip()
            target = match.group("target").strip(" 。")
            section_match = re.search(r"节点\s*(\d+)(?!\d)", target)
            target_id = section_to_id.get(section_match.group(1), "") if section_match else ""
            if not target_id and ("留在本节点" in target or "使用话术" in target):
                target_id = node["node_id"]
            if not target_id and re.search(r"转人工|发送.{0,12}链接", target):
                target_id = terminal_actions.setdefault(target, f"node_source_terminal_{len(terminal_actions) + 1:03d}")
            if not target_id:
                return None
            edge: Dict[str, str] = {
                "target_state_id": target_id,
                "condition": condition,
                "source": "sop_explicit_reference",
                "evidence": line.strip(),
            }
            scripted = next((item["script"] for item in scripts if item["condition"] == condition), "")
            spoken = re.search(r"使用话术\s*[:：]\s*[“\"「](.+?)[”\"」]", target)
            if spoken:
                scripted = spoken.group(1).strip()
            if scripted:
                edge["branch_action"] = scripted
                if target_id == node["node_id"] and "使用话术" in target:
                    clause = f"{condition}时，使用话术：“{scripted}”"
                    if clause not in node["instruction"]:
                        node["instruction"] += f"；{clause}"
            node["transitions"].append(edge)
        if node["transitions"]:
            node["semantic_role"] = "branch_route"
            node["reference_section_paths"] = [
                section for section, target_id in section_to_id.items()
                if any(edge["target_state_id"] == target_id for edge in node["transitions"])
                and target_id != node["node_id"]
            ]

    if found_branches < 2 or any("→" in block and not node["transitions"] for node, block in zip(nodes, branch_blocks)):
        return None
    for action, node_id in terminal_actions.items():
        nodes.append({
            "node_id": node_id,
            "node_name": "办理结果交接",
            "section_path": "source_terminal_action",
            "level": 1,
            "hierarchy_kind": "source_terminal",
            "semantic_role": "terminal",
            "node_key_info": action,
            "source_body": action,
            "instruction": f"执行原文办理动作：{action}；具体选择条件未明确时先澄清，不自行选择",
            "is_end_state": True,
            "transitions": [],
        })
    return nodes


def _separate_hierarchy_context(
    procedure: str,
    items: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], str]:
    """Keep unnumbered context and document-wide rules outside executable nodes."""
    context: List[str] = []
    kept: List[Dict[str, Any]] = []
    for item in items:
        if item.get("kind") == "preamble":
            context.append(str(item.get("body") or "").strip())
            continue
        kept.append(dict(item))

    # The segmenter appends unnumbered trailing lines to the last numbered
    # node. Recover only explicitly labelled document-wide policies; local
    # numbered exception handlers remain attached to their numbered owner.
    if kept:
        last = kept[-1]
        start_line = int(last.get("source_line_start") or 0)
        trailing = [
            (number, line.strip())
            for number, line in enumerate(procedure.splitlines(), start=1)
            if number > start_line and _SHARED_POLICY_RE.match(line.strip())
        ]
        for number, heading in trailing:
            suffix = "\n".join(procedure.splitlines()[number - 1 :]).strip()
            if not _SHARED_POLICY_SCOPE_RE.search(suffix):
                continue
            first = str(last.get("body") or "")
            marker = first.find(heading)
            if marker < 0:
                continue
            last["body"] = first[:marker].rstrip(" ；;")
            context.append(suffix)
            break
    return kept, "\n\n".join(value for value in context if value)


def _build_nodes_from_steps(steps: List[str]) -> List[Dict[str, Any]]:
    from .business_text_utils import apply_short_node_names_preserving_semantics

    nodes: List[Dict[str, Any]] = []
    for idx, step in enumerate(steps, start=1):
        name = " ".join(step.split())
        if not name:
            continue
        nodes.append(
            {
                "node_id": f"node_{idx:03d}",
                "node_name": name,
                "title": _derive_step_title(name, idx),
                "level": 1,
                "hierarchy_kind": "flat",
                "node_key_info": name,
            }
        )
    return apply_short_node_names_preserving_semantics(nodes)


def _extract_nodes_from_node_markdown(md_text: str) -> List[Dict[str, Any]]:
    """按 backbone 同款规则提取节点（`## ` 标题 + `- node_name:` + `- node_id:`）。"""
    nodes: List[Dict[str, Any]] = []
    title = ""
    fields: Dict[str, str] = {}

    def _flush() -> None:
        nonlocal title, fields
        node_id = (fields.get("node_id") or "").strip().strip("`").strip()
        if not node_id:
            title, fields = "", {}
            return
        node_name = (fields.get("node_name") or "").strip()
        key_info = (fields.get("node_key_info") or fields.get("instruction") or "").strip()
        node: Dict[str, Any] = {
            "node_id": node_id,
            "node_name": node_name,
            "title": title,
        }
        if key_info:
            node["node_key_info"] = key_info
            node["instruction"] = (fields.get("instruction") or key_info).strip()
        for key in (
            "section_path",
            "hierarchy_kind",
            "parent_node_id",
            "semantic_role",
            "runtime_action",
            "runtime_directive",
            "business_outcome",
            "control_type",
            "semantic_terminal_class",
            "branch_marker",
        ):
            val = (fields.get(key) or "").strip().strip("`").strip()
            if val:
                node[key] = val
        source_units = (fields.get("source_unit_ids") or "").strip().strip("`").strip()
        if source_units:
            node["source_unit_ids"] = [
                value.strip() for value in source_units.split(",") if value.strip()
            ]
        transitions = (fields.get("transitions_json") or "").strip()
        if transitions:
            try:
                import json

                parsed_transitions = json.loads(transitions)
                if isinstance(parsed_transitions, list):
                    node["transitions"] = [
                        item for item in parsed_transitions if isinstance(item, dict)
                    ]
            except Exception:
                pass
        if str(fields.get("is_end_state") or "").strip().lower() in {"true", "1", "yes"}:
            node["is_end_state"] = True
        refs = (fields.get("reference_section_paths") or "").strip().strip("`").strip()
        if refs:
            node["reference_section_paths"] = [x.strip() for x in refs.split(",") if x.strip()]
        level_raw = (fields.get("level") or "").strip()
        if level_raw.isdigit():
            node["level"] = int(level_raw)
        nodes.append(node)
        title, fields = "", {}

    for raw in (md_text or "").splitlines():
        s = raw.strip()
        if s.startswith("## "):
            if fields.get("node_id"):
                _flush()
            heading = s[3:].strip()
            heading_match = re.match(
                r"^\d+(?:\.\d+)*\.\s+(?P<title>.+)$", heading
            )
            title = (
                heading_match.group("title").strip()
                if heading_match
                else heading
            )
            fields = {}
            continue
        m = re.match(r"^-\s*([A-Za-z0-9_]+)\s*:\s*(.*)$", s)
        if m:
            fields[m.group(1)] = m.group(2).strip()
    if fields.get("node_id"):
        _flush()
    return [n for n in nodes if n.get("node_id")]


def build_normalized_markdown(
    nodes: List[Dict[str, Any]],
    *,
    reference_text: str = "",
    title: str = "# Step1 主SOP（Procedure 文本解析）",
) -> str:
    """生成标准节点 markdown；Referance 原文以一级标题段附在末尾。

    下游 ``build_main_sop_backbone_from_markdown`` / ``_extract_main_sop_nodes*``
    只识别 ``## `` + ``- node_id:`` 结构，Referance 段天然被忽略。
    层级字段以 ``section_path`` / ``level`` / ``parent_node_id`` / ``hierarchy_kind`` 写出。
    """
    if not nodes:
        return ""
    from .sop_hierarchy_semantics import derive_execution_instruction

    lines = [title, ""]
    for idx, node in enumerate(nodes, start=1):
        heading = node.get("title") or node.get("node_name") or f"node_{idx:03d}"
        heading_index = str(node.get("section_path") or idx).strip()
        heading = " ".join(str(heading).split())
        if heading_index:
            heading = re.sub(
                rf"^{re.escape(heading_index)}(?:[.、)）:：]|\s)+",
                "",
                heading,
                count=1,
            ).strip() or heading
        lines.extend(
            [
                f"## {heading_index}. {heading}",
                f"- node_name: {node.get('node_name', '')}",
                f"- node_id: `{node.get('node_id', f'node_{idx:03d}')}`",
            ]
        )
        section_path = str(node.get("section_path") or "").strip()
        if section_path:
            lines.append(f"- section_path: `{section_path}`")
        level = node.get("level")
        if level is not None and str(level).strip() != "":
            lines.append(f"- level: {int(level)}")
        parent_id = str(node.get("parent_node_id") or "").strip()
        if parent_id:
            lines.append(f"- parent_node_id: `{parent_id}`")
        kind = str(node.get("hierarchy_kind") or "").strip()
        if kind and kind != "flat":
            lines.append(f"- hierarchy_kind: `{kind}`")
        semantic_role = str(node.get("semantic_role") or "").strip()
        if semantic_role:
            lines.append(f"- semantic_role: `{semantic_role}`")
        for field in (
            "runtime_action",
            "runtime_directive",
            "business_outcome",
            "control_type",
            "semantic_terminal_class",
            "branch_marker",
        ):
            value = str(node.get(field) or "").strip()
            if value:
                lines.append(f"- {field}: `{value}`")
        source_units = [
            str(value).strip()
            for value in (node.get("source_unit_ids") or [])
            if str(value).strip()
        ]
        if source_units:
            lines.append(f"- source_unit_ids: `{','.join(source_units)}`")
        transitions = [
            item for item in (node.get("transitions") or []) if isinstance(item, dict)
        ]
        if transitions:
            import json

            lines.append(
                "- transitions_json: "
                + json.dumps(transitions, ensure_ascii=False, separators=(",", ":"))
            )
        if node.get("is_end_state") is True:
            lines.append("- is_end_state: true")
        reference_paths = [
            str(value).strip()
            for value in (node.get("reference_section_paths") or [])
            if str(value).strip()
        ]
        if reference_paths:
            lines.append(f"- reference_section_paths: `{','.join(reference_paths)}`")
        # 短标签场景：完整业务语义写在 node_key_info，供下游 backbone / LLM 消费
        key_info = node.get("node_key_info")
        if isinstance(key_info, list):
            key_info = "；".join(str(x).strip() for x in key_info if str(x).strip())
        key_info = " ".join(str(key_info or "").split())
        short_name = " ".join(str(node.get("node_name") or "").split())
        if key_info and key_info != short_name:
            lines.append(f"- node_key_info: {key_info}")
        action = derive_execution_instruction(node)
        if action:
            lines.append(f"- instruction: {' '.join(action.split())}")
        lines.append("")
    if (reference_text or "").strip():
        lines.extend(["# Referance file:", "", reference_text.strip(), ""])
    return "\n".join(lines).strip()


def _add_missing_execution_instructions(markdown: str, nodes: List[Dict[str, Any]]) -> str:
    """Enrich confirmed Markdown without rewriting its other fields."""
    from .sop_hierarchy_semantics import derive_execution_instruction

    by_id = {str(node.get("node_id") or ""): node for node in nodes}
    sections = re.split(r"(?=^## )", markdown, flags=re.M)
    enriched: List[str] = []
    for section in sections:
        match = re.search(r"(?m)^- node_id:\s*`?([^`\s]+)", section)
        node = by_id.get(match.group(1)) if match else None
        if node:
            action = derive_execution_instruction(node)
            if action:
                lines = section.splitlines(keepends=True)
                existing = next(
                    (
                        index for index, line in enumerate(lines)
                        if line.startswith("- instruction:")
                    ),
                    -1,
                )
                if existing >= 0:
                    newline = "\r\n" if lines[existing].endswith("\r\n") else "\n"
                    lines[existing] = f"- instruction: {' '.join(action.split())}{newline}"
                    enriched.append("".join(lines))
                    continue
                anchor = next(
                    (
                        index
                        for index, line in reversed(list(enumerate(lines)))
                        if line.startswith("- node_key_info:")
                    ),
                    next(
                        (
                            index
                            for index, line in enumerate(lines)
                            if line.startswith("- node_id:")
                        ),
                        -1,
                    ),
                )
                if anchor >= 0:
                    newline = "\r\n" if "\r\n" in section else "\n"
                    if not lines[anchor].endswith(("\n", "\r")):
                        lines[anchor] += newline
                    lines.insert(anchor + 1, f"- instruction: {' '.join(action.split())}{newline}")
                    section = "".join(lines)
        enriched.append(section)
    return "".join(enriched)


def missing_execution_content_nodes(markdown: str) -> List[Dict[str, str]]:
    """Find leaf stages whose normalized Markdown has neither action nor script."""
    from .sop_hierarchy_semantics import extract_fixed_scripts

    nodes = _extract_nodes_from_node_markdown(markdown)
    parent_ids = {
        str(node.get("parent_node_id") or "")
        for node in nodes
        if node.get("parent_node_id")
    }
    by_id = {
        str(node.get("node_id") or ""): node
        for node in nodes
        if node.get("node_id")
    }
    gaps: List[Dict[str, str]] = []
    for section in re.split(r"(?=^## )", markdown, flags=re.M):
        match = re.search(r"(?m)^- node_id:\s*`?([^`\s]+)", section)
        node_id = match.group(1) if match else ""
        node = by_id.get(node_id)
        if not node or node_id in parent_ids:
            continue
        if re.search(r"(?m)^- instruction:\s*\S", section):
            continue
        if extract_fixed_scripts(str(node.get("node_key_info") or "")):
            continue
        gaps.append(
            {
                "node_id": node_id,
                "node_name": str(node.get("node_name") or node.get("title") or "").strip(),
            }
        )
    return gaps


def _parse_at_separated(text: str, *, title: str) -> SopDocument:
    """旧契约 A@B@C@：保持 parlant_resume_seed 既有行为（含不足 5 段补收尾节点）。"""
    parts = [p.strip() for p in text.split("@") if p and p.strip()]
    nodes: List[Dict[str, Any]] = []
    for idx, part in enumerate(parts, start=1):
        nodes.append(
            {
                "node_id": f"node_{idx:03d}",
                "node_name": part,
                "title": " ".join(part.split())[:80] or f"Node {idx}",
                "level": 1,
                "hierarchy_kind": "flat",
            }
        )
    if 0 < len(parts) < 5:
        nodes.append(
            {
                "node_id": "node_005",
                "node_name": _LEGACY_CLOSING_NODE,
                "title": _LEGACY_CLOSING_NODE[:80],
                "level": 1,
                "hierarchy_kind": "flat",
            }
        )
    md = build_normalized_markdown(nodes, title=title)
    return SopDocument(
        source_format="at_separated",
        procedure_text=text,
        reference_text="",
        nodes=nodes,
        normalized_markdown=md,
        hierarchy_detected=False,
        parse_mode="flat",
    )


def _parse_bracketed_node_blocks(
    procedure: str,
    *,
    source_format: str,
    reference_text: str,
    title: str,
) -> Optional[SopDocument]:
    lines = procedure.splitlines()
    headings = [
        (index, match)
        for index, line in enumerate(lines)
        if (match := _BRACKET_NODE_HEADING_RE.match(line))
    ]
    if len(headings) < 2:
        return None

    numbers = [int(match.group("marker")) for _, match in headings]
    number_to_id = {number: f"node_{number:03d}" for number in numbers}
    titles = {int(match.group("marker")): match.group("title").strip() for _, match in headings}
    duplicate_numbers = sorted({number for number in numbers if numbers.count(number) > 1})
    unresolved_targets: List[Dict[str, Any]] = []
    title_mismatches: List[Dict[str, Any]] = []
    action_only_branches: List[Dict[str, Any]] = []
    unresolved_terminal_outcomes: List[Dict[str, Any]] = []
    nodes: List[Dict[str, Any]] = []
    action_only_count = 0

    def quoted_speech(value: str) -> str:
        match = _BRACKET_SPEECH_RE.match(value.strip())
        return match.group("speech").strip() if match else ""

    def title_key(value: str) -> str:
        return re.sub(r"[（(][^）)]*[）)]|[\s+_\-]+", "", value).lower()

    for position, (start, heading) in enumerate(headings):
        number = int(heading.group("marker"))
        node_id = number_to_id[number]
        node_title = heading.group("title").strip()
        stop = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
        body_lines = lines[start + 1 : stop]
        speeches: List[str] = []
        conditional_scripts: List[Dict[str, str]] = []
        local_actions: List[str] = []
        post_actions: List[str] = []
        bullet_actions: List[str] = []
        transitions: List[Dict[str, str]] = []
        reference_paths: List[str] = []

        for line_index, raw_line in enumerate(body_lines):
            line = raw_line.strip()
            if not line:
                continue
            robot = _BRACKET_ROBOT_RE.match(line)
            if robot:
                speeches.append(quoted_speech(robot.group("speech")) or robot.group("speech").strip())
                continue
            bullet = re.match(r"^[-*]\s+(?P<body>.+)$", line)
            if bullet:
                content = bullet.group("body").strip()
                labeled = re.match(r"^(?P<label>.+?)\s*[:：]\s*(?P<speech>.*)$", content)
                if labeled:
                    condition = labeled.group("label").strip()
                    script = quoted_speech(labeled.group("speech"))
                    if not script and line_index + 1 < len(body_lines):
                        script = quoted_speech(body_lines[line_index + 1])
                    if script:
                        conditional_scripts.append({"condition": condition, "script": script})
                    else:
                        bullet_actions.append(content)
                else:
                    bullet_actions.append(content)
                continue
            arrow = re.match(r"^→\s*(?P<body>.+)$", line)
            if not arrow:
                continue
            parts = re.split(r"\s*→\s*", arrow.group("body"), maxsplit=1)
            if len(parts) == 1:
                script = quoted_speech(body_lines[line_index + 1]) if line_index + 1 < len(body_lines) else ""
                if script and parts[0].rstrip().endswith(("：", ":")):
                    conditional_scripts.append({"condition": parts[0].rstrip("：: "), "script": script})
                else:
                    post_actions.append(parts[0].strip())
                continue
            condition, outcome = (part.strip() for part in parts)
            target = _BRACKET_NODE_TARGET_RE.search(outcome)
            if target:
                target_number = int(target.group("marker"))
                target_id = number_to_id.get(target_number)
                if not target_id:
                    unresolved_targets.append({"from": number, "target": target_number, "line": line})
                    continue
                edge: Dict[str, str] = {
                    "target_state_id": target_id,
                    "condition": condition,
                    "source": "sop_explicit_prose_route",
                    "evidence": line,
                }
                branch_action = re.sub(
                    r"(?:跳转|转入|进入|继续|返回|回到)\s*$", "", outcome[: target.start()]
                ).strip(" ，,。；; ")
                if branch_action:
                    edge["branch_action"] = branch_action
                    local_actions.append(f"{condition}时，{branch_action}")
                transitions.append(edge)
                if str(target_number) not in reference_paths:
                    reference_paths.append(str(target_number))
                referenced_title = str(target.group("title") or "").strip()
                actual_title = titles.get(target_number, "")
                if referenced_title and actual_title:
                    expected_key, actual_key = title_key(referenced_title), title_key(actual_title)
                    if expected_key and actual_key and expected_key not in actual_key and actual_key not in expected_key:
                        title_mismatches.append({
                            "from": number,
                            "target": target_number,
                            "referenced_title": referenced_title,
                            "actual_title": actual_title,
                        })
            elif condition and outcome:
                action_only_count += 1
                action_only_branches.append({"from": number, "condition": condition, "action": outcome})
                if re.search(r"结束|挂机|不再拨打|停止联系", outcome):
                    unresolved_terminal_outcomes.append({
                        "from": number,
                        "condition": condition,
                        "action": outcome,
                    })
                local_actions.append(f"{condition}时，{outcome}")

        instruction_parts: List[str] = []
        if len(speeches) > 1:
            instruction_parts.append("按顺序逐项询问并记录回答")
        instruction_parts.extend(f"固定话术：“{speech}”" for speech in speeches)
        instruction_parts.extend(
            f"{item['condition']}时使用话术：“{item['script']}”"
            for item in conditional_scripts
        )
        instruction_parts.extend(local_actions)
        if bullet_actions:
            if "转人工" in node_title:
                instruction_parts.extend(f"{condition}时转人工" for condition in bullet_actions)
            else:
                instruction_parts.extend(f"处理{condition}" for condition in bullet_actions)
        instruction_parts.extend(post_actions)
        is_handoff = "转人工" in node_title or "人工承接" in node_title
        is_end = not transitions and bool(re.search(r"收尾|结束|终止", node_title) or is_handoff)
        if not instruction_parts:
            instruction_parts.append(node_title)
        source_body = "\n".join(body_lines).strip()
        node: Dict[str, Any] = {
            "node_id": node_id,
            "node_name": node_title,
            "title": node_title,
            "section_path": str(number),
            "level": 1,
            "hierarchy_kind": "bracketed_node",
            "semantic_role": "branch_route" if transitions else ("terminal" if is_end else "stage"),
            "node_key_info": "；".join([node_title, *(line.strip() for line in body_lines if line.strip())]),
            "source_body": source_body,
            "instruction": "；".join(instruction_parts),
            "fixed_scripts": speeches,
            "conditional_scripts": conditional_scripts,
            "transitions": transitions,
            "reference_section_paths": reference_paths,
            "is_end_state": is_end,
            "source_line_start": start + 1,
            "source_line_end": stop,
        }
        if is_handoff:
            node["control_type"] = "handoff"
            node["semantic_terminal_class"] = "handoff"
        nodes.append(node)

    residual_markers = [
        {"marker": f"节点{number}", "context": "duplicate bracketed node number"}
        for number in duplicate_numbers
    ] + [
        {"marker": f"节点{item['target']}", "context": item["line"]}
        for item in unresolved_targets
    ]
    reachable = {nodes[0]["node_id"]} if nodes else set()
    pending = list(reachable)
    by_id = {node["node_id"]: node for node in nodes}
    while pending:
        current = pending.pop()
        for edge in by_id[current]["transitions"]:
            target_id = edge["target_state_id"]
            if target_id in by_id and target_id not in reachable:
                reachable.add(target_id)
                pending.append(target_id)
    diagnostics = {
        "structure_classifier": "bracketed_node_blocks_v1",
        "marker_candidates": len(headings),
        "marker_hits": len(headings),
        "residual_markers": residual_markers,
        "duplicate_node_numbers": duplicate_numbers,
        "unresolved_targets": unresolved_targets,
        "target_title_mismatches": title_mismatches,
        "source_branch_count": sum(len(node["transitions"]) for node in nodes),
        "action_only_branch_count": action_only_count,
        "action_only_branches": action_only_branches,
        "unresolved_terminal_outcomes": unresolved_terminal_outcomes,
        "not_reachable_from_explicit_edges": [
            node["node_id"] for node in nodes if node["node_id"] not in reachable
        ],
        "conditional_script_count": sum(len(node["conditional_scripts"]) for node in nodes),
    }
    return SopDocument(
        source_format=source_format,
        procedure_text=procedure,
        reference_text=reference_text,
        nodes=nodes,
        normalized_markdown=build_normalized_markdown(nodes, reference_text=reference_text, title=title),
        hierarchy_detected=True,
        parse_mode="bracketed_nodes",
        parse_diagnostics=diagnostics,
    )


def _parse_numbered_action_blocks(
    procedure: str,
    *,
    source_format: str,
    reference_text: str,
    title: str,
) -> Optional[SopDocument]:
    """Keep complete numbered action/script/branch sections as one state each."""
    lines = procedure.splitlines()
    headings = [
        (index, match)
        for index, line in enumerate(lines)
        if (match := _NUMBERED_ACTION_HEADING_RE.match(line))
    ]
    numbers = [int(match.group("marker")) for _, match in headings]
    if len(headings) < 2 or numbers != list(range(1, len(headings) + 1)):
        return None
    sections = [
        lines[start + 1 : headings[index + 1][0] if index + 1 < len(headings) else len(lines)]
        for index, (start, _) in enumerate(headings)
    ]
    required = ("**执行动作：**", "**处理分支：**")
    if any(
        not all(any(marker in line for line in body) for marker in required)
        or not any(_NUMBERED_FIXED_SCRIPT_LABEL_RE.search(line) for line in body)
        for body in sections
    ):
        return None

    nodes: List[Dict[str, Any]] = []
    unresolved_targets: List[Dict[str, Any]] = []
    action_only_branches: List[Dict[str, Any]] = []
    for (start, heading), body in zip(headings, sections):
        number = int(heading.group("marker"))
        node_title = heading.group("title").strip()
        action = " ".join(
            line.split("**执行动作：**", 1)[1].strip()
            for line in body if "**执行动作：**" in line
        ).strip()
        script_lines: List[str] = []
        in_scripts = False
        for raw in body:
            line = raw.strip()
            if match := _NUMBERED_FIXED_SCRIPT_LABEL_RE.search(line):
                in_scripts = True
                line = line[match.end():].strip()
            elif "**处理分支：**" in line:
                in_scripts = False
            elif line.startswith("**源文参考话术"):
                in_scripts = False
            if in_scripts and line:
                script_lines.append(line)
        scripts = [
            match.group(1)
            for line in script_lines
            if (match := _BRACKET_SPEECH_RE.match(line))
        ]
        transitions: List[Dict[str, str]] = []
        local_actions: List[str] = []
        references: List[str] = []
        for raw in body:
            line = raw.strip()
            match = re.match(r"^[-*]\s+(?P<condition>.+?)\s*→\s*(?P<outcome>.+)$", line)
            if not match:
                continue
            condition = match.group("condition").strip()
            outcome = match.group("outcome").strip()
            targets = re.findall(r"节点\s*(\d{1,3})(?!\d)", outcome)
            if len(targets) == 1:
                target = int(targets[0])
                if target not in numbers:
                    unresolved_targets.append({"from": number, "target": target, "line": line})
                    continue
                target_id = f"node_{target:03d}"
                edge: Dict[str, str] = {
                    "target_state_id": target_id,
                    "condition": condition,
                    "source": "sop_explicit_branch_list",
                    "evidence": line,
                }
                target_match = re.search(rf"节点\s*{target}(?!\d)", outcome)
                branch_action = outcome[target_match.end():].strip(" ，,。；; ") if target_match else ""
                if branch_action:
                    edge["branch_action"] = branch_action
                    local_actions.append(f"{condition}时，{branch_action}")
                transitions.append(edge)
                if str(target) not in references:
                    references.append(str(target))
            else:
                action_only_branches.append({"from": number, "condition": condition, "action": outcome})
                if "留在本节点" in outcome:
                    local_actions.append(f"{condition}时，{outcome}")
        instruction = "；".join(
            part for part in (
                action,
                *(f"固定话术：“{script}”" for script in scripts),
                *local_actions,
            ) if part
        )
        is_end = not transitions and bool(re.search(r"结束|收尾|终止", node_title))
        nodes.append({
            "node_id": f"node_{number:03d}",
            "node_name": node_title,
            "title": node_title,
            "section_path": str(number),
            "level": 1,
            "hierarchy_kind": "bracketed_node",
            "semantic_role": "branch_route" if transitions else ("terminal" if is_end else "stage"),
            "node_key_info": "；".join([node_title, *(line.strip() for line in body if line.strip())]),
            "source_body": "\n".join(body).strip(),
            "instruction": instruction or node_title,
            "fixed_scripts": scripts,
            "conditional_scripts": [],
            "transitions": transitions,
            "reference_section_paths": references,
            "is_end_state": is_end,
            "source_line_start": start + 1,
            "source_line_end": start + len(body) + 1,
        })

    reachable = {nodes[0]["node_id"]}
    pending = list(reachable)
    by_id = {node["node_id"]: node for node in nodes}
    while pending:
        current = pending.pop()
        for edge in by_id[current]["transitions"]:
            target_id = edge["target_state_id"]
            if target_id not in reachable:
                reachable.add(target_id)
                pending.append(target_id)
    diagnostics = {
        "structure_classifier": "numbered_action_blocks_v1",
        "source_branch_count": sum(len(node["transitions"]) for node in nodes),
        "action_only_branch_count": len(action_only_branches),
        "action_only_branches": action_only_branches,
        "unresolved_targets": unresolved_targets,
        "residual_markers": [
            {"marker": f"节点{item['target']}", "context": item["line"]}
            for item in unresolved_targets
        ],
        "not_reachable_from_explicit_edges": [
            node["node_id"] for node in nodes if node["node_id"] not in reachable
        ],
    }
    return SopDocument(
        source_format=source_format,
        procedure_text=procedure,
        reference_text=reference_text,
        nodes=nodes,
        normalized_markdown=build_normalized_markdown(nodes, reference_text=reference_text, title=title),
        hierarchy_detected=True,
        parse_mode="bracketed_nodes",
        parse_diagnostics=diagnostics,
    )


def parse_sop_document(raw: str, *, title: str = "# Step1 主SOP（Procedure 文本解析）") -> SopDocument:
    """统一解析入口。输入可为 Procedure 文档 / Step1 markdown / @ 分隔 / 自由文字 / 文件路径。"""
    text = _read_if_file_path(raw)
    if not text:
        return SopDocument(source_format="empty", procedure_text="", reference_text="")

    text, _promoted = promote_thin_procedure_from_reference(text)

    # 1) Step1 结构化 markdown：原样透传；若尾部含 Referance 段，拆出供 prompt 使用
    if "- node_id:" in text and "## " in text:
        _, reference, _ = _split_procedure_reference(text)
        nodes = _extract_nodes_from_node_markdown(text)
        from .sop_clause_roles import filter_constraint_nodes, flat_sequence_pairs

        inline_flow_markdown = any(
            str(node.get("hierarchy_kind") or "").strip().lower()
            in {"inline_flow", "inline_flow_tree"}
            or bool(node.get("source_unit_ids"))
            for node in nodes
            if isinstance(node, dict)
        )
        if inline_flow_markdown:
            excluded_constraints = []
        else:
            nodes, excluded_constraints = filter_constraint_nodes(nodes)
        structure_mode = (
            "flat" if inline_flow_markdown else classify_sop_structure(nodes)
        )
        normalized = (
            build_normalized_markdown(nodes, reference_text=reference, title=title)
            if excluded_constraints
            else _add_missing_execution_instructions(text, nodes)
        )
        return SopDocument(
            source_format="step1_markdown",
            procedure_text=text,
            reference_text=reference,
            nodes=nodes,
            normalized_markdown=normalized,
            hierarchy_detected=structure_mode == "hierarchy",
            parse_mode=(
                "inline_flow"
                if inline_flow_markdown
                else ("hierarchy_clean" if structure_mode == "hierarchy" else "flat")
            ),
            parse_diagnostics={
                "structure_classifier": (
                    "inline_flow_markdown_v1"
                    if inline_flow_markdown
                    else "explicit_source_structure_v2"
                ),
                "excluded_constraint_nodes": excluded_constraints,
                "flat_sequence_eligible": (
                    structure_mode == "flat" and bool(flat_sequence_pairs(nodes))
                ),
            },
        )

    # 2) @ 分隔（单行、无 markdown 结构）
    if "@" in text and "\n" not in text and "## " not in text:
        return _parse_at_separated(text, title=title)

    # 3) Procedure / Referance 文档；无 Procedure 标题时整体视为自由文字
    procedure, reference, matched = _split_procedure_reference(text)
    source_format = "procedure_document" if matched else "free_text"

    numbered_actions = _parse_numbered_action_blocks(
        procedure,
        source_format=source_format,
        reference_text=reference,
        title=title,
    )
    if numbered_actions is not None:
        return numbered_actions

    bracketed = _parse_bracketed_node_blocks(
        procedure,
        source_format=source_format,
        reference_text=reference,
        title=title,
    )
    if bracketed is not None:
        return bracketed

    # Compact flow notation is a source structure of its own.  It must be
    # recognized before sentence-based flat splitting, otherwise scripts are
    # fragmented and the tail is folded into the flat node limit.
    from .sop_inline_flow import (
        inline_flow_nodes,
        looks_like_inline_flow,
        parse_inline_flow,
    )

    mixed_inline_lines = [
        line.strip()
        for line in procedure.splitlines()
        if re.search(r"(?:->|→)", line) and "|" in line
    ]
    non_inline_procedure = "\n".join(
        line
        for line in procedure.splitlines()
        if not (re.search(r"(?:->|→)", line) and "|" in line)
    ).strip()
    mixed_hier_items, mixed_hierarchy_detected, mixed_diagnostics = (
        _segment_hierarchical_items(non_inline_procedure)
        if mixed_inline_lines and non_inline_procedure
        else ([], False, {})
    )
    if mixed_inline_lines and mixed_hierarchy_detected:
        hierarchy_nodes = _build_nodes_from_hier_items(mixed_hier_items)
        for index, node in enumerate(hierarchy_nodes, start=1):
            node["source_unit_ids"] = [f"hier_{index:03d}"]
        combined_flow_ir: Dict[str, Any] = {
            "version": "1.0",
            "structure_mode": "hierarchy_inline_mixed",
            "units": [],
            "explicit_edges": [],
            "branch_unit_ids": [],
            "unresolved_branch_owners": [],
        }
        for segment_index, inline_text in enumerate(mixed_inline_lines, start=1):
            segment_ir = parse_inline_flow(inline_text)
            id_map = {
                str(unit.get("source_unit_id") or ""): (
                    f"mixed_{segment_index:03d}_{unit.get('source_unit_id')}"
                )
                for unit in (segment_ir.get("units") or [])
                if isinstance(unit, dict) and unit.get("source_unit_id")
            }
            for unit in segment_ir.get("units") or []:
                if not isinstance(unit, dict):
                    continue
                source_id = str(unit.get("source_unit_id") or "")
                combined_flow_ir["units"].append(
                    {**unit, "source_unit_id": id_map.get(source_id, source_id)}
                )
            for edge in segment_ir.get("explicit_edges") or []:
                if not isinstance(edge, dict):
                    continue
                combined_flow_ir["explicit_edges"].append(
                    {
                        **edge,
                        "from_source_unit_id": id_map.get(
                            str(edge.get("from_source_unit_id") or ""), ""
                        ),
                        "to_source_unit_id": id_map.get(
                            str(edge.get("to_source_unit_id") or ""), ""
                        ),
                    }
                )
            for branch in segment_ir.get("branch_unit_ids") or []:
                remapped = [id_map.get(str(source_id), "") for source_id in branch]
                combined_flow_ir["branch_unit_ids"].append(
                    [source_id for source_id in remapped if source_id]
                )

        combined_flow_ir["source_unit_count"] = len(combined_flow_ir["units"])
        combined_flow_ir["source_coverage"] = (
            1.0 if combined_flow_ir["units"] else 0.0
        )
        inline_nodes = inline_flow_nodes(combined_flow_ir)
        node_offset = len(hierarchy_nodes)
        node_id_map = {
            str(node.get("node_id") or ""): f"node_{node_offset + index:03d}"
            for index, node in enumerate(inline_nodes, start=1)
        }
        for node in inline_nodes:
            old_id = str(node.get("node_id") or "")
            node["node_id"] = node_id_map.get(old_id, old_id)
            for edge in node.get("transitions") or []:
                if isinstance(edge, dict):
                    target = str(edge.get("target_state_id") or "")
                    edge["target_state_id"] = node_id_map.get(target, target)

        if hierarchy_nodes and inline_nodes:
            owner = hierarchy_nodes[-1]
            owner_transitions = [
                dict(edge)
                for edge in (owner.get("transitions") or [])
                if isinstance(edge, dict)
            ]
            source_to_node = {
                str((node.get("source_unit_ids") or [""])[0]): str(
                    node.get("node_id") or ""
                )
                for node in inline_nodes
                if node.get("source_unit_ids")
            }
            unit_by_id = {
                str(unit.get("source_unit_id") or ""): unit
                for unit in combined_flow_ir["units"]
                if isinstance(unit, dict)
            }
            for branch_index, branch in enumerate(
                combined_flow_ir["branch_unit_ids"], start=1
            ):
                if not branch:
                    continue
                first_source_id = str(branch[0])
                target_id = source_to_node.get(first_source_id, "")
                unit = unit_by_id.get(first_source_id) or {}
                condition = str(
                    unit.get("branch_marker")
                    or unit.get("body")
                    or unit.get("label")
                    or f"来源分支{branch_index}"
                ).strip()
                if target_id:
                    owner_transitions.append(
                        {
                            "transition_id": (
                                f"{owner.get('node_id')}:mixed:{branch_index:03d}"
                            ),
                            "target_state_id": target_id,
                            "condition": condition,
                            "source": "mixed_inline_branch_owner",
                        }
                    )
            owner["transitions"] = owner_transitions
            owner["is_end_state"] = False

        nodes = hierarchy_nodes + inline_nodes
        diagnostics = {
            **mixed_diagnostics,
            "structure_classifier": "hierarchy_inline_mixed_v1",
            "inline_flow_ir": combined_flow_ir,
            "source_unit_count": len(nodes),
            "unresolved_branch_owners": [],
            "flat_sequence_eligible": False,
        }
        return SopDocument(
            source_format=source_format,
            procedure_text=procedure,
            reference_text=reference,
            nodes=nodes,
            normalized_markdown=build_normalized_markdown(
                nodes,
                reference_text=reference,
                title=title,
            ),
            hierarchy_detected=True,
            parse_mode="hierarchy_inline_mixed",
            parse_diagnostics=diagnostics,
        )

    if looks_like_inline_flow(procedure):
        flow_ir = parse_inline_flow(procedure)
        nodes = inline_flow_nodes(flow_ir)
        return SopDocument(
            source_format=source_format,
            procedure_text=procedure,
            reference_text=reference,
            nodes=nodes,
            normalized_markdown=build_normalized_markdown(
                nodes,
                reference_text=reference,
                title=title,
            ),
            hierarchy_detected=False,
            parse_mode="inline_flow",
            parse_diagnostics={
                "structure_classifier": "inline_flow_syntax_v1",
                "inline_flow_ir": flow_ir,
                "source_unit_count": int(flow_ir.get("source_unit_count") or 0),
                "unresolved_branch_owners": list(
                    flow_ir.get("unresolved_branch_owners") or []
                ),
                "flat_sequence_eligible": False,
            },
        )

    hier_items, hierarchy_detected, parse_diagnostics = _segment_hierarchical_items(procedure)
    if hierarchy_detected:
        hier_items, context_text = _separate_hierarchy_context(procedure, hier_items)
        reference = "\n\n".join(part for part in (reference, context_text) if part)
        nodes = _build_nodes_from_hier_items(hier_items)
        repaired = _repair_numbered_markdown_script_list(procedure, nodes)
        if repaired is not None:
            nodes = repaired
            parse_diagnostics = {
                **parse_diagnostics,
                "structure_classifier": "numbered_markdown_conditional_scripts_v1",
                "source_branch_count": sum(len(node.get("transitions") or []) for node in nodes),
            }
    else:
        steps = _segment_flat_fallback(procedure)
        nodes = _build_nodes_from_steps(steps)
        from .sop_clause_roles import (
            classify_flat_procedure,
            filter_constraint_nodes,
            flat_sequence_pairs,
        )

        nodes, excluded_constraints = filter_constraint_nodes(nodes)
        clause_roles = classify_flat_procedure(procedure)
        parse_diagnostics = {
            **parse_diagnostics,
            "clause_roles": clause_roles,
            "excluded_constraint_nodes": excluded_constraints,
            "flat_sequence_eligible": bool(flat_sequence_pairs(nodes)),
        }

    md = build_normalized_markdown(nodes, reference_text=reference, title=title)
    if hierarchy_detected:
        if parse_diagnostics.get("residual_markers"):
            parse_mode = "hierarchy_ambiguous"
        elif int(parse_diagnostics.get("repaired_markers") or 0) > 0:
            parse_mode = "hierarchy_mixed_repaired"
        else:
            parse_mode = "hierarchy_clean"
    else:
        parse_mode = "flat"
    return SopDocument(
        source_format=source_format,
        procedure_text=procedure,
        reference_text=reference,
        nodes=nodes,
        normalized_markdown=md,
        hierarchy_detected=hierarchy_detected,
        parse_mode=parse_mode,
        parse_diagnostics=parse_diagnostics,
    )
