"""Source-backed requirements and deterministic Gate checks for the main SOP.

The generated/planned SOP is deliberately not accepted as grounding input here.
Only the immutable source text and explicitly approved clarification text may
authorize concrete facts or branch behavior.
"""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from json_repair import repair_json

from .context_signal_catalog import render_mining_prompt
from .text_ngram import containment, text_ngrams


SOURCE_CONTRACT_MATCH_THRESHOLD = 0.42


def resolve_main_sop_contract_text(context: Dict[str, Any] | None) -> str:
    """Resolve the authoritative confirmed SOP text used by API3 contracts."""

    ctx = context if isinstance(context, dict) else {}
    for key in (
        "main_sop_contract_text",
        "source_main_sop_markdown",
        "main_sop_markdown",
        "raw_main_sop_text",
    ):
        text = str(ctx.get(key) or "").strip()
        if text:
            return text
    return ""


def _reconciliation_text(value: Any) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", str(value or "")).lower()


def _reconciliation_similarity(left: str, right: str) -> float:
    left_text = _reconciliation_text(left)
    right_text = _reconciliation_text(right)
    if not left_text or not right_text:
        return 0.0
    if left_text == right_text:
        return 1.0
    if left_text in right_text or right_text in left_text:
        return min(len(left_text), len(right_text)) / max(len(left_text), len(right_text))
    left_grams = {left_text[index : index + 2] for index in range(max(1, len(left_text) - 1))}
    right_grams = {right_text[index : index + 2] for index in range(max(1, len(right_text) - 1))}
    return len(left_grams & right_grams) / max(1, len(left_grams | right_grams))


def reconcile_sop_sources(
    confirmed_units: Sequence[Dict[str, Any]],
    evidence_units: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Map immutable evidence units to confirmed units conservatively."""

    confirmed = [dict(item) for item in confirmed_units if isinstance(item, dict)]
    evidence = [dict(item) for item in evidence_units if isinstance(item, dict)]
    mappings: List[Dict[str, Any]] = []
    missing: List[str] = []
    content_conflicts: List[Dict[str, Any]] = []
    confirmed_hits: Dict[str, List[str]] = {}
    for evidence_unit in evidence:
        evidence_id = str(evidence_unit.get("source_unit_id") or "")
        evidence_text = str(
            evidence_unit.get("source_quote")
            or evidence_unit.get("content")
            or evidence_unit.get("body")
            or ""
        )
        candidates = []
        for confirmed_unit in confirmed:
            confirmed_id = str(confirmed_unit.get("source_unit_id") or "")
            confirmed_text = str(
                confirmed_unit.get("source_quote")
                or confirmed_unit.get("content")
                or confirmed_unit.get("body")
                or ""
            )
            similarity = _reconciliation_similarity(evidence_text, confirmed_text)
            same_id = bool(evidence_id and evidence_id == confirmed_id)
            if same_id and similarity < 0.45:
                content_conflicts.append(
                    {
                        "issue_id": f"content_conflict_{len(content_conflicts) + 1:03d}",
                        "confirmed_source_unit_id": confirmed_id,
                        "evidence_source_unit_ids": [evidence_id],
                        "reason": "same_source_unit_id_has_conflicting_content",
                        "similarity": round(similarity, 4),
                    }
                )
                continue
            # A stable ID breaks ties; factual agreement still comes from text.
            score = similarity + (0.01 if same_id else 0.0)
            if score >= 0.45:
                candidates.append((score, similarity, confirmed_unit))
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        if not candidates:
            missing.append(evidence_id)
            mappings.append(
                {
                    "evidence_source_unit_id": evidence_id,
                    "confirmed_source_unit_ids": [],
                    "status": "missing",
                    "score": 0.0,
                }
            )
            continue
        score, similarity, selected = candidates[0]
        confirmed_id = str(selected.get("source_unit_id") or "")
        mappings.append(
            {
                "evidence_source_unit_id": evidence_id,
                "confirmed_source_unit_ids": [confirmed_id],
                "status": "exact" if similarity >= 1.0 else "derived",
                "score": round(min(similarity, 1.0), 4),
            }
        )
        confirmed_hits.setdefault(confirmed_id, []).append(evidence_id)
    consolidations = [
        {
            "consolidation_id": f"mapping_consolidation_{index:03d}",
            "confirmed_source_unit_id": confirmed_id,
            "evidence_source_unit_ids": evidence_ids,
            "reason": "multiple_evidence_units_are_consolidated_into_one_confirmed_unit",
        }
        for index, (confirmed_id, evidence_ids) in enumerate(
            sorted(confirmed_hits.items()), start=1
        )
        if len(evidence_ids) > 1
    ]
    conflicts = content_conflicts
    mapped = len(evidence) - len(missing)
    coverage = mapped / len(evidence) if evidence else 1.0
    decision = (
        "local_replan"
        if conflicts
        else ("block" if missing and coverage < 0.8 else "local_replan" if missing else "accept_confirmed")
    )
    return {
        "status": decision,
        "coverage": round(coverage, 4),
        "required_evidence_unit_count": len(evidence),
        "mapped_evidence_unit_count": mapped,
        "missing_evidence_source_unit_ids": missing,
        "mappings": mappings,
        "consolidations": consolidations,
        "conflicts": conflicts,
    }

_REFERENCE_HEADING_RE = re.compile(
    r"^\s*#\s*refer[ea]nce\s*file\b", re.IGNORECASE
)
_PROCEDURE_HEADING_RE = re.compile(r"^\s*#\s*procedure\b", re.IGNORECASE)
_METADATA_LINE_RE = re.compile(
    r"^\s*-\s*(?:node_id|section_path|level|parent_node_id|hierarchy_kind|"
    r"transitions_json|control_type|is_end_state)\s*:",
    re.IGNORECASE,
)
_FIELD_PREFIX_RE = re.compile(
    r"^\s*-\s*(?:node_name|node_key_info|instruction)\s*:\s*", re.IGNORECASE
)
_STRUCTURE_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"\d+(?:\.\d+)*\s*[.、)）:：]?\s+|"
    r"[一二三四五六七八九十百零两]{1,4}、\s*|"
    r"[（(][一二三四五六七八九十百零两\d]{1,4}[）)]\s*|"
    r"第\s*[一二三四五六七八九十百零两\d]+\s*(?:步|阶段|环节)\s*[:：.]?\s*|"
    r"[A-Za-z]\s*[.)）]\s+|[①②③④⑤⑥⑦⑧⑨⑩]\s*|[-*•·▪◦]\s+"
    r")"
)
_PUNCT_RE = re.compile(r"[\s\u3000，,。；;：:、.!！？?（）()【】\[\]「」『』“”\"'`#*_\-/]+")

_CN_DIGITS = {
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
}
_CN_SMALL_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_LARGE_UNITS = {"万": 10000, "亿": 100000000}
_NUMBER_TOKEN = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿]+)"
_NUMERIC_FACT_RE = re.compile(
    rf"(?P<number>{_NUMBER_TOKEN})\s*(?P<scale>万|亿)?\s*"
    r"(?P<unit>工作日|分钟|小时|秒|个月|月|周|天|年|元|块|期|次|折|成|%|％)"
)
_DATE_RE = re.compile(
    r"(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}月\d{1,2}日)"
)
_QUOTE_RE = re.compile(r"“([^”\n]{4,240})”|「([^」\n]{4,240})」|\"([^\"\n]{4,240})\"")
_SCRIPT_CONTEXT_RE = re.compile(r"(固定话术|标准话术|统一口径|逐字|必须说|回复|回答|告知|询问|播报|开场白|结束语)")
_EXACT_SCRIPT_RE = re.compile(r"(固定话术|标准话术|统一口径|逐字|必须说)")

_CONDITIONAL_RE = re.compile(
    r"(?:^|[。；;：:])\s*(?:若|如果|如|当|对于)\s*"
    r"(?P<condition>[^，,。；;：:\n]{1,90})\s*[，,：:]\s*"
    r"(?:则|应|需|需要|请|可|必须|务必|应当)?\s*"
    r"(?P<action>[^。；;：:\n]{1,140})"
)
# Flat prose often omits the comma: 「若邮件未收到则引导…」
_FLAT_CONDITIONAL_RE = re.compile(
    r"(?:^|[。；;：:])\s*(?:若|如果|如|当|对于)\s*"
    r"(?P<condition>[^，,。；;：:\n则]{1,90}?)\s*"
    r"(?:，|,|：|:)?\s*"
    r"(?:则|应|需|需要|请|可|必须|务必|应当)\s*"
    r"(?P<action>[^。；;：:\n]{1,140})"
)
_COLON_BRANCH_RE = re.compile(
    r"^(?P<condition>[^：:\n]{2,70})[：:]\s*(?P<action>[^。；;\n]{1,140})"
)
_COLON_NARRATION_PREFIX_RE = re.compile(
    r"^(?:根据|按照|依照|执行|具体|包括|内容|流程|输出|说明|提示|以下|完成标准)"
)
_COLON_STRUCTURAL_LABEL_RE = re.compile(
    r"(?:\u8282\u70b9|\u6b65\u9aa4|\u73af\u8282|\u9636\u6bb5|"
    r"\u6d41\u7a0b|\u7a0b\u5e8f|node|step|stage|process)\s*$",
    re.IGNORECASE,
)
_BRANCH_ACTION_RE = re.compile(
    r"(进入|继续|转入|转至|跳转|流转|转接|转人工|人工客服|结束|终止|挂机|收尾|预约|不再联系)"
)
# Flat troubleshooting prose uses guide/check/resend style actions more often.
_FLAT_BRANCH_ACTION_RE = re.compile(
    r"(进入|继续|转入|转至|跳转|流转|转接|转人工|人工客服|结束|终止|挂机|收尾|预约|不再联系|"
    r"引导|确认|排查|重寄|检查|记录|创建工单|礼貌收尾|告知|提示|说明|区分|参照|申请|"
    r"复制|重置|登录|联系|输出|使用)"
)
_TARGET_RE = re.compile(
    r"(?:进入|继续(?:进入)?|转入|转至|跳转(?:至|到)?|流转至|转接至)\s*"
    r"[「『“\"']?(?P<target>[^「」『』“”\"'，,。；;：:]{2,50}?)[」』”\"']?"
    r"(?:节点|环节|流程|阶段)?(?:$|[，,。；;])"
)
_OBLIGATION_RE = re.compile(r"(必须|务必|应当|需要|需|请)\s*")
_ACTION_RE = re.compile(
    r"(核验|核实|确认|记录|登记|告知|询问|转接|转人工|结束|终止|预约|"
    r"排查|检查|添加白名单|重新申请|申请重寄|重寄|复制|重置|登录|联系|"
    r"逐字输出|输出|使用标准话术|使用|创建工单|区分)"
)

_CLAIM_RE = re.compile(
    r"(独特优势|明显优势|行业领先|领先于|优于|排名第一|行业第一|唯一(?:能够|支持|提供)|"
    r"补贴|免息|返现|零利率|免费赠送|我们(?:保证|承诺)|保证(?:提供|达到|享有)|承诺(?:提供|达到))"
)
_NON_ASSERTIVE_RE = re.compile(r"(不得|禁止|避免|不可|不要|严禁|核实后|以实际为准|如有依据)")
_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")

_NEGATIVE_RE = re.compile(r"(非|不是|不属于|不需要|无需|不愿|拒绝|未完成|未通过|无需求|不相关|否认|否定)")
_POSITIVE_RE = re.compile(r"(同意|愿意|需要|确认|已完成|完成|通过|属于|有需求|相关|肯定)")
_POSITIVE_TARGET_RE = re.compile(r"(预约|购买|下单|意向|继续办理|推进|成交|签约)")
_NEGATIVE_COMPLETION_RE = re.compile(r"(?:未|无法|不能|没能)完成")
_NEGATIVE_SUBJECT_RE = re.compile(
    r"(?:非|不需要|无需|无需求|不相关(?:于)?|拒绝|不愿)\s*"
    r"(?P<subject>[\u4e00-\u9fffA-Za-z0-9]{2,24})"
)


def normalize_source_text(text: str) -> str:
    """Normalize only line endings/trailing spaces; preserve source wording."""
    lines = [line.rstrip() for line in str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip()


def source_sha256(text: str) -> str:
    return hashlib.sha256(normalize_source_text(text).encode("utf-8")).hexdigest()


def _compact(text: str) -> str:
    return _PUNCT_RE.sub("", str(text or "").lower())


def _cn_number(token: str) -> Decimal | None:
    text = str(token or "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        pass
    if all(ch in _CN_DIGITS for ch in text):
        try:
            return Decimal("".join(str(_CN_DIGITS[ch]) for ch in text))
        except InvalidOperation:
            return None
    total = 0
    section = 0
    number = 0
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_SMALL_UNITS:
            unit = _CN_SMALL_UNITS[ch]
            section += (number or 1) * unit
            number = 0
        elif ch in _CN_LARGE_UNITS:
            section += number
            total += (section or 1) * _CN_LARGE_UNITS[ch]
            section = 0
            number = 0
        else:
            return None
    return Decimal(total + section + number)


def _decimal_text(value: Decimal) -> str:
    normalized = value.normalize()
    return format(normalized, "f").rstrip("0").rstrip(".") if "." in format(normalized, "f") else format(normalized, "f")


def extract_literal_facts(text: str) -> List[Dict[str, str]]:
    """Extract high-confidence numeric/date facts with normalized comparison keys."""
    found: List[Dict[str, str]] = []
    seen: set[str] = set()
    raw_text = str(text or "")
    for match in _NUMERIC_FACT_RE.finditer(raw_text):
        number = _cn_number(match.group("number"))
        if number is None:
            continue
        scale = match.group("scale") or ""
        unit = match.group("unit")
        if scale == "万":
            number *= Decimal(10000)
        elif scale == "亿":
            number *= Decimal(100000000)
        canonical_unit = "%" if unit == "％" else unit
        key = f"{_decimal_text(number)}|{canonical_unit}"
        if key in seen:
            continue
        seen.add(key)
        suffix = raw_text[match.end() : match.end() + 10]
        ambiguous_ordinal = bool(
            canonical_unit == "次"
            and not re.search(r"\d", match.group("number"))
        )
        found.append(
            {
                "kind": "numeric",
                "raw": match.group(0),
                "value": _decimal_text(number),
                "unit": canonical_unit,
                "key": key,
                "confidence": "medium" if ambiguous_ordinal else "high",
            }
        )
    for match in _DATE_RE.finditer(raw_text):
        raw = match.group(0)
        key = "date|" + re.sub(r"[-/.年月日]", "-", raw).strip("-")
        if key in seen:
            continue
        seen.add(key)
        found.append({"kind": "date", "raw": raw, "value": raw, "unit": "date", "key": key, "confidence": "high"})
    return found


def _clean_procedure_line(raw: str) -> str:
    line = _FIELD_PREFIX_RE.sub("", str(raw or "").strip()).strip()
    line = _STRUCTURE_PREFIX_RE.sub("", line).strip()
    return line


def _procedure_source_lines(source_text: str) -> List[Tuple[int, str]]:
    """Return Procedure body lines, including same-line body after ``# Procedure``.

    Aligns with ``sop_document_parser._split_procedure_reference`` which uses
    ``match.end()`` so ``# Procedure\\ 正文…`` keeps the trailing body.
    """
    lines = normalize_source_text(source_text).splitlines()
    has_procedure = any(_PROCEDURE_HEADING_RE.match(line) for line in lines)
    in_procedure = not has_procedure
    result: List[Tuple[int, str]] = []
    for number, raw in enumerate(lines, start=1):
        proc_match = _PROCEDURE_HEADING_RE.match(raw)
        if proc_match:
            in_procedure = True
            same_line_body = _clean_procedure_line(raw[proc_match.end() :])
            if same_line_body and not same_line_body.startswith("#"):
                result.append((number, same_line_body))
            continue
        if _REFERENCE_HEADING_RE.match(raw):
            if in_procedure:
                break
            continue
        if not in_procedure or not raw.strip() or _METADATA_LINE_RE.match(raw):
            continue
        line = _clean_procedure_line(raw)
        if line and not line.startswith("#"):
            result.append((number, line))
    return result


def _flat_source_clauses(source_text: str) -> List[Tuple[int, str]]:
    """Split flat Procedure lines into semicolon/period clauses for branch extract."""
    clauses: List[Tuple[int, str]] = []
    for line_number, line in _procedure_source_lines(source_text):
        parts = [part.strip(" ，,、") for part in _CLAUSE_SPLIT_RE.split(line) if part.strip(" ，,、")]
        if not parts:
            continue
        if len(parts) == 1:
            clauses.append((line_number, parts[0]))
            continue
        for part in parts:
            if len(_compact(part)) < 6:
                continue
            clauses.append((line_number, part))
    return clauses


def _quote_has_local_script_context(line: str, start: int, end: int) -> Tuple[bool, bool]:
    """Scope script markers to the quote vicinity in one-line flat SOPs.

    A later clause saying ``标准话术`` must not turn earlier customer examples or
    UI error messages into canned responses merely because they share a line.
    """
    prefix = line[max(0, start - 56) : start]
    suffix = line[end : min(len(line), end + 40)]
    local = f"{prefix}{suffix}"
    return bool(_SCRIPT_CONTEXT_RE.search(local)), bool(_EXACT_SCRIPT_RE.search(local))


def _branch_action_pattern(source_mode: str) -> re.Pattern[str]:
    return _FLAT_BRANCH_ACTION_RE if source_mode != "hierarchy" else _BRANCH_ACTION_RE


def _find_branch_matches(line: str, *, source_mode: str) -> List[re.Match[str]]:
    action_re = _branch_action_pattern(source_mode)
    matches = list(_CONDITIONAL_RE.finditer(line))
    if source_mode != "hierarchy":
        seen_spans = {(m.start(), m.end()) for m in matches}
        for match in _FLAT_CONDITIONAL_RE.finditer(line):
            span = (match.start(), match.end())
            if span not in seen_spans:
                matches.append(match)
                seen_spans.add(span)
        matches.sort(key=lambda item: item.start())
    if not matches:
        colon_match = _COLON_BRANCH_RE.match(line)
        colon_condition = (
            colon_match.group("condition").strip() if colon_match else ""
        )
        if (
            colon_match
            and not _COLON_STRUCTURAL_LABEL_RE.search(colon_condition)
            and not re.search(r"(?:^\\|流程$|程序$|procedure$)", colon_condition, re.I)
            and not _COLON_NARRATION_PREFIX_RE.search(
                colon_condition
            )
            and action_re.search(colon_match.group("action"))
        ):
            matches = [colon_match]
    return matches


_SUMMARY_BRANCH_PREFIX_RE = re.compile(
    r"(?:概览|总览|汇总|综述|概述).{0,32}(?:包括|涵盖)\s*$"
)


def _is_summary_embedded_branch(line: str, branch_start: int) -> bool:
    """Reject a branch repeated only as part of a document-level summary."""

    return bool(_SUMMARY_BRANCH_PREFIX_RE.search(line[:branch_start]))


def _node_blob(node: Dict[str, Any]) -> str:
    return " ".join(
        str(node.get(key) or "")
        for key in ("node_name", "node_key_info", "instruction", "title", "section_path")
    )


def _best_source_node(line: str, nodes: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    compact_line = _compact(line)
    if not compact_line:
        return {}
    best: Dict[str, Any] = {}
    best_score = 0.0
    line_grams = text_ngrams(line)
    for node in nodes:
        blob = _node_blob(node)
        compact_blob = _compact(blob)
        if not compact_blob:
            continue
        if compact_line in compact_blob or compact_blob in compact_line:
            coverage = min(len(compact_line), len(compact_blob)) / max(
                len(compact_line), len(compact_blob)
            )
            # Exact containment is strong evidence, but the node whose text is
            # closest to the clause is the more specific owner. A flat 0.85
            # score made an earlier document-summary node win ties.
            score = 0.85 + (0.15 * coverage)
        else:
            score = containment(line_grams, text_ngrams(blob))
        if score > best_score:
            best_score = score
            best = node
    return best if best_score >= 0.35 else {}


_LOCAL_SCRIPT_BRANCH_RE = re.compile(
    r"^(?P<condition>[^→\n]{2,100}?)\s*(?:→|->)\s*"
    r"(?:使用|回复|播报|说出)\s*(?:固定|对应|原文)?话术\s*[:：]\s*"
    r"[“\"「](?P<script>[^”\"」]{4,300})[”\"」]\s*$"
)


def _numbered_section_owner(
    source: str, line_number: int, nodes: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    section = ""
    for line in normalize_source_text(source).splitlines()[:line_number]:
        match = re.match(r"^\s*#{1,6}\s*(\d+(?:\.\d+)*)(?:[.、)）:：]|\s)", line)
        if match:
            section = match.group(1)
    matches = [node for node in nodes if str(node.get("section_path") or "") == section]
    return matches[0] if len(matches) == 1 else {}


def _source_completion_owns_line(
    line: str,
    nodes: Sequence[Dict[str, Any]],
) -> bool:
    compact_line = _compact(line)
    if not compact_line:
        return False
    return any(
        str(node.get("hierarchy_kind") or "").strip().lower()
        == "source_completion"
        and compact_line
        in _compact(str(node.get("node_key_info") or node.get("instruction") or ""))
        for node in nodes
        if isinstance(node, dict)
    )


_HANDOFF_CLASS_RE = re.compile(
    r"(转人工|人工转接|人工承接|工单转接|人工客服|人工处理|人工服务|人工支持|人工坐席|"
    r"人工升级|创建(?:人工)?工单|人工工单|工单(?:信息)?记录|转接人工)"
)
_NEGATED_HANDOFF_RE = re.compile(
    r"(?:禁止|不得|不要|不再|无需|不必|不能|不可|严禁|避免).{0,16}"
    r"(?:转人工|人工转接|人工承接|工单转接|人工客服|人工处理|人工服务|人工支持|人工坐席|"
    r"人工升级|创建(?:人工)?工单|人工工单|工单(?:信息)?记录|转接人工)"
)
_NEGATED_APPOINTMENT_RE = re.compile(
    r"(?:禁止|不得|不要|不再|无需|不必|不能|不可|严禁|避免).{0,16}"
    r"(?:预约|登记预约|预约办理|预约回电|回电预约)"
)
_APPOINTMENT_CLASS_RE = re.compile(r"(预约|登记预约|预约办理)")
_REJECT_CLASS_RE = re.compile(r"(不再联系|勿扰|拒绝办理并?(?:结束|终止)|明确拒绝后(?:结束|终止))")
_END_CLASS_RE = re.compile(r"(结束|终止|挂机|收尾|再见)")


def _terminal_class(text: str) -> str:
    value = str(text or "")
    handoff_text = _NEGATED_HANDOFF_RE.sub("", value)
    appointment_text = _NEGATED_APPOINTMENT_RE.sub("", value)
    if re.search(
        _HANDOFF_CLASS_RE,
        handoff_text,
    ):
        return "handoff"
    if re.search(_APPOINTMENT_CLASS_RE, appointment_text):
        return "appointment"
    if re.search(_REJECT_CLASS_RE, value):
        return "reject"
    if re.search(_END_CLASS_RE, value):
        return "end"
    return ""


def _hierarchy_target_terminal_class(node: Dict[str, Any]) -> str:
    """Classify a hierarchy leaf from its own identity before its full body.

    A terminal script may mention an already completed appointment while its
    actual outcome is a farewell. Parent or historical context must not turn
    that explicit end leaf into an appointment terminal contract.
    """

    if str(node.get("semantic_role") or "") != "terminal":
        return ""
    name = str(node.get("node_name") or node.get("title") or "").strip()
    name_class = _terminal_class(name)
    if name_class:
        return name_class
    blob = str(
        node.get("node_key_info")
        or node.get("source_body")
        or node.get("instruction")
        or ""
    ).strip()
    if re.search(r"(再见|礼貌(?:结束|挂机)|结束(?:通话|对话|流程)|终止(?:通话|对话|流程))", blob):
        return "end"
    return _terminal_class(blob)


def _target_from_action(action: str) -> Tuple[str, str]:
    if _is_handoff_or_link_choice(action):
        return "结束", "end"
    match = _TARGET_RE.search(str(action or ""))
    if match:
        target = match.group("target").strip(" ，,：:")
        return target, _terminal_class(target)
    terminal_class = _terminal_class(action)
    if terminal_class == "handoff":
        return "人工处理", terminal_class
    if terminal_class == "appointment":
        return "预约", terminal_class
    if terminal_class in {"end", "reject"}:
        return "结束", terminal_class
    return "", ""


def _is_handoff_or_link_choice(action: str) -> bool:
    """Both offered fulfillment methods complete the same customer request."""
    parts = [part.strip() for part in re.split(r"(?:或(?:者)?|/)", str(action or ""))]
    return len(parts) == 2 and any(_terminal_class(part) == "handoff" for part in parts) and any(
        re.search(r"发送.{0,16}链接", part) for part in parts
    )


def _has_ambiguous_terminal_alternatives(action: str) -> bool:
    """An A-or-B terminal action cannot define one authoritative target."""
    value = str(action or "")
    if "或" not in value and "/" not in value:
        return False
    classes = {
        _terminal_class(part)
        for part in re.split(r"(?:或(?:者)?|/)", value)
    }
    return len(classes & {"end", "handoff", "reject", "appointment"}) >= 2


def _unique_terminal_target_id(
    nodes: Sequence[Dict[str, Any]],
    terminal_class: str,
    *,
    from_node_id: str = "",
) -> str:
    """Resolve a terminal action to one explicit source stage, or stay unresolved."""
    # Only handoff commonly has an explicit source action stage (create ticket)
    # before a synthetic runtime terminal. Close/appointment mentions are often
    # actions inside a routing stage and must not be bound by name alone.
    if terminal_class != "handoff":
        return ""
    candidates = [
        node
        for node in nodes
        if str(node.get("node_id") or "").strip() != from_node_id
        and _terminal_class(str(node.get("node_name") or node.get("title") or ""))
        == terminal_class
    ]
    if len(candidates) != 1:
        return ""
    return str(candidates[0].get("node_id") or "").strip()


def _unique_named_target_id(
    nodes: Sequence[Dict[str, Any]],
    target_ref: str,
    *,
    from_node_id: str = "",
) -> str:
    target = _compact(re.sub(r"(?:节点|环节|阶段)$", "", str(target_ref or "")))
    if not target:
        return ""
    ranked: List[Tuple[float, str]] = []
    for node in nodes:
        node_id = str(node.get("node_id") or "").strip()
        if not node_id or node_id == from_node_id:
            continue
        name = re.sub(
            r"(?:节点|环节|阶段)$",
            "",
            str(node.get("node_name") or node.get("title") or ""),
        )
        compact_name = _compact(name)
        if not compact_name:
            continue
        if target == compact_name:
            score = 1.0
        elif target in compact_name or compact_name in target:
            score = min(len(target), len(compact_name)) / max(len(target), len(compact_name))
        else:
            score = _reconciliation_similarity(target, compact_name)
        if score >= 0.65:
            ranked.append((score, node_id))
    ranked.sort(reverse=True)
    if not ranked or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
        return ""
    return ranked[0][1]


def _source_ref(line_number: int, line: str) -> Dict[str, Any]:
    return {"line_start": line_number, "line_end": line_number, "quote": line[:300]}


def flat_requirement_manifest_gap_reasons(
    source_text: str,
    manifest: Dict[str, Any] | None,
) -> List[str]:
    """Report source signals absent from a flat requirement manifest.

    This is a scheduling hint for a constrained supplemental extraction. It
    never promotes an inferred signal into a source-backed requirement.
    """

    by_type = ((manifest or {}).get("metrics") or {}).get("by_type") or {}

    def _count(requirement_type: str) -> int:
        try:
            return int(by_type.get(requirement_type) or 0)
        except (TypeError, ValueError):
            return 0

    clauses = [line for _line_number, line in _flat_source_clauses(source_text)]
    branch_signal = any(
        bool(_find_branch_matches(clause, source_mode="flat")) for clause in clauses
    )
    terminal_signal = any(bool(_terminal_class(clause)) for clause in clauses)
    script_signal = any(
        bool(_SCRIPT_CONTEXT_RE.search(clause) and _QUOTE_RE.search(clause))
        for clause in clauses
    )

    reasons: List[str] = []
    if branch_signal and _count("branch") == 0:
        reasons.append("branch_signal_without_manifest_branch")
    if terminal_signal and _count("terminal_rule") == 0:
        reasons.append("terminal_or_handoff_signal_without_manifest_rule")
    if script_signal and _count("fixed_script") == 0:
        reasons.append("fixed_script_signal_without_manifest_script")
    return reasons


def build_requirement_manifest(
    source_text: str,
    *,
    source_mode: str,
    nodes: Sequence[Dict[str, Any]] | None = None,
    parse_diagnostics: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Build a deterministic, evidence-backed P0 requirement manifest."""
    source = normalize_source_text(source_text)
    source_nodes = [dict(node) for node in (nodes or []) if isinstance(node, dict)]
    bracketed_source = bool(source_nodes) and all(
        str(node.get("hierarchy_kind") or "").strip().lower() == "bracketed_node"
        for node in source_nodes
    )
    explicit_branch_list = bracketed_source and any(
        node.get("transitions") for node in source_nodes
    ) and all(
        all(
            isinstance(edge, dict)
            and str(edge.get("source") or "") == "sop_explicit_branch_list"
            for edge in (node.get("transitions") or [])
        )
        for node in source_nodes
    )
    parse_meta = dict(parse_diagnostics or {})
    semantic_diagnostics: List[Dict[str, Any]] = []
    if (
        source_mode == "hierarchy"
        and source_nodes
        and not explicit_branch_list
    ):
        from .sop_hierarchy_semantics import annotate_hierarchy_semantics

        source_nodes, semantic_diagnostics = annotate_hierarchy_semantics(source_nodes)
    for residual in parse_meta.get("residual_markers") or []:
        if not isinstance(residual, dict):
            continue
        semantic_diagnostics.append(
            {
                "code": "PARSE_MARKER_RESIDUAL",
                "severity": "blocker",
                "node_id": "",
                "section_path": "",
                "evidence": str(residual.get("context") or residual.get("marker") or "")[:260],
                "source_line": residual.get("source_line"),
            }
        )
    if parse_meta.get("truncated"):
        semantic_diagnostics.append(
            {
                "code": "PARSE_NODE_LIMIT_TRUNCATED",
                "severity": "blocker",
                "node_id": "",
                "section_path": "",
                "evidence": "formatted SOP exceeded deterministic hierarchy node limit",
            }
        )
    requirements: List[Dict[str, Any]] = []
    signatures: set[Tuple[str, ...]] = set()
    counters: Dict[str, int] = {}

    def add(req_type: str, signature: Tuple[str, ...], payload: Dict[str, Any]) -> None:
        key = (req_type, *signature)
        if key in signatures:
            return
        signatures.add(key)
        counters[req_type] = counters.get(req_type, 0) + 1
        requirements.append(
            {
                "requirement_id": f"{req_type}_{counters[req_type]:04d}",
                "type": req_type,
                **payload,
            }
        )

    # Rules excluded from the Journey candidate set remain first-class source
    # contracts so Step3 can route them into global/journey guidelines.
    from .sop_clause_roles import expand_constraint_guidelines

    for excluded in parse_meta.get("excluded_constraint_nodes") or []:
        if not isinstance(excluded, dict):
            continue
        text = str(excluded.get("text") or "").strip()
        if not text:
            continue
        for rule in expand_constraint_guidelines(text):
            rule_text = str(rule.get("text") or "").strip()
            role = str(rule.get("role") or "GLOBAL_GUIDELINE").strip()
            if not rule_text:
                continue
            add(
                "guideline",
                (_compact(rule_text), role),
                {
                    "text": rule_text,
                    "guideline_scope": (
                        "journey" if role == "JOURNEY_CONSTRAINT" else "global"
                    ),
                    "source_ref": {
                        "line_start": 0,
                        "line_end": 0,
                        "quote": rule_text[:300],
                    },
                    "confidence": "high",
                    "enforcement": "block",
                    "extractor": "clause_role_ir_v1",
                },
            )

    inline_flow_ir = parse_meta.get("inline_flow_ir")
    if isinstance(inline_flow_ir, dict):
        source_unit_node_ids: Dict[str, str] = {}
        for node in source_nodes:
            if not isinstance(node, dict):
                continue
            node_id = str(node.get("node_id") or "").strip()
            for source_unit_id in node.get("source_unit_ids") or []:
                key = str(source_unit_id or "").strip()
                if key and node_id:
                    source_unit_node_ids[key] = node_id
        for unit in inline_flow_ir.get("units") or []:
            if not isinstance(unit, dict):
                continue
            source_unit_id = str(unit.get("source_unit_id") or "").strip()
            if not source_unit_id:
                continue
            add(
                "source_unit",
                (source_unit_id,),
                {
                    "source_unit_id": source_unit_id,
                    "expected_node_id": source_unit_node_ids.get(source_unit_id, ""),
                    "label": str(unit.get("label") or ""),
                    "control_type": str(unit.get("control_type") or ""),
                    "runtime_action": str(unit.get("runtime_action") or ""),
                    "runtime_directive": str(unit.get("runtime_directive") or ""),
                    "business_outcome": str(unit.get("business_outcome") or ""),
                    "source_ref": {
                        **dict(unit.get("source_span") or {}),
                        "quote": str(unit.get("source_text") or "")[:300],
                    },
                    "confidence": "high",
                    "enforcement": "block",
                    "extractor": "inline_flow_syntax_v1",
                },
            )
        for edge in inline_flow_ir.get("explicit_edges") or []:
            if not isinstance(edge, dict):
                continue
            from_unit = str(edge.get("from_source_unit_id") or "").strip()
            to_unit = str(edge.get("to_source_unit_id") or "").strip()
            condition = str(edge.get("condition") or "").strip()
            if not from_unit or not to_unit or not condition:
                continue
            add(
                "inline_edge",
                (from_unit, to_unit, _compact(condition)),
                {
                    "from_source_unit_id": from_unit,
                    "to_source_unit_id": to_unit,
                    "from_node_id": source_unit_node_ids.get(from_unit, ""),
                    "expected_target_node_id": source_unit_node_ids.get(to_unit, ""),
                    "condition": condition,
                    "source_ref": {"quote": str(edge.get("evidence") or "")[:300]},
                    "confidence": "high",
                    "enforcement": "block",
                    "extractor": "inline_flow_syntax_v1",
                },
            )
        return {
            "version": "1.2",
            "source_sha256": source_sha256(source),
            "source_mode": "flat",
            "source_structure": "inline_flow",
            "extractor": "inline_flow_source_contract_v1",
            "nodes": source_nodes,
            "requirements": requirements,
            "semantic_diagnostics": semantic_diagnostics,
            "metrics": {
                "source_unit_count": int(inline_flow_ir.get("source_unit_count") or 0),
                "explicit_edge_count": len(inline_flow_ir.get("explicit_edges") or []),
                "requirements": len(requirements),
            },
        }

    # A strict flat sequence is evidence in its own right: adjacent clauses are
    # consecutive business steps, not parallel conditional outcomes.
    if source_mode != "hierarchy" and not bracketed_source and bool(parse_meta.get("flat_sequence_eligible")):
        from .sop_clause_roles import flat_sequence_pairs

        sequence_pairs = flat_sequence_pairs(source_nodes)
        if sequence_pairs:
            from .journey_exit_polarity import is_outcome_pair

            for current, following in sequence_pairs:
                from_id = str(current.get("node_id") or "").strip()
                to_id = str(following.get("node_id") or "").strip()
                from_ref = str(current.get("node_name") or "").strip()
                to_ref = str(following.get("node_name") or "").strip()
                if not from_id or not to_id or not from_ref or not to_ref:
                    continue
                if is_outcome_pair(from_ref, to_ref):
                    continue
                condition = f"已完成「{from_ref}」并进入「{to_ref}」"
                add(
                    "sequence",
                    (from_id, to_id, _compact(from_ref), _compact(to_ref)),
                    {
                        "from_node_id": from_id,
                        "from_ref": from_ref,
                        "condition": condition,
                        "expected_target_node_id": to_id,
                        "expected_target_ref": to_ref,
                        "expected_terminal_class": _terminal_class(to_ref),
                        "source_ref": {
                            "line_start": 0,
                            "line_end": 0,
                            "quote": f"{from_ref}；{to_ref}"[:300],
                        },
                        "confidence": "high",
                        "enforcement": "block",
                        "extractor": "flat_clause_sequence_v1",
                    },
                )
            # Step7 adds a synthetic safe end for short backbones. Make that
            # final hop contractual as well, otherwise the end state is an
            # unreachable fifth state for a four-step sequence.
            sequence_nodes = [sequence_pairs[0][0], *[pair[1] for pair in sequence_pairs]]
            if 1 < len(sequence_nodes) < 5:
                final_node = sequence_nodes[-1]
                final_id = str(final_node.get("node_id") or "").strip()
                final_ref = str(final_node.get("node_name") or "").strip()
                if final_id and final_ref and _terminal_class(final_ref) != "end":
                    add(
                        "sequence",
                        (final_id, "terminal:end", _compact(final_ref)),
                        {
                            "from_node_id": final_id,
                            "from_ref": final_ref,
                            "condition": f"已完成「{final_ref}」并完成服务闭环",
                            "expected_target_node_id": "",
                            "expected_target_ref": "结束",
                            "expected_terminal_class": "end",
                            "source_ref": {
                                "line_start": 0,
                                "line_end": 0,
                                "quote": final_ref[:300],
                            },
                            "confidence": "high",
                            "enforcement": "block",
                            "extractor": "flat_clause_sequence_terminal_v1",
                        },
                    )

    source_lines = _procedure_source_lines(source)
    local_script_lines: Dict[int, Tuple[re.Match[str], Dict[str, Any]]] = {}
    if source_mode != "hierarchy":
        for line_number, line in source_lines:
            match = _LOCAL_SCRIPT_BRANCH_RE.fullmatch(line)
            owner = _numbered_section_owner(source, line_number, source_nodes) if match else {}
            if match and owner:
                local_script_lines[line_number] = (match, owner)
    for line_number, line in source_lines:
        local_script = local_script_lines.get(line_number)
        node = local_script[1] if local_script else _best_source_node(line, source_nodes)
        node_id = str(node.get("node_id") or "").strip()
        node_name = str(node.get("node_name") or node.get("title") or "").strip()
        source_ref = _source_ref(line_number, line)

        if local_script:
            condition = local_script[0].group("condition").strip()
            script = local_script[0].group("script").strip()
            add(
                "fixed_script",
                (_compact(script), node_id, _compact(condition)),
                {
                    "text": script,
                    "condition": condition,
                    "expected_scope": node_id,
                    "source_ref": source_ref,
                    "fidelity_mode": "semantic",
                    "confidence": "high",
                    "enforcement": "block",
                    "extractor": "numbered_local_script_v1",
                },
            )

        for fact in extract_literal_facts(line):
            add(
                "fact",
                (fact["key"],),
                {
                    "literal": fact["raw"],
                    "normalized_value": fact["value"],
                    "unit": fact["unit"],
                    "fact_key": fact["key"],
                    "expected_scope": node_id or node_name,
                    "source_ref": source_ref,
                    "confidence": fact.get("confidence") or "high",
                    "enforcement": "block" if fact.get("confidence") != "medium" else "advisory",
                },
            )

        # Formatted SOPs are split into atomic source nodes; their semantic IR
        # below scopes each script correctly, including inline numbered nodes.
        if source_mode != "hierarchy":
            for quote_match in _QUOTE_RE.finditer(line):
                script = next((group for group in quote_match.groups() if group), "").strip()
                has_context, exact = _quote_has_local_script_context(
                    line, quote_match.start(), quote_match.end()
                )
                if not has_context:
                    continue
                if not script or _BRANCH_ACTION_RE.search(line[: quote_match.start()]) and re.search(r"节点|环节", line[quote_match.end() :]):
                    continue
                add(
                    "fixed_script",
                    (_compact(script), node_id or node_name),
                    {
                        "text": script,
                        "fidelity_mode": "exact" if exact else "semantic",
                        "expected_scope": node_id or node_name,
                        "source_ref": source_ref,
                        "confidence": "high" if exact else "medium",
                        "enforcement": "block" if exact else "advisory",
                    },
                )

        if (
            source_mode == "hierarchy"
            and _OBLIGATION_RE.search(line)
            and not _source_completion_owns_line(line, source_nodes)
        ):
            actions = list(dict.fromkeys(_ACTION_RE.findall(line)))
            hard = bool(re.search(r"(必须|务必|应当)", line))
            if not hard:
                actions = []
            for action in actions[:4]:
                add(
                    "required_action",
                    (action, node_id or node_name),
                    {
                        "action": action,
                        "expected_scope": node_id or node_name,
                        "source_ref": source_ref,
                        "confidence": "high" if hard else "medium",
                        "enforcement": "block" if hard else "advisory",
                    },
                )

    # Flat-only: split Procedure into clauses, then extract 若…则… branch contracts.
    # Hierarchy keeps node-IR contracts below and must not gain a second regex layer.
    if source_mode != "hierarchy" and not bracketed_source:
        action_re = _branch_action_pattern(source_mode)
        for line_number, line in _flat_source_clauses(source):
            if line_number in local_script_lines:
                continue
            from .sop_clause_roles import classify_sop_clause

            clause_role = classify_sop_clause(line)
            if (
                clause_role.get("confidence") == "high"
                and clause_role.get("role")
                in {"GLOBAL_GUIDELINE", "JOURNEY_CONSTRAINT"}
            ):
                # Already represented as a guideline contract. Do not also
                # bind its verbs to an arbitrary Journey state as actions.
                continue
            node = _best_source_node(line, source_nodes)
            node_id = str(node.get("node_id") or "").strip()
            node_name = str(node.get("node_name") or node.get("title") or "").strip()
            source_ref = _source_ref(line_number, line)
            if _OBLIGATION_RE.search(line):
                hard = bool(re.search(r"(必须|务必|应当|禁止|不得)", line))
                for action in dict.fromkeys(_ACTION_RE.findall(line)):
                    add(
                        "required_action",
                        (_compact(action), node_id or node_name, _compact(line)),
                        {
                            "action": action,
                            "expected_scope": node_id or node_name,
                            "source_ref": source_ref,
                            "confidence": "high" if hard else "medium",
                            "enforcement": "block" if hard else "advisory",
                        },
                    )
            for branch_match in _find_branch_matches(line, source_mode=source_mode):
                if _is_summary_embedded_branch(line, branch_match.start()):
                    continue
                condition = branch_match.group("condition").strip(" ，,：:")
                action = branch_match.group("action").strip(" ，,：:")
                if condition in {"是", "否", "不是", "否则"}:
                    prefix = line[: branch_match.start()]
                    subject_match = re.search(
                        r"(?:判断|确认|核验)[^。；;：:]{0,40}?是否(?:为|属于)?"
                        r"(?P<subject>[^，,。；;：:]{2,36})\s*$",
                        prefix,
                    )
                    if subject_match:
                        subject = subject_match.group("subject").strip()
                        condition = (
                            f"属于{subject}"
                            if condition == "是"
                            else f"不属于{subject}"
                        )
                if not condition or not action_re.search(action):
                    continue
                if _has_ambiguous_terminal_alternatives(action):
                    semantic_diagnostics.append(
                        {
                            "code": "COMPOUND_BRANCH_TARGET_UNRESOLVED",
                            "severity": "advisory",
                            "source_line": line_number,
                            "evidence": line[:300],
                        }
                    )
                    continue
                target_ref, terminal_class = _target_from_action(action)
                target_node_id = _unique_terminal_target_id(
                    source_nodes,
                    terminal_class,
                    from_node_id=node_id,
                )
                if not target_node_id and target_ref:
                    target_node_id = _unique_named_target_id(
                        source_nodes,
                        target_ref,
                        from_node_id=node_id,
                    )
                resolved_target_ref = target_ref
                if target_node_id:
                    target_node = next(
                        (
                            candidate
                            for candidate in source_nodes
                            if str(candidate.get("node_id") or "").strip()
                            == target_node_id
                        ),
                        {},
                    )
                    resolved_target_ref = str(
                        target_node.get("node_name")
                        or target_node.get("title")
                        or target_ref
                    ).strip()
                add(
                    "branch",
                    (
                        _compact(condition),
                        node_id,
                        target_node_id,
                        _compact(resolved_target_ref),
                        terminal_class,
                    ),
                    {
                        "from_node_id": node_id,
                        "from_ref": node_name or "",
                        "condition": condition,
                        "expected_target_node_id": target_node_id,
                        "expected_target_ref": resolved_target_ref,
                        "expected_terminal_class": terminal_class,
                        "mixed_completion_choice": _is_handoff_or_link_choice(action),
                        "source_ref": source_ref,
                        "confidence": "high",
                        "enforcement": "block",
                        "extractor": "flat_conditional_v1",
                    },
                )

        # Confirmed sopMarkdown can contain explicit postfix outcomes that are
        # more precise than the original prose. Preserve close/handoff routes
        # as source evidence instead of serializing terminal actions into the
        # main path.
        for source_node in source_nodes:
            from_id = str(source_node.get("node_id") or "").strip()
            from_ref = str(source_node.get("node_name") or "").strip()
            if not from_id or not from_ref or _terminal_class(from_ref) == "handoff":
                continue
            blob = str(
                source_node.get("node_key_info")
                or source_node.get("instruction")
                or ""
            ).strip()
            for clause in re.split(r"[。；;]+", blob):
                match = re.search(
                    r"(?P<condition>客户[^。；;]{2,80}?)(?:时|则)"
                    r"(?P<action>[^。；;]{1,80})",
                    clause,
                )
                if not match:
                    continue
                action = match.group("action").strip()
                mixed_completion_choice = _is_handoff_or_link_choice(action)
                terminal_class = "end" if mixed_completion_choice else _terminal_class(action)
                if terminal_class not in {"end", "handoff"}:
                    continue
                condition = match.group("condition").strip(" ，,：:")
                target_id = _unique_terminal_target_id(
                    source_nodes,
                    terminal_class,
                    from_node_id=from_id,
                )
                if terminal_class == "handoff" and not target_id:
                    continue
                target_node = next(
                    (
                        node
                        for node in source_nodes
                        if str(node.get("node_id") or "").strip() == target_id
                    ),
                    {},
                )
                target_ref = str(
                    target_node.get("node_name")
                    or ("人工处理" if terminal_class == "handoff" else "结束")
                ).strip()
                add(
                    "branch",
                    (
                        _compact(condition),
                        from_id,
                        target_id,
                        _compact(target_ref),
                        terminal_class,
                    ),
                    {
                        "from_node_id": from_id,
                        "from_ref": from_ref,
                        "condition": condition,
                        "expected_target_node_id": target_id,
                        "expected_target_ref": target_ref,
                        "expected_terminal_class": terminal_class,
                        "mixed_completion_choice": mixed_completion_choice,
                        "source_ref": {
                            "line_start": 0,
                            "line_end": 0,
                            "quote": clause.strip()[:300],
                        },
                        "confidence": "high",
                        "enforcement": "block",
                        "extractor": "flat_node_postfix_terminal_v1",
                    },
                )

        # Narrative flat SOPs often express branches as prose labels rather than
        # 若/如果 clauses. Reuse the source-driven stage compiler so Gate and the
        # skeleton planner are grounded by the same entry conditions.
        structured_node_markdown = "- node_id:" in source and "## " in source
        if not structured_node_markdown:
            try:
                from .sop_flat_stage_compiler import compile_flat_procedure_stages

                procedure_text = "；".join(
                    line for _, line in _procedure_source_lines(source)
                )
                compiled_stages = compile_flat_procedure_stages(procedure_text)
                classify_ref = next(
                    (
                        str(item.get("node_name") or "").strip()
                        for item in compiled_stages
                        if str(item.get("semantic_role") or "") == "classification"
                        and str(item.get("node_name") or "").strip()
                    ),
                    "",
                )
                for stage in compiled_stages:
                    condition = str(stage.get("entry_condition") or "").strip()
                    target_ref = str(stage.get("node_name") or "").strip()
                    if not condition or not target_ref:
                        continue
                    role = str(stage.get("semantic_role") or "")
                    parent_name = str(stage.get("parent_name") or "").strip()
                    from_ref = parent_name
                    if not from_ref and role == "business_branch":
                        from_ref = classify_ref
                    terminal_class = str(stage.get("terminal_class") or "").strip()
                    target_node_id = _unique_terminal_target_id(
                        source_nodes,
                        terminal_class,
                    )
                    add(
                        "branch",
                        (
                            _compact(condition),
                            "",
                            _compact(from_ref),
                            _compact(target_ref),
                            terminal_class,
                        ),
                        {
                            "from_node_id": "",
                            "from_ref": from_ref,
                            "condition": condition,
                            "expected_target_node_id": target_node_id,
                            "expected_target_ref": target_ref,
                            "expected_terminal_class": terminal_class,
                            "source_ref": {
                                "line_start": 1,
                                "line_end": 1,
                                "quote": str(stage.get("body") or "")[:300],
                            },
                            "confidence": "high",
                            "enforcement": "block",
                            "extractor": "flat_stage_source_v2",
                        },
                    )
            except Exception:
                # Manifest construction must remain available even if the optional
                # flat planner cannot compile a weak prose input.
                pass

    if bracketed_source:
        by_id = {
            str(node.get("node_id") or "").strip(): node for node in source_nodes
        }
        for node in source_nodes:
            source_id = str(node.get("node_id") or "").strip()
            for edge in node.get("transitions") or []:
                if not isinstance(edge, dict) or str(edge.get("source") or "") not in {
                    "sop_explicit_prose_route", "sop_explicit_branch_list"
                }:
                    continue
                target_id = str(edge.get("target_state_id") or "").strip()
                condition = str(edge.get("condition") or "").strip()
                target = by_id.get(target_id) or {}
                evidence = str(edge.get("evidence") or "").strip()
                if not source_id or not target or not condition or not evidence:
                    continue
                add(
                    "branch",
                    (_compact(condition), source_id, target_id),
                    {
                        "from_node_id": source_id,
                        "from_ref": str(node.get("node_name") or ""),
                        "condition": condition,
                        "expected_target_node_id": target_id,
                        "expected_target_ref": str(target.get("node_name") or ""),
                        "expected_terminal_class": _hierarchy_target_terminal_class(target),
                        "source_ref": _source_ref(
                            int(node.get("source_line_start") or 0), evidence
                        ),
                        "confidence": "high",
                        "enforcement": "block",
                        "extractor": "bracketed_explicit_route_v1",
                    },
                )

    if source_mode == "hierarchy":
        nodes_by_id = {
            str(node.get("node_id") or ""): node
            for node in source_nodes
            if str(node.get("node_id") or "")
        }
        existing_hierarchy_targets = {
            (
                str(req.get("from_node_id") or ""),
                str(req.get("expected_target_node_id") or ""),
            )
            for req in requirements
            if req.get("type") == "branch" and req.get("enforcement") == "block"
        }
        child_ids_by_parent: Dict[str, List[str]] = {}
        for child in source_nodes:
            child_id = str(child.get("node_id") or "").strip()
            parent_id = str(child.get("parent_node_id") or "").strip()
            if child_id and parent_id:
                child_ids_by_parent.setdefault(parent_id, []).append(child_id)
        for node in source_nodes:
            node_id = str(node.get("node_id") or "").strip()
            parent_id = str(node.get("parent_node_id") or "").strip()
            if not node_id or not parent_id:
                continue
            parent = nodes_by_id.get(parent_id) or {}
            expected_from_id = parent_id
            expected_from_ref = str(parent.get("node_name") or "")
            if str(parent.get("child_relation") or "") == "sequence":
                siblings = child_ids_by_parent.get(parent_id) or []
                sibling_index = siblings.index(node_id) if node_id in siblings else -1
                if sibling_index > 0:
                    previous_id = siblings[sibling_index - 1]
                    # A child container fans in through its leaves; later stages
                    # are enforced by explicit references and connectivity.
                    if child_ids_by_parent.get(previous_id):
                        continue
                    expected_from_id = previous_id
                    expected_from_ref = str((nodes_by_id.get(previous_id) or {}).get("node_name") or "")
                    from .journey_exit_polarity import is_outcome_pair

                    if is_outcome_pair(
                        expected_from_ref,
                        str(node.get("node_name") or ""),
                    ):
                        continue
            if (expected_from_id, node_id) in existing_hierarchy_targets:
                continue
            blob = str(node.get("node_key_info") or node.get("node_name") or "").strip()
            if not blob:
                continue
            conditional_match = re.match(
                r"^(?:若|如果|如|当)\s*(?P<condition>[^，,。；;：:]{1,90})",
                blob,
            )
            if conditional_match:
                condition = conditional_match.group("condition").strip()
            else:
                condition = re.split(r"[，,。；;：:]", blob, maxsplit=1)[0].strip()
            observable_lead = bool(
                re.match(
                    r"^(?:客户|用户|商家|商户|接听人|系统|页面|查询结果|"
                    r"已|未|不存在|存在|只有|同时存在|成功|失败|拒绝|同意|"
                    r"否认|肯定|否定).{1,90}$",
                    condition,
                )
            )
            if not condition or (not conditional_match and not observable_lead):
                continue
            line_number, quote = next(
                (
                    (line_no, line)
                    for line_no, line in source_lines
                    if _compact(line) in _compact(blob) or _compact(blob) in _compact(line)
                ),
                (0, blob[:300]),
            )
            explicit = bool(conditional_match or observable_lead)
            terminal_class = _hierarchy_target_terminal_class(node)
            add(
                "branch",
                (_compact(condition), expected_from_id, node_id, _compact(str(node.get("node_name") or "")), terminal_class),
                {
                    "from_node_id": expected_from_id,
                    "from_ref": expected_from_ref,
                    "condition": condition,
                    "expected_target_node_id": node_id,
                    "expected_target_ref": str(node.get("node_name") or ""),
                    "expected_terminal_class": terminal_class,
                    "source_ref": _source_ref(line_number, quote),
                    "confidence": "high" if explicit else "medium",
                    "enforcement": "block" if explicit else "advisory",
                    "extractor": "hierarchy_parent_child_v1",
                },
            )

        nodes_by_section = {
            str(node.get("section_path") or "").strip(): node
            for node in source_nodes
            if str(node.get("section_path") or "").strip()
        }
        for node in source_nodes:
            node_id = str(node.get("node_id") or "").strip()
            node_name = str(node.get("node_name") or "").strip()
            line_number = int(node.get("source_line_start") or 0)
            quote = str(node.get("source_body") or node.get("node_key_info") or "").strip()
            source_ref = _source_ref(line_number, quote)

            for script in node.get("fixed_scripts") or []:
                script_text = str(script or "").strip()
                if not script_text:
                    continue
                add(
                    "fixed_script",
                    (_compact(script_text), node_id or node_name),
                    {
                        "text": script_text,
                        "fidelity_mode": "semantic",
                        "expected_scope": node_id or node_name,
                        "source_ref": source_ref,
                        "confidence": "medium",
                        "enforcement": "advisory",
                        "extractor": "hierarchy_semantic_ir_v1",
                    },
                )

            for edge in node.get("reference_edges") or []:
                if not isinstance(edge, dict):
                    continue
                target_section = str(edge.get("target_section_path") or "").strip()
                target_node = nodes_by_section.get(target_section) or {}
                target_id = str(target_node.get("node_id") or "").strip()
                condition = str(edge.get("condition") or "").strip()
                if not node_id or not target_id or not condition:
                    continue
                add(
                    "branch",
                    (_compact(condition), node_id, target_id, target_section, ""),
                    {
                        "from_node_id": node_id,
                        "from_ref": node_name,
                        "condition": condition,
                        "expected_target_node_id": target_id,
                        "expected_target_ref": str(target_node.get("node_name") or target_section),
                        "expected_terminal_class": "",
                        "source_ref": source_ref,
                        "confidence": "high",
                        "enforcement": "block",
                        "extractor": "hierarchy_semantic_reference_v1",
                    },
                )

            for terminal in node.get("terminal_branches") or []:
                if not isinstance(terminal, dict):
                    continue
                condition = str(terminal.get("condition") or "").strip()
                terminal_class = str(terminal.get("terminal_class") or "").strip()
                if not node_id or not condition or not terminal_class:
                    continue
                add(
                    "branch",
                    (_compact(condition), node_id, "", terminal_class, terminal_class),
                    {
                        "from_node_id": node_id,
                        "from_ref": node_name,
                        "condition": condition,
                        "expected_target_node_id": "",
                        "expected_target_ref": "人工处理" if terminal_class == "handoff" else "结束",
                        "expected_terminal_class": terminal_class,
                        "source_ref": source_ref,
                        "confidence": "high",
                        "enforcement": "block",
                        "extractor": "hierarchy_terminal_branch_v1",
                    },
                )

    return {
        "version": "1.1",
        "source_sha256": source_sha256(source),
        "source_mode": "hierarchy" if source_mode == "hierarchy" else "flat",
        "extractor": "deterministic_p0_semantic_v1",
        "nodes": [
            {
                key: node.get(key)
                for key in (
                    "node_id",
                    "node_name",
                    "node_key_info",
                    "parent_node_id",
                    "section_path",
                    "level",
                    "semantic_role",
                    "reference_section_paths",
                )
                if node.get(key) not in (None, "")
            }
            for node in source_nodes
        ],
        "requirements": requirements,
        "semantic_diagnostics": semantic_diagnostics,
        "parse_diagnostics": parse_meta,
        "metrics": {
            "requirements": len(requirements),
            "by_type": {key: counters[key] for key in sorted(counters)},
        },
    }


async def extract_requirement_candidates_via_llm(
    source_text: str,
    *,
    agent: Any,
    context: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    """Extract Flat-SOP semantic candidates; returned items are not trusted yet."""
    if agent is None or not normalize_source_text(source_text):
        return []
    prompt = render_mining_prompt(
        "journey/flat_requirement_candidates_prompt.txt",
        source_text=normalize_source_text(source_text)[:10000],
    )
    try:
        raw = await agent.call_llm(prompt, context=context or {})
        data = repair_json(str(raw or ""), return_objects=True)
    except Exception:
        return []
    items = data.get("requirements") if isinstance(data, dict) else data
    return [item for item in (items or []) if isinstance(item, dict)] if isinstance(items, list) else []


def merge_llm_requirement_candidates(
    manifest: Dict[str, Any],
    source_text: str,
    candidates: Sequence[Dict[str, Any]],
    *,
    clarification_answers: bool = False,
) -> Dict[str, Any]:
    """Merge only source-verifiable LLM candidates into a deterministic manifest."""
    result = json.loads(json.dumps(manifest, ensure_ascii=False))
    requirements = [item for item in (result.get("requirements") or []) if isinstance(item, dict)]
    source = normalize_source_text(source_text)
    source_mode = str(result.get("source_mode") or "flat")
    nodes = [node for node in (result.get("nodes") or []) if isinstance(node, dict)]
    existing = {
        (
            str(item.get("type") or ""),
            _compact(str((item.get("source_ref") or {}).get("quote") or "")),
            _compact(str(item.get("condition") or item.get("text") or item.get("action") or "")),
        )
        for item in requirements
    }
    counters: Dict[str, int] = {}
    for item in requirements:
        req_type = str(item.get("type") or "")
        counters[req_type] = max(counters.get(req_type, 0), _id_suffix(item.get("requirement_id")))

    accepted = 0
    advisory = 0
    for candidate in candidates:
        req_type = str(candidate.get("type") or "").strip()
        quote = str(candidate.get("source_quote") or "").strip()
        if req_type not in {"branch", "fixed_script", "required_action", "terminal_rule"}:
            continue
        if len(quote) < 4 or quote not in source:
            continue
        line_number = source[: source.index(quote)].count("\n") + 1
        node = _best_source_node(quote, nodes)
        node_id = str(node.get("node_id") or "").strip()
        node_name = str(node.get("node_name") or "").strip()
        source_ref = _source_ref(line_number, quote)
        payload: Dict[str, Any]
        signature_text = ""

        if req_type in {"branch", "terminal_rule"}:
            condition = str(candidate.get("condition") or "").strip()
            target_ref = str(candidate.get("target_ref") or "").strip()
            terminal_class = str(candidate.get("terminal_class") or "").strip()
            quote_action = re.split(r"(?:→|->)", quote, maxsplit=1)[-1].strip()
            mixed_completion_choice = _is_handoff_or_link_choice(quote_action)
            if mixed_completion_choice:
                terminal_class = "end"
            elif terminal_class not in {"handoff", "appointment", "reject", "end"}:
                terminal_class = _terminal_class(target_ref or quote)
            resolved_target_id = (
                _unique_named_target_id(
                    nodes,
                    target_ref,
                    from_node_id=node_id,
                )
                if target_ref and not terminal_class
                else ""
            )
            # A completion signal such as "显示成功" is an in-state
            # completion criterion unless it names an existing stage or an
            # explicit terminal outcome. Do not promote it into a graph edge.
            if not terminal_class and not resolved_target_id:
                continue
            condition_verified = bool(condition and _compact(condition) in _compact(quote))
            target_verified = bool(
                (target_ref and _compact(target_ref) in _compact(quote))
                or (terminal_class and _terminal_class(quote) == terminal_class)
            )
            if not condition or not (target_ref or terminal_class):
                continue
            parent_id = str(node.get("parent_node_id") or "").strip()
            if clarification_answers and not terminal_class and not resolved_target_id:
                continue
            if clarification_answers:
                from_node_id = node_id
                expected_target_id = resolved_target_id
                expected_target_ref = target_ref
            else:
                from_node_id = parent_id if source_mode == "hierarchy" and parent_id else ""
                expected_target_id = (
                    node_id if source_mode == "hierarchy" and parent_id else resolved_target_id
                )
                expected_target_ref = (
                    node_name if source_mode == "hierarchy" and parent_id else target_ref
                )
            payload = {
                "type": "branch",
                "from_node_id": from_node_id,
                "from_ref": "",
                "condition": condition,
                "expected_target_node_id": expected_target_id,
                "expected_target_ref": expected_target_ref,
                "expected_terminal_class": terminal_class,
                "mixed_completion_choice": mixed_completion_choice,
                "source_ref": source_ref,
                "confidence": "high" if condition_verified and target_verified else "medium",
                "enforcement": (
                    "block"
                    if condition_verified and target_verified
                    and (not clarification_answers or bool(from_node_id))
                    else "advisory"
                ),
                "extractor": "llm_candidate_verified_v1",
            }
            signature_text = condition
        elif req_type == "fixed_script":
            script = str(candidate.get("text") or "").strip()
            if not script or _compact(script) not in _compact(quote):
                continue
            exact = str(candidate.get("fidelity_mode") or "") == "exact" and bool(_EXACT_SCRIPT_RE.search(quote))
            payload = {
                "type": "fixed_script",
                "text": script,
                "fidelity_mode": "exact" if exact else "semantic",
                "expected_scope": node_id or node_name,
                "source_ref": source_ref,
                "confidence": "high" if exact else "medium",
                "enforcement": "block" if exact else "advisory",
                "extractor": "llm_candidate_verified_v1",
            }
            signature_text = script
        else:
            action = str(candidate.get("action") or "").strip()
            if not action or _compact(action) not in _compact(quote):
                continue
            hard = bool(re.search(r"(必须|务必|应当)", quote))
            payload = {
                "type": "required_action",
                "action": action,
                "expected_scope": node_id or node_name,
                "source_ref": source_ref,
                "confidence": "high" if hard else "medium",
                "enforcement": "block" if hard else "advisory",
                "extractor": "llm_candidate_verified_v1",
            }
            signature_text = action

        final_type = str(payload["type"])
        signature = (final_type, _compact(quote), _compact(signature_text))
        if signature in existing:
            continue
        existing.add(signature)
        counters[final_type] = counters.get(final_type, 0) + 1
        payload["requirement_id"] = f"{final_type}_{counters[final_type]:04d}"
        requirements.append(payload)
        accepted += 1
        advisory += int(payload.get("enforcement") != "block")

    result["requirements"] = requirements
    by_type: Dict[str, int] = {}
    for item in requirements:
        key = str(item.get("type") or "unknown")
        by_type[key] = by_type.get(key, 0) + 1
    result["metrics"] = {
        "requirements": len(requirements),
        "by_type": {key: by_type[key] for key in sorted(by_type)},
        "llm_candidates_received": len(candidates),
        "llm_candidates_accepted": accepted,
        "llm_candidates_advisory": advisory,
    }
    return result


def _id_suffix(value: Any) -> int:
    match = re.search(r"(\d+)$", str(value or ""))
    return int(match.group(1)) if match else 0


def write_requirement_manifest(path: Path, manifest: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def load_requirement_manifest(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def validate_manifest_integrity(manifest: Dict[str, Any], source_text: str) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    actual_hash = source_sha256(source_text)
    expected_hash = str(manifest.get("source_sha256") or "")
    if not expected_hash:
        issues.append(_issue("SOURCE_HASH_MISSING", expected="source_sha256", actual="missing"))
    elif expected_hash != actual_hash:
        issues.append(_issue("SOURCE_HASH_MISMATCH", expected=expected_hash, actual=actual_hash))
    if not isinstance(manifest.get("requirements"), list):
        issues.append(_issue("SOURCE_MANIFEST_INVALID", expected="requirements array", actual=type(manifest.get("requirements")).__name__))
    return issues


def _issue(
    code: str,
    *,
    requirement: Dict[str, Any] | None = None,
    expected: str = "",
    actual: str = "",
    path: str = "",
) -> Dict[str, Any]:
    req = requirement or {}
    source_ref = req.get("source_ref") if isinstance(req.get("source_ref"), dict) else {}
    return {
        "code": code,
        "requirement_id": str(req.get("requirement_id") or ""),
        "source_ref": source_ref,
        "source_node_id": str(
            req.get("from_node_id") or req.get("expected_node_id") or ""
        ),
        "expected_target_id": str(req.get("expected_target_node_id") or ""),
        "expected_condition": str(req.get("condition") or ""),
        "evidence": str(source_ref.get("quote") or ""),
        "expected": expected,
        "actual": actual,
        "path": path,
    }


def format_contract_issue(issue: Dict[str, Any]) -> str:
    source_ref = issue.get("source_ref") if isinstance(issue.get("source_ref"), dict) else {}
    line = source_ref.get("line_start")
    quote = str(source_ref.get("quote") or "").replace("\n", " ")[:180]
    parts = [f"[{issue.get('code') or 'SOURCE_CONTRACT'}]"]
    if issue.get("requirement_id"):
        parts.append(f"requirement_id={issue['requirement_id']}")
    if line:
        parts.append(f"source=L{line}")
    if quote:
        parts.append(f"quote={quote!r}")
    if issue.get("path"):
        parts.append(f"path={issue['path']}")
    if issue.get("expected"):
        parts.append(f"expected={issue['expected']!r}")
    if issue.get("actual"):
        parts.append(f"actual={issue['actual']!r}")
    return " ".join(parts)


_DETERMINISTIC_REPAIR_CODES = frozenset(
    {
        "BRANCH_MISSING",
        "BRANCH_TARGET_MISMATCH",
        "BRANCH_CONDITION_WEAK_MATCH",
        "SEQUENCE_EDGE_MISSING",
    }
)


def contract_result_to_quality_defects(
    result: Dict[str, Any],
    *,
    owner: str = "generation",
) -> List[Dict[str, Any]]:
    """将来源契约结果转换为返工可直接消费的稳定结构。"""

    records: List[Dict[str, Any]] = []
    for bucket, severity in (("blockers", "error"), ("advisories", "advisory")):
        for raw in result.get(bucket) or []:
            if not isinstance(raw, dict):
                continue
            code = str(raw.get("code") or "SOURCE_CONTRACT")
            source_node_id = str(raw.get("source_node_id") or "")
            expected_target_id = str(raw.get("expected_target_id") or "")
            repairability = "manual"
            if code in _DETERMINISTIC_REPAIR_CODES:
                repairability = (
                    "deterministic"
                    if source_node_id and expected_target_id
                    else "llm_with_evidence"
                )
            records.append(
                {
                    "code": code,
                    "owner": owner,
                    "severity": severity,
                    "source_node_id": source_node_id,
                    "expected_target_id": expected_target_id,
                    "actual_target_id": "",
                    "expected_condition": str(raw.get("expected_condition") or ""),
                    "evidence": str(raw.get("evidence") or ""),
                    "requirement_id": str(raw.get("requirement_id") or ""),
                    "repairability": repairability,
                    "message": format_contract_issue(raw),
                }
            )
    return records


def _state_id(state: Dict[str, Any]) -> str:
    return str(state.get("state_id") or state.get("node_id") or "").strip()


def _state_text(state: Dict[str, Any]) -> str:
    return " ".join(
        str(state.get(key) or "")
        for key in ("state_name", "instruction", "description", "node_key_info", "exit_condition")
    )


def _state_identity_text(state: Dict[str, Any]) -> str:
    """返回节点自身职责文本，排除可能重复携带整份 SOP 的汇总字段。"""

    return " ".join(
        str(state.get(key) or "")
        for key in ("state_name", "node_name", "instruction")
    )


def _is_cross_language_pair(source_text: str, generated_text: str) -> bool:
    """Detect the common Chinese-source/English-output contract boundary."""
    source = str(source_text or "")
    generated = str(generated_text or "")
    han_count = len(re.findall(r"[\u4e00-\u9fff]", generated))
    latin_count = len(re.findall(r"[A-Za-z]", generated))
    return bool(
        re.search(r"[\u4e00-\u9fff]", source)
        and latin_count >= 20
        and latin_count >= max(1, han_count * 2)
    )


def _transition_target(transition: Dict[str, Any]) -> str:
    return str(transition.get("target_state_id") or transition.get("target") or transition.get("to") or "").strip()


def _stage_label_core(text: str) -> str:
    value = _compact(text)
    return re.sub(r"(?:节点|环节|阶段)$", "", value)


_DECISION_STAGE_RE = re.compile(r"(判断|是否已登录|是否登录|查询客户)")
_OUTCOME_STAGE_RE = re.compile(
    r"(成功|通过|失败|未通过|未登录|拒绝|不匹配|不完整|升级|转人工|结束|挂机|留痕)"
)


def _is_stage_label_condition(condition: str, source_state: Dict[str, Any] | None) -> bool:
    """True when a branch condition is just the source stage's own label or duty."""
    cond = _stage_label_core(condition)
    if not cond or not source_state:
        return False
    raw_name = str(source_state.get("state_name") or source_state.get("node_name") or "")
    name = _stage_label_core(raw_name)
    if name and (cond == name or cond in name or name in cond):
        return True
    if cond.endswith("节点") and bool(name) and (name in cond or cond in name):
        return True
    # 决策节点上的「若未登录」仍是出边，不能当成自身标签。
    if _DECISION_STAGE_RE.search(raw_name):
        return False
    blob = _compact(
        " ".join(
            (
                raw_name,
                str(source_state.get("instruction") or ""),
                str(source_state.get("node_key_info") or ""),
            )
        )
    )
    # 失败/未通过 等结果节点正文复述「若首次核验未通过」，那是本节点职责，不是还要再出一条边。
    if _OUTCOME_STAGE_RE.search(raw_name) and cond and cond in blob:
        return True
    return False


def _text_score(expected: str, actual: str) -> float:
    left = _compact(expected)
    right = _compact(actual)
    if not left or not right:
        return 0.0
    if left in right or right in left:
        return min(len(left), len(right)) / max(len(left), len(right)) + 0.45
    return containment(text_ngrams(expected), text_ngrams(actual))


def _polarity(text: str) -> str:
    value = str(text or "")
    if _NEGATIVE_RE.search(value):
        return "negative"
    if _POSITIVE_RE.search(value):
        return "positive"
    return "neutral"


def _condition_score(expected: str, actual: str) -> float:
    score = _text_score(expected, actual)
    ep = _polarity(expected)
    ap = _polarity(actual)
    if ep != "neutral" and ap != "neutral" and ep != ap:
        return 0.0
    return score


_LOW_SIGNAL_REQUIREMENT_CONDITION_RE = re.compile(
    r"^\s*(?:"
    r"\u672c(?:\u8282\u70b9|\u5206\u652f)\u5904\u7406\u5b8c\u6210|"
    r"\u5f53\u524d\u8282\u70b9\u76ee\u6807|"
    r"\u5f53\u524d\u5206\u652f.*\u5b8c\u6210|"
    r"current node is complete|branch is complete|action is complete"
    r")(?:[,\uff0c;；].*)?$",
    re.IGNORECASE,
)
_DEICTIC_BRANCH_CONDITION_RE = re.compile(r"^\s*(?:如果|若|如|当)(?:是|否|为真|为假)\s*$")
_ANSWER_ROUTING_REQUIREMENT_RE = re.compile(
    r"(?:根据|按照|按).{0,12}(?:回答|回复|反馈|选择|版本|类型|情况)|"
    r"(?:回答|回复|反馈|选择).{0,12}(?:进入|转入|路由|对应|不同)|"
    r"(?:based on|according to).{0,40}(?:answer|response|choice|selection)",
    re.IGNORECASE,
)


def _is_low_signal_requirement_condition(condition: str) -> bool:
    return bool(_LOW_SIGNAL_REQUIREMENT_CONDITION_RE.search(str(condition or "").strip()))


def _state_condition_basis_score(actual: str, state: Dict[str, Any]) -> float:
    scores: List[float] = []
    for key in ("state_name", "node_name", "title", "node_key_info", "instruction", "description"):
        value = str(state.get(key) or "").strip()
        if value:
            scores.append(_text_score(actual, value))
    return max(scores or [0.0])


def _low_signal_requirement_semantic_score(
    expected_condition: str,
    actual_condition: str,
    *,
    expected_target: Dict[str, Any],
    source_state: Dict[str, Any] | None,
) -> float:
    """Accept meaningful target/source labels replacing a source placeholder."""
    if not _is_low_signal_requirement_condition(expected_condition):
        return 0.0
    actual = str(actual_condition or "").strip()
    if not actual or _is_low_signal_requirement_condition(actual):
        return 0.0
    scores = [_state_condition_basis_score(actual, expected_target)]
    if source_state and _state_terminal_class(expected_target) in {"end", "handoff", "appointment", "reject"}:
        scores.append(_state_condition_basis_score(actual, source_state))
    return max(scores or [0.0])


def _target_specific_requirement_semantic_score(
    expected_condition: str,
    actual_condition: str,
    *,
    expected_target: Dict[str, Any],
) -> float:
    """Accept target-specific labels for source umbrella answer-routing clauses."""
    if not _ANSWER_ROUTING_REQUIREMENT_RE.search(str(expected_condition or "")):
        return 0.0
    actual = str(actual_condition or "").strip()
    if not actual or _is_low_signal_requirement_condition(actual):
        return 0.0
    score = _state_condition_basis_score(actual, expected_target)
    return max(score, 0.62) if score >= SOURCE_CONTRACT_MATCH_THRESHOLD else 0.0


def _covered_mixed_terminal_umbrella(
    expected_condition: str,
    source_quote: str,
    source_states: Sequence[Dict[str, Any]],
    states: Sequence[Dict[str, Any]],
) -> str:
    if not (
        "或" in expected_condition
        and _HANDOFF_CLASS_RE.search(source_quote)
        and _END_CLASS_RE.search(source_quote)
    ):
        return ""
    by_id = {_state_id(state): state for state in states}
    covered = []
    for source in source_states:
        terminal_edges = [
            (edge, by_id.get(_transition_target(edge)) or {})
            for edge in (source.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        terminal_edges = [
            (edge, target)
            for edge, target in terminal_edges
            if target.get("is_end_state") is True
            and _state_terminal_class(target) in {"handoff", "end"}
        ]
        if {_state_terminal_class(target) for _, target in terminal_edges} < {"handoff", "end"}:
            continue
        conditions = " ".join(str(edge.get("condition") or "") for edge, _ in terminal_edges)
        if _text_score(expected_condition, conditions) >= 0.65:
            covered.append(_state_id(source))
    return covered[0] if len(covered) == 1 else ""


def _branch_condition_score(expected: str, actual: str) -> float:
    """Match a small set of source-backed branch paraphrases deterministically."""
    expected_text = str(expected or "")
    actual_text = str(actual or "")
    # A shared subject must not make opposite existence branches equivalent.
    for negative, positive in ((expected_text, actual_text), (actual_text, expected_text)):
        negated = re.match(r"^\s*无(?P<subject>[\u4e00-\u9fff]{3,24})", negative)
        if negated and "有" + negated.group("subject") in positive:
            return 0.0
    score = _condition_score(expected, actual)
    if score >= SOURCE_CONTRACT_MATCH_THRESHOLD:
        return score

    overdue_re = re.compile(
        r"(?:超期|逾期|超过\s*\d+\s*(?:个)?(?:工作日|天|日)|超过.{0,10}(?:周期|时效|期限)|期限.{0,6}(?:超过|已过)|"
        r"期限超過|配送期間.{0,6}超過|overdue|past.{0,8}(?:deadline|delivery period))",
        re.IGNORECASE,
    )
    unresolved_re = re.compile(r"(?:未解决|无法解决|仍未解决|无效|失败)")
    resolved_re = re.compile(r"(?:已解决|解决成功|排查成功)")
    failure_cause = re.search(
        r"(?:因|由于|原因为)([^，,。；;]{2,40}?)(?:而|导致)?(?:付款|扣款|交易)?(?:失败|未成功)",
        expected_text,
    )
    cause_is_preserved = (
        not failure_cause
        or _text_score(failure_cause.group(1).rstrip("而"), actual_text)
        >= SOURCE_CONTRACT_MATCH_THRESHOLD
    )
    if (
        unresolved_re.search(expected_text)
        and unresolved_re.search(actual_text)
        and cause_is_preserved
        and not resolved_re.search(expected_text)
        and not resolved_re.search(actual_text)
        and (
            "未解决" not in expected_text
            or bool(re.search(r"(?:问题|自助|排查|处理)", actual_text))
            or bool(
                re.search(r"(?:重试|重新|再次)", expected_text)
                and re.search(r"(?:重试|重新|再次)", actual_text)
                and re.search(r"(?:仍|依旧|依然)", actual_text)
            )
        )
    ):
        return max(score, 0.72)
    actual_is_open_question = bool(
        re.search(r"(?:是否|核对|判断|確認).{0,8}(?:超过|超期|逾期|超過)", actual_text)
    ) and not bool(
        re.search(r"(?:已|确认|显示|判定).{0,6}(?:超过|超期|逾期|超過)", actual_text)
    )
    if (
        overdue_re.search(expected_text)
        and overdue_re.search(actual_text)
        and not actual_is_open_question
    ):
        return 0.72

    # Source prose often abbreviates "not received after N minutes" as
    # "N minutes not arrived". Preserve the duration and non-receipt signal
    # when matching it to an observable runtime condition.
    duration_re = re.compile(r"(\d+)\s*(分钟|小時|小时|工作日|天)", re.IGNORECASE)
    expected_duration = duration_re.search(expected_text)
    actual_duration = duration_re.search(actual_text)
    non_receipt_re = re.compile(r"(未到|未收到|没收到|尚未收到|未送达)")
    if (
        expected_duration
        and actual_duration
        and expected_duration.groups() == actual_duration.groups()
        and non_receipt_re.search(expected_text)
        and non_receipt_re.search(actual_text)
    ):
        return 0.72
    return score


def _resolve_state(
    states: Sequence[Dict[str, Any]],
    *,
    node_id: str = "",
    ref: str = "",
    source_mode: str = "flat",
) -> Dict[str, Any]:
    if node_id and source_mode == "hierarchy":
        exact = next((state for state in states if _state_id(state) == node_id), None)
        if exact is not None:
            return exact
    if not ref:
        return {}
    if node_id and source_mode != "hierarchy":
        exact = next((state for state in states if _state_id(state) == node_id), None)
        if exact is not None:
            state_name = str(
                exact.get("state_name") or exact.get("node_name") or ""
            )
            # A language rewrite preserves stable node IDs while intentionally
            # replacing all source-language lexical evidence.
            if _is_cross_language_pair(ref, _state_identity_text(exact)):
                return exact
            compatibility = max(
                _text_score(ref, state_name) * 1.25,
                _text_score(ref, _state_identity_text(exact)),
            )
            # Runtime IDs are useful ordering evidence only while their
            # business responsibility still matches the source reference.
            if compatibility >= SOURCE_CONTRACT_MATCH_THRESHOLD:
                return exact
    compact_ref = _compact(ref)
    exact_name_matches = [
        state
        for state in states
        if compact_ref
        and _compact(str(state.get("state_name") or state.get("node_name") or ""))
        == compact_ref
    ]
    if len(exact_name_matches) == 1:
        return exact_name_matches[0]
    best: Dict[str, Any] = {}
    best_score = 0.0
    for state in states:
        state_name = str(state.get("state_name") or state.get("node_name") or "")
        name_score = _text_score(ref, state_name)
        body_score = _text_score(ref, _state_identity_text(state))
        score = max(name_score * 1.25, body_score)
        if score > best_score:
            best_score = score
            best = state
    return best if best_score >= SOURCE_CONTRACT_MATCH_THRESHOLD else {}


def _resolve_expected_target(
    states: Sequence[Dict[str, Any]],
    *,
    node_id: str = "",
    ref: str = "",
    terminal_class: str = "",
    source_mode: str = "flat",
) -> Dict[str, Any]:
    if not terminal_class and ref:
        terminal_class = _terminal_class(ref)
    if node_id and source_mode == "hierarchy":
        exact = next((state for state in states if _state_id(state) == node_id), None)
        if exact is not None:
            return exact

    if node_id:
        explicit_target = _resolve_state(
            states,
            node_id=node_id,
            ref=ref,
            source_mode=source_mode,
        )
        if explicit_target:
            return explicit_target

    candidates = list(states)
    if terminal_class:
        candidates = [
            state
            for state in candidates
            if _state_terminal_class(state) == terminal_class
        ]
        if not candidates:
            return {}
        explicitly_named = [
            state
            for state in candidates
            if _terminal_class(
                str(state.get("state_name") or state.get("node_name") or "")
            )
            == terminal_class
        ]
        if explicitly_named:
            candidates = explicitly_named
        explicit_end = [
            state for state in candidates if state.get("is_end_state") is True
        ]
        if explicit_end:
            candidates = explicit_end
        if len(candidates) == 1:
            return candidates[0]
    return _resolve_state(
        candidates,
        node_id=node_id,
        ref=ref,
        source_mode=source_mode,
    )


def _state_terminal_class(state: Dict[str, Any]) -> str:
    """Prefer explicit state names before scanning multi-outcome instructions."""
    explicit = str(state.get("semantic_terminal_class") or "").strip().lower()
    if explicit in {"end", "handoff", "appointment", "reject"}:
        return explicit
    name = str(state.get("state_name") or state.get("node_name") or "").strip()
    name_class = _terminal_class(name)
    if state.get("is_end_state") is True:
        return name_class or "end"
    return name_class or _terminal_class(_state_text(state))


def resolve_manifest_state(
    states: Sequence[Dict[str, Any]],
    *,
    node_id: str = "",
    ref: str = "",
    source_mode: str = "flat",
) -> Dict[str, Any]:
    """Public resolver shared by contract materialization and Gate validation."""
    return _resolve_state(
        states,
        node_id=node_id,
        ref=ref,
        source_mode=source_mode,
    )


def resolve_manifest_target(
    states: Sequence[Dict[str, Any]],
    *,
    node_id: str = "",
    ref: str = "",
    terminal_class: str = "",
    source_mode: str = "flat",
) -> Dict[str, Any]:
    """Public target resolver shared by contract materialization and Gate."""
    return _resolve_expected_target(
        states,
        node_id=node_id,
        ref=ref,
        terminal_class=terminal_class,
        source_mode=source_mode,
    )


def apply_deterministic_journey_contract_repairs(
    journey: Dict[str, Any],
    manifest: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[str]]:
    """仅依据可唯一解析的阻断级来源契约补齐缺失边。"""

    field = (
        "sop_states"
        if isinstance(journey.get("sop_states"), list)
        else "main_sop_nodes"
    )
    out = dict(journey or {})
    states = [
        dict(state)
        for state in (out.get(field) or [])
        if isinstance(state, dict)
    ]
    source_mode = str(manifest.get("source_mode") or "flat").strip().lower()
    patches: List[str] = []
    for requirement in manifest.get("requirements") or []:
        if (
            not isinstance(requirement, dict)
            or requirement.get("type") not in {"branch", "sequence"}
            or requirement.get("enforcement") != "block"
        ):
            continue
        source_ref = (
            requirement.get("source_ref")
            if isinstance(requirement.get("source_ref"), dict)
            else {}
        )
        evidence = str(source_ref.get("quote") or "").strip()
        condition = str(requirement.get("condition") or "").strip()
        if not evidence or not condition:
            continue
        source_state = _resolve_state(
            states,
            node_id=str(requirement.get("from_node_id") or "").strip(),
            ref=str(requirement.get("from_ref") or "").strip(),
            source_mode=source_mode,
        )
        target_state = _resolve_expected_target(
            states,
            node_id=str(requirement.get("expected_target_node_id") or "").strip(),
            ref=str(requirement.get("expected_target_ref") or "").strip(),
            terminal_class=str(requirement.get("expected_terminal_class") or "").strip(),
            source_mode=source_mode,
        )
        source_id = _state_id(source_state)
        target_id = _state_id(target_state)
        if not source_id or not target_id or source_id == target_id:
            continue
        transitions = [
            dict(edge)
            for edge in (source_state.get("transitions") or [])
            if isinstance(edge, dict)
        ]
        if any(
            _transition_target(edge) == target_id
            and _branch_condition_score(condition, str(edge.get("condition") or ""))
            >= SOURCE_CONTRACT_MATCH_THRESHOLD
            for edge in transitions
        ):
            continue
        transitions.append(
            {
                "target_state_id": target_id,
                "condition": condition,
                "source": (
                    "source_sequence_contract"
                    if requirement.get("type") == "sequence"
                    else "source_contract"
                ),
                "source_requirement_id": str(requirement.get("requirement_id") or ""),
            }
        )
        source_state["transitions"] = transitions
        patches.append(
            f"source_contract:{source_id}->{target_id}:"
            f"{requirement.get('requirement_id') or 'unknown'}"
        )
    out[field] = states
    return out, patches


def _reachable_classes(start_id: str, states: Sequence[Dict[str, Any]]) -> set[str]:
    by_id = {_state_id(state): state for state in states if _state_id(state)}
    seen: set[str] = set()
    stack = [start_id]
    classes: set[str] = set()
    while stack and len(seen) <= len(by_id):
        sid = stack.pop()
        if sid in seen or sid not in by_id:
            continue
        seen.add(sid)
        state = by_id[sid]
        semantic_class = _state_terminal_class(state)
        if semantic_class:
            classes.add(semantic_class)
        targets = [
            _transition_target(t)
            for t in (state.get("transitions") or [])
            if isinstance(t, dict) and _transition_target(t) in by_id
        ]
        if not targets:
            classes.add(semantic_class or "end")
        stack.extend(targets)
    return classes


def _linear_branch_edges(
    source_state: Dict[str, Any],
    states: Sequence[Dict[str, Any]],
    *,
    max_depth: int = 3,
) -> List[Tuple[Dict[str, Any], Dict[str, Any], int]]:
    """Return edges in the short routing subgraph rooted at one source state.

    Flat SOP compilation may split one source sentence into several runtime
    states. Search all local exits up to a small depth because the source stage
    itself may first classify several business branches before one branch
    reaches the observable condition described by the source contract.
    """
    by_id = {_state_id(state): state for state in states if _state_id(state)}
    seen: set[str] = set()
    queue: List[Tuple[Dict[str, Any], int]] = [(source_state, 0)]
    result: List[Tuple[Dict[str, Any], Dict[str, Any], int]] = []
    while queue:
        current, depth = queue.pop(0)
        current_id = _state_id(current)
        if not current_id or current_id in seen or depth > max_depth:
            continue
        seen.add(current_id)
        transitions = [
            transition
            for transition in (current.get("transitions") or [])
            if isinstance(transition, dict) and _transition_target(transition)
        ]
        result.extend((current, transition, depth) for transition in transitions)
        if depth >= max_depth:
            continue
        for transition in transitions:
            target = by_id.get(_transition_target(transition)) or {}
            if target and _state_id(target) not in seen:
                queue.append((target, depth + 1))
    return result


def terminal_branch_contract_satisfied(
    states: Sequence[Dict[str, Any]],
    requirement: Dict[str, Any],
    *,
    source_mode: str = "flat",
) -> bool:
    """Return whether an existing branch already reaches the required terminal class.

    A terminal contract describes an observable outcome, not necessarily a
    dedicated synthetic state.  Hierarchical SOPs often represent that outcome
    through a real child branch whose downstream leaf closes the flow.  Reuse
    that source-backed path before materializing an extra terminal node.
    """
    if not isinstance(requirement, dict):
        return False
    terminal_class = str(requirement.get("expected_terminal_class") or "").strip()
    if terminal_class not in {"end", "handoff", "reject"}:
        return False
    source_state = _resolve_state(
        states,
        node_id=str(requirement.get("from_node_id") or "").strip(),
        ref=str(requirement.get("from_ref") or "").strip(),
        source_mode=source_mode,
    )
    if not source_state:
        return False
    expected_condition = str(requirement.get("condition") or "").strip()
    accepted = {terminal_class}
    if terminal_class == "reject":
        accepted.add("end")
    for transition in source_state.get("transitions") or []:
        if not isinstance(transition, dict):
            continue
        actual_condition = str(transition.get("condition") or "").strip()
        if (
            expected_condition
            and _condition_score(expected_condition, actual_condition)
            < SOURCE_CONTRACT_MATCH_THRESHOLD
        ):
            continue
        target_id = _transition_target(transition)
        if target_id and accepted.intersection(_reachable_classes(target_id, states)):
            return True
    return False


def _transition_semantic_issues(states: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by_id = {_state_id(state): state for state in states if _state_id(state)}
    issues: List[Dict[str, Any]] = []
    for state in states:
        sid = _state_id(state)
        for transition in state.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            target_id = _transition_target(transition)
            target = by_id.get(target_id) or {}
            condition = str(transition.get("condition") or "")
            target_text = _state_text(target)
            conflict = False
            target_branches = [
                item
                for item in (target.get("transitions") or [])
                if isinstance(item, dict) and _transition_target(item)
            ]
            # A non-terminal routing state may intentionally accept both positive and
            # negative upstream outcomes before selecting the matching close branch.
            if len(target_branches) >= 2 and target.get("is_end_state") is not True:
                continue
            # Matching negative outcomes are valid routing, not polarity reversal:
            # "客户拒绝" -> "拒绝原因判断", "未完成" -> "未完成收尾".
            if _polarity(condition) == "negative" and _polarity(target_text) == "negative":
                continue
            if (
                not _NEGATIVE_COMPLETION_RE.search(condition)
                and re.search(r"(?:已)?完成", condition)
                and _NEGATIVE_COMPLETION_RE.search(target_text)
            ):
                conflict = True
            elif (
                _NEGATIVE_COMPLETION_RE.search(condition)
                and re.search(r"(?:已)?完成", target_text)
                and not _NEGATIVE_COMPLETION_RE.search(target_text)
            ):
                conflict = True
            elif _POSITIVE_TARGET_RE.search(target_text):
                target_compact = _compact(target_text)
                for negative_match in _NEGATIVE_SUBJECT_RE.finditer(condition):
                    subject = re.sub(
                        r"(?:业务|办理|服务|操作|需求|相关)$",
                        "",
                        negative_match.group("subject"),
                    )
                    if len(subject) >= 2 and _compact(subject) in target_compact:
                        conflict = True
                        break
            if conflict:
                issues.append(
                    _issue(
                        "TRANSITION_POLARITY_CONFLICT",
                        expected="condition and target must preserve the same business outcome",
                        actual=f"{sid} --[{condition}]--> {target_id} ({str(target.get('state_name') or '')})",
                        path=f"{sid}.transitions",
                    )
                )
    return issues


def validate_journey_contract(
    journey: Dict[str, Any],
    manifest: Dict[str, Any],
) -> Dict[str, List[Dict[str, Any]]]:
    """Validate explicit branches and scoped requirements against final states."""
    states = [state for state in (journey.get("sop_states") or []) if isinstance(state, dict)]
    source_mode = str(manifest.get("source_mode") or "flat")
    blockers: List[Dict[str, Any]] = _transition_semantic_issues(states)
    advisories: List[Dict[str, Any]] = []
    all_blob = " ".join(_state_text(state) for state in states)
    inline_source_node_ids = {
        str(requirement.get("expected_node_id") or "")
        for requirement in (manifest.get("requirements") or [])
        if isinstance(requirement, dict)
        and requirement.get("type") == "source_unit"
        and str(requirement.get("expected_node_id") or "")
    }

    from .sop_clause_roles import is_constraint_only_node

    for state in states:
        if _state_id(state) in inline_source_node_ids:
            continue
        if is_constraint_only_node(state) and not list(state.get("transitions") or []):
            blockers.append(
                _issue(
                    "RULE_ONLY_STATE",
                    expected="global/journey constraints must be guidelines, not Journey states",
                    actual=str(state.get("state_name") or state.get("node_name") or ""),
                    path=_state_id(state) or "journey.sop_states",
                )
            )

    for diagnostic in manifest.get("semantic_diagnostics") or []:
        if not isinstance(diagnostic, dict):
            continue
        code = str(diagnostic.get("code") or "SOURCE_SEMANTIC_DIAGNOSTIC")
        issue = _issue(
            code,
            expected="explicit source semantics must be resolved before production",
            actual=str(diagnostic.get("evidence") or "")[:260],
            path=str(diagnostic.get("node_id") or diagnostic.get("section_path") or "source"),
        )
        if str(diagnostic.get("severity") or "advisory") == "blocker":
            blockers.append(issue)
        else:
            advisories.append(issue)

    unit_states: Dict[str, List[Dict[str, Any]]] = {}
    if str(manifest.get("source_structure") or "") == "inline_flow":
        from .sop_inline_flow import inline_flow_hierarchy_status

        hierarchy_status = inline_flow_hierarchy_status(states)
        if not hierarchy_status.get("passed"):
            blockers.append(
                _issue(
                    "INLINE_HIERARCHY_INVALID",
                    expected=(
                        "one display root; acyclic parent links; every parent-child "
                        "pair backed by a Journey transition"
                    ),
                    actual=str(hierarchy_status),
                    path="journey.sop_states",
                )
            )
        expected_units = {
            str(requirement.get("source_unit_id") or "")
            for requirement in (manifest.get("requirements") or [])
            if isinstance(requirement, dict)
            and requirement.get("type") == "source_unit"
            and str(requirement.get("source_unit_id") or "")
        }
        for requirement in manifest.get("requirements") or []:
            if not isinstance(requirement, dict) or requirement.get("type") != "source_unit":
                continue
            source_unit_id = str(requirement.get("source_unit_id") or "")
            expected_node_id = str(requirement.get("expected_node_id") or "")
            matches = [
                state for state in states if _state_id(state) == expected_node_id
            ] if expected_node_id else []
            if source_unit_id:
                unit_states[source_unit_id] = matches
        for source_unit_id in sorted(expected_units):
            matches = unit_states.get(source_unit_id, [])
            if len(matches) != 1:
                blockers.append(
                    _issue(
                        "INLINE_SOURCE_UNIT_COVERAGE",
                        expected=f"source unit {source_unit_id} appears exactly once",
                        actual=f"matched states={[_state_id(state) for state in matches]}",
                        path=source_unit_id,
                    )
                )

    for requirement in manifest.get("requirements") or []:
        if not isinstance(requirement, dict):
            continue
        req_type = str(requirement.get("type") or "")
        enforcement = str(requirement.get("enforcement") or "advisory")
        target_bucket = blockers if enforcement == "block" else advisories

        if req_type == "source_unit":
            source_unit_id = str(requirement.get("source_unit_id") or "")
            matches = unit_states.get(source_unit_id, []) if source_unit_id else []
            if len(matches) == 1:
                state = matches[0]
                expected_control = str(requirement.get("control_type") or "")
                source_quote = str(
                    (requirement.get("source_ref") or {}).get("quote") or ""
                ).strip()
                if source_quote and _compact(source_quote) not in _compact(_state_text(state)):
                    target_bucket.append(
                        _issue(
                            "INLINE_SOURCE_UNIT_TEXT_MISSING",
                            requirement=requirement,
                            expected=source_quote,
                            actual=_state_text(state)[:300],
                            path=_state_id(state),
                        )
                    )
                if expected_control in {"terminal", "handoff"} and list(
                    state.get("transitions") or []
                ):
                    target_bucket.append(
                        _issue(
                            "INLINE_TERMINAL_HAS_OUTBOUND",
                            requirement=requirement,
                            expected="terminal/handoff source unit has no outbound edge",
                            actual=str(state.get("transitions") or []),
                            path=_state_id(state),
                        )
                    )
                if expected_control == "subflow" and state.get("is_end_state") is True:
                    target_bucket.append(
                        _issue(
                            "INLINE_SUBFLOW_MARKED_TERMINAL",
                            requirement=requirement,
                            expected="subflow remains routable",
                            actual="is_end_state=true",
                            path=_state_id(state),
                        )
                    )
            continue

        if req_type == "inline_edge":
            source_matches = unit_states.get(
                str(requirement.get("from_source_unit_id") or ""), []
            )
            target_matches = unit_states.get(
                str(requirement.get("to_source_unit_id") or ""), []
            )
            source_id = _state_id(source_matches[0]) if len(source_matches) == 1 else ""
            target_id = _state_id(target_matches[0]) if len(target_matches) == 1 else ""
            matching = [
                edge
                for edge in ((source_matches[0].get("transitions") or []) if source_matches else [])
                if isinstance(edge, dict) and _transition_target(edge) == target_id
            ]
            if not source_id or not target_id or not matching:
                target_bucket.append(
                    _issue(
                        "INLINE_EXPLICIT_EDGE_MISSING",
                        requirement=requirement,
                        expected=f"{requirement.get('from_source_unit_id')} -> {requirement.get('to_source_unit_id')}",
                        actual=f"resolved source={source_id or 'none'} target={target_id or 'none'}",
                        path=f"{source_id or 'journey'}.transitions",
                    )
                )
            continue

        if req_type == "sequence":
            source_state = _resolve_state(
                states,
                node_id=str(requirement.get("from_node_id") or ""),
                ref=str(requirement.get("from_ref") or ""),
                source_mode=source_mode,
            )
            terminal_class = str(
                requirement.get("expected_terminal_class") or ""
            ).strip()
            expected_node_id = str(
                requirement.get("expected_target_node_id") or ""
            ).strip()
            expected_target = _resolve_expected_target(
                states,
                node_id=expected_node_id,
                ref=str(requirement.get("expected_target_ref") or ""),
                terminal_class=terminal_class,
                source_mode=source_mode,
            )
            source_id = _state_id(source_state)
            target_id = _state_id(expected_target)
            # Flat planning may merge two adjacent source actions into one
            # runtime state.  The contract is then satisfied inside that
            # state; requiring a self-loop creates a false topology defect.
            if (
                source_mode == "flat"
                and source_id
                and target_id
                and source_id == target_id
            ):
                continue
            matching = [
                transition
                for transition in (source_state.get("transitions") or [])
                if isinstance(transition, dict)
                and _transition_target(transition) == target_id
            ] if source_state and target_id else []
            if not source_id or not target_id or not matching:
                expected_ref = str(
                    requirement.get("expected_target_ref")
                    or requirement.get("expected_target_node_id")
                    or ""
                )
                source_is_end = bool(source_state) and (
                    source_state.get("is_end_state") is True
                    or not list(source_state.get("transitions") or [])
                )
                generic_end = bool(
                    re.search(r"^(?:结束|收尾|礼貌收尾|结束通话|结束对话)$", _stage_label_core(expected_ref))
                    or expected_ref in {"结束", "end"}
                )
                bucket = (
                    advisories
                    if (source_is_end and (generic_end or not target_id))
                    else target_bucket
                )
                bucket.append(
                    _issue(
                        "SEQUENCE_EDGE_MISSING",
                        requirement=requirement,
                        expected=(
                            f"{requirement.get('from_ref') or requirement.get('from_node_id')}"
                            f" -> {requirement.get('expected_target_ref') or requirement.get('expected_target_node_id')}"
                        ),
                        actual=(
                            f"resolved source={source_id or 'none'} target={target_id or 'none'}"
                        ),
                        path=f"{source_id or 'journey'}.transitions",
                    )
                )
            continue

        if req_type == "branch":
            source_state = _resolve_state(
                states,
                node_id=str(requirement.get("from_node_id") or ""),
                ref=str(requirement.get("from_ref") or ""),
                source_mode=source_mode,
            )
            candidates: List[Tuple[Dict[str, Any], Dict[str, Any], float]] = []
            source_states = [source_state] if source_state else states
            expected_condition = str(requirement.get("condition") or "")
            expected_class = str(requirement.get("expected_terminal_class") or "")
            source_quote = str(
                (requirement.get("source_ref") or {}).get("quote") or ""
            )
            if (
                "使用话术" in source_quote
                and not str(requirement.get("expected_target_node_id") or "").strip()
                and not str(requirement.get("expected_terminal_class") or "").strip()
            ):
                condition_subject = expected_condition.split("→", 1)[0].strip()
                script = source_quote.split("使用话术", 1)[1].strip(" ：:“”\"。；; ")
                script_anchors = [
                    _compact(part)
                    for part in re.split(r"【[^】]+】|\{[^{}]+\}", script)
                    if len(_compact(part)) >= 4
                ]
                owners = [
                    state for state in states
                    if condition_subject and condition_subject in (
                        str(state.get("instruction") or "")
                        + str(state.get("chat_state") or "")
                    )
                    and script_anchors
                    and all(
                        anchor in _compact(
                            str(state.get("instruction") or "")
                            + str(state.get("chat_state") or "")
                        )
                        for anchor in script_anchors
                    )
                ]
                if len(owners) == 1:
                    advisories.append(
                        _issue(
                            "BRANCH_REQUIREMENT_COVERED_AS_STATE_RULE",
                            requirement=requirement,
                            expected=expected_condition,
                            actual=f"source script present in {_state_id(owners[0])}",
                            path=f"{_state_id(owners[0])}.instruction",
                        )
                    )
                    continue
            if "留在本节点" in source_quote:
                stay_action = source_quote.split("留在本节点", 1)[1]
                stay_action = re.split(r"[。；;]|→", stay_action, maxsplit=1)[0].strip(" ，,")
                covered_states = [
                    state for state in states
                    if (
                        (
                            expected_condition in _state_identity_text(state)
                            and "留在本节点" in _state_identity_text(state)
                            and (not stay_action or stay_action in _state_identity_text(state))
                        )
                        or (
                            source_quote in str(state.get("node_key_info") or "")
                            and expected_condition in source_quote
                            and (not stay_action or stay_action in source_quote)
                        )
                    )
                ]
                if covered_states:
                    advisories.append(
                        _issue(
                            "BRANCH_REQUIREMENT_COVERED_AS_STATE_RULE",
                            requirement=requirement,
                            expected=expected_condition,
                            actual="covered by state instruction in "
                            + ",".join(_state_id(state) for state in covered_states),
                            path=f"{_state_id(covered_states[0])}.instruction",
                        )
                    )
                    continue
            if (
                source_state and "则进入" in expected_condition
                and (len(source_quote) >= 100 or re.search(r"随后|之后|分流", source_quote))
            ):
                customer_condition = expected_condition.split("则进入", 1)[0].lstrip("为").strip()
                owned_edges = []
                for candidate_state in states:
                    if _state_id(candidate_state) == _state_id(source_state):
                        continue
                    for edge in candidate_state.get("transitions") or []:
                        if not isinstance(edge, dict):
                            continue
                        target = next(
                            (item for item in states if _state_id(item) == _transition_target(edge)),
                            {},
                        )
                        target_name = str(target.get("state_name") or target.get("node_name") or "")
                        score = _branch_condition_score(
                            customer_condition, str(edge.get("condition") or "")
                        )
                        if (
                            target_name
                            and target_name in expected_condition.split("则进入", 1)[1]
                            and target_name in source_quote
                            and score >= SOURCE_CONTRACT_MATCH_THRESHOLD
                        ):
                            owned_edges.append((candidate_state, edge, score))
                owned_edges.sort(key=lambda item: item[2], reverse=True)
                if owned_edges and (
                    len(owned_edges) == 1 or owned_edges[0][2] > owned_edges[1][2] + 0.1
                ):
                    owner, edge, _ = owned_edges[0]
                    advisories.append(
                        _issue(
                            "BRANCH_SOURCE_OWNER_REFINED",
                            requirement=requirement,
                            expected=customer_condition,
                            actual=f"covered by {_state_id(owner)} -> {_transition_target(edge)}",
                            path=f"{_state_id(owner)}.transitions",
                        )
                    )
                    continue
            expected_node_id = str(requirement.get("expected_target_node_id") or "")
            # A terminal class without a source node id is a class contract,
            # not a request to fuzzy-pick one particular end state.
            expected_target = (
                {}
                if expected_class and not expected_node_id
                else _resolve_expected_target(
                    states,
                    node_id=expected_node_id,
                    ref=str(requirement.get("expected_target_ref") or ""),
                    terminal_class=expected_class,
                    source_mode=source_mode,
                )
            )
            expected_target_id = _state_id(expected_target)
            extractor = str(requirement.get("extractor") or "")
            mixed_source = _covered_mixed_terminal_umbrella(
                expected_condition, source_quote, source_states, states
            )
            if mixed_source:
                advisories.append(
                    _issue(
                        "BRANCH_UMBRELLA_COVERED",
                        requirement=requirement,
                        expected=expected_condition,
                        actual=f"covered by separate handoff/end exits from {mixed_source}",
                    )
                )
                continue
            if (
                source_mode == "flat"
                and source_state
                and expected_target_id == _state_id(source_state)
                and extractor.startswith("flat_")
            ):
                source_blob = _state_text(source_state)
                source_quote = str(
                    (requirement.get("source_ref") or {}).get("quote") or ""
                )
                target_ref = str(requirement.get("expected_target_ref") or "")
                if max(
                    _text_score(target_ref, source_blob),
                    _text_score(source_quote, source_blob),
                    _text_score(expected_condition, source_blob),
                ) >= SOURCE_CONTRACT_MATCH_THRESHOLD:
                    continue
            direct_target_edge: Tuple[Dict[str, Any], Dict[str, Any], float] | None = None
            candidate_depths: Dict[int, int] = {}
            if source_state and source_mode == "flat":
                branch_edges = _linear_branch_edges(source_state, states)
            else:
                branch_edges = [
                    (state, transition, 0)
                    for state in source_states
                    for transition in (state.get("transitions") or [])
                    if isinstance(transition, dict)
                ]
            for state, transition, depth in branch_edges:
                actual_condition = str(transition.get("condition") or "")
                score = _branch_condition_score(expected_condition, actual_condition)
                transition_target = next(
                    (
                        item for item in states
                        if _state_id(item) == _transition_target(transition)
                    ),
                    {},
                )
                terminal_class_matches = bool(expected_class) and (
                    _state_terminal_class(transition_target) == expected_class
                )
                if (
                    score < SOURCE_CONTRACT_MATCH_THRESHOLD
                    and _DEICTIC_BRANCH_CONDITION_RE.fullmatch(expected_condition)
                    and terminal_class_matches
                    and _text_score(actual_condition, source_quote)
                    >= SOURCE_CONTRACT_MATCH_THRESHOLD
                ):
                    score = SOURCE_CONTRACT_MATCH_THRESHOLD
                if score < SOURCE_CONTRACT_MATCH_THRESHOLD and terminal_class_matches:
                    shared_terms = text_ngrams(expected_condition) & text_ngrams(actual_condition)
                    if (
                        len(shared_terms) >= 2
                        and containment(text_ngrams(expected_condition), text_ngrams(actual_condition)) >= 0.15
                        and not (
                            _polarity(expected_condition) != "neutral"
                            and _polarity(actual_condition) != "neutral"
                            and _polarity(expected_condition) != _polarity(actual_condition)
                        )
                    ):
                        score = SOURCE_CONTRACT_MATCH_THRESHOLD
                if (
                    score < SOURCE_CONTRACT_MATCH_THRESHOLD
                    and expected_target_id
                    and _transition_target(transition) == expected_target_id
                ):
                    semantic_score = max(
                        _low_signal_requirement_semantic_score(
                            expected_condition,
                            actual_condition,
                            expected_target=expected_target,
                            source_state=source_state,
                        ),
                        _target_specific_requirement_semantic_score(
                            expected_condition,
                            actual_condition,
                            expected_target=expected_target,
                        ),
                    )
                    if semantic_score >= SOURCE_CONTRACT_MATCH_THRESHOLD:
                        score = semantic_score
                if (
                    depth == 0
                    and expected_target_id
                    and _transition_target(transition) == expected_target_id
                ):
                    # A source/target pair can legitimately carry several
                    # distinct customer outcomes. Keep the best condition for
                    # this requirement instead of whichever edge appears last.
                    if direct_target_edge is None or score > direct_target_edge[2]:
                        direct_target_edge = (state, transition, score)
                if score >= SOURCE_CONTRACT_MATCH_THRESHOLD:
                    candidates.append((state, transition, score))
                    candidate_depths[id(transition)] = depth
            if not candidates:
                if (
                    source_mode == "flat"
                    and not str(requirement.get("from_node_id") or "").strip()
                    and not expected_node_id
                    and not expected_class
                ):
                    source_quote = str(
                        (requirement.get("source_ref") or {}).get("quote") or ""
                    )
                    owned_state = next(
                        (
                            state
                            for state in states
                            if max(
                                _text_score(expected_condition, _state_text(state)),
                                _text_score(source_quote, _state_text(state)),
                            )
                            >= SOURCE_CONTRACT_MATCH_THRESHOLD
                        ),
                        None,
                    )
                    if owned_state:
                        advisories.append(
                            _issue(
                                "BRANCH_REQUIREMENT_COVERED_AS_STATE_RULE",
                                requirement=requirement,
                                expected=expected_condition,
                                actual=(
                                    "covered by state instruction/key info in "
                                    + _state_id(owned_state)
                                ),
                                path=f"{_state_id(owned_state)}.instruction",
                            )
                        )
                        continue
                cross_language_condition = bool(
                    source_state
                    and _is_cross_language_pair(
                        " ".join(
                            (
                                expected_condition,
                                str(requirement.get("from_ref") or ""),
                                str((requirement.get("source_ref") or {}).get("quote") or ""),
                            )
                        ),
                        _state_text(source_state),
                    )
                )
                if cross_language_condition and not expected_node_id:
                    advisories.append(
                        _issue(
                            "CROSS_LANGUAGE_BRANCH_SEMANTIC_DEFERRED",
                            requirement=requirement,
                            expected=expected_condition,
                            actual=(
                                f"source node {_state_id(source_state)} resolved by stable id; "
                                "condition wording is validated by translation integrity"
                            ),
                            path=f"{_state_id(source_state)}.transitions",
                        )
                    )
                    continue
                # A narrative umbrella such as "self-service failed -> handoff"
                # may be materialized as several concrete failure exits.  When
                # at least two distinct states already reach the requested
                # terminal class, retain the umbrella as an advisory instead
                # of forcing a duplicate generic edge.
                broad_failure = bool(
                    re.search(
                        r"(自助|排查|处理).{0,12}(无效|失败|未解决|无法解决)|仍未解决",
                        expected_condition,
                    )
                )
                if broad_failure and expected_class:
                    accepted_classes = {expected_class}
                    if expected_class == "reject":
                        accepted_classes.add("end")
                    concrete_sources = {
                        _state_id(state)
                        for state in states
                        for transition in (state.get("transitions") or [])
                        if isinstance(transition, dict)
                        and re.search(
                            r"(失败|未解决|无法|仍|拒绝|错误|无效)",
                            str(transition.get("condition") or ""),
                        )
                        and accepted_classes.intersection(
                            _reachable_classes(_transition_target(transition), states)
                        )
                    }
                    concrete_sources.discard("")
                    if len(concrete_sources) >= 2:
                        advisories.append(
                            _issue(
                                "BRANCH_UMBRELLA_COVERED",
                                requirement=requirement,
                                expected=expected_condition,
                                actual=(
                                    "covered by concrete exits from "
                                    + ",".join(sorted(concrete_sources))
                                ),
                            )
                        )
                        continue
                broad_success = bool(
                    re.search(
                        r"(?:问题|排查|处理).{0,10}(?:已解决|解决完成)|(?:已解决|处理成功)",
                        expected_condition,
                    )
                )
                if broad_success and expected_class == "end":
                    concrete_sources = {
                        _state_id(state)
                        for state in states
                        for transition in (state.get("transitions") or [])
                        if isinstance(transition, dict)
                        and re.search(
                            r"(成功|已收到|已找到|可继续|恢复正常|完成重置|已记录|无其他)",
                            str(transition.get("condition") or ""),
                        )
                        and "end" in _reachable_classes(
                            _transition_target(transition), states
                        )
                    }
                    concrete_sources.discard("")
                    if len(concrete_sources) >= 2:
                        advisories.append(
                            _issue(
                                "BRANCH_UMBRELLA_COVERED",
                                requirement=requirement,
                                expected=expected_condition,
                                actual=(
                                    "covered by concrete success exits from "
                                    + ",".join(sorted(concrete_sources))
                                ),
                            )
                        )
                        continue
                if direct_target_edge is not None:
                    actual_condition = str(direct_target_edge[1].get("condition") or "")
                    expected_polarity = _polarity(expected_condition)
                    actual_polarity = _polarity(actual_condition)
                    if (
                        expected_polarity != "neutral"
                        and actual_polarity != "neutral"
                        and expected_polarity != actual_polarity
                    ):
                        target_bucket.append(
                            _issue(
                                "BRANCH_CONDITION_MISMATCH",
                                requirement=requirement,
                                expected=expected_condition,
                                actual=actual_condition,
                                path=f"{_state_id(direct_target_edge[0])}.transitions",
                            )
                        )
                        continue
                    if str((source_state or {}).get("hierarchy_kind") or "") == "source_completion":
                        advisories.append(
                            _issue(
                                "BRANCH_SOURCE_COMPLETION_REFINED",
                                requirement=requirement,
                                expected=expected_condition,
                                actual=actual_condition,
                                path=f"{_state_id(direct_target_edge[0])}.transitions",
                            )
                        )
                        continue
                    blockers.append(
                        _issue(
                            "BRANCH_CONDITION_WEAK_MATCH",
                            requirement=requirement,
                            expected=expected_condition,
                            actual=actual_condition,
                            path=f"{_state_id(direct_target_edge[0])}.transitions",
                        )
                    )
                    candidates.append(direct_target_edge)
                else:
                    bucket = (
                        advisories
                        if _is_stage_label_condition(expected_condition, source_state)
                        or (
                            source_state
                            and source_state.get("is_end_state") is True
                            and _is_stage_label_condition(
                                expected_condition,
                                source_state,
                            )
                        )
                        else target_bucket
                    )
                    if source_state and source_state.get("is_end_state") is True:
                        bucket = advisories
                    bucket.append(
                        _issue(
                            "BRANCH_MISSING",
                            requirement=requirement,
                            expected=f"transition for condition: {expected_condition}",
                            actual=f"no matching transition from {_state_id(source_state) or 'any state'}",
                        )
                    )
                    continue

            candidates.sort(key=lambda item: item[2], reverse=True)
            chosen = candidates[0]
            if expected_target_id:
                correct = next((item for item in candidates if _transition_target(item[1]) == expected_target_id), None)
                if correct is None:
                    # A flat planner may materialize the requested branch action
                    # as the state that owns the matched observable exit. Requiring
                    # that exit to point back to its own state would create a loop.
                    if (
                        source_mode == "flat"
                        and extractor.startswith("flat_")
                        and _state_id(chosen[0]) == expected_target_id
                    ):
                        advisories.append(
                            _issue(
                                "BRANCH_TARGET_OWNED_BY_STATE",
                                requirement=requirement,
                                expected=f"target={expected_target_id}",
                                actual=(
                                    f"branch action owned by {_state_id(chosen[0])}; "
                                    f"observable exit targets {_transition_target(chosen[1])}"
                                ),
                                path=f"{_state_id(chosen[0])}.transitions",
                            )
                        )
                        correct = chosen
                    elif direct_target_edge is not None:
                        actual_condition = str(direct_target_edge[1].get("condition") or "")
                        expected_polarity = _polarity(expected_condition)
                        actual_polarity = _polarity(actual_condition)
                        if (
                            expected_polarity != "neutral"
                            and actual_polarity != "neutral"
                            and expected_polarity != actual_polarity
                        ):
                            target_bucket.append(
                                _issue(
                                    "BRANCH_CONDITION_MISMATCH",
                                    requirement=requirement,
                                    expected=expected_condition,
                                    actual=actual_condition,
                                    path=f"{_state_id(direct_target_edge[0])}.transitions",
                                )
                            )
                            continue
                        if str((source_state or {}).get("hierarchy_kind") or "") == "source_completion":
                            advisories.append(
                                _issue(
                                    "BRANCH_SOURCE_COMPLETION_REFINED",
                                    requirement=requirement,
                                    expected=expected_condition,
                                    actual=actual_condition,
                                    path=f"{_state_id(direct_target_edge[0])}.transitions",
                                )
                            )
                            correct = direct_target_edge
                        else:
                            blockers.append(
                                _issue(
                                    "BRANCH_CONDITION_WEAK_MATCH",
                                    requirement=requirement,
                                    expected=expected_condition,
                                    actual=actual_condition,
                                    path=f"{_state_id(direct_target_edge[0])}.transitions",
                                )
                            )
                            correct = direct_target_edge
                    else:
                        target_bucket.append(
                            _issue(
                                "BRANCH_TARGET_MISMATCH",
                                requirement=requirement,
                                expected=f"target={expected_target_id} ({requirement.get('expected_target_ref') or ''})",
                                actual=f"target={_transition_target(chosen[1])} condition={chosen[1].get('condition')}",
                                path=f"{_state_id(chosen[0])}.transitions",
                            )
                        )
                        continue
                chosen = correct

            chosen_depth = candidate_depths.get(id(chosen[1]), 0)
            if chosen_depth > 0:
                advisories.append(
                    _issue(
                        "BRANCH_LINEAR_PATH_COVERED",
                        requirement=requirement,
                        expected=expected_condition,
                        actual=(
                            f"matched after {chosen_depth} deterministic hop(s) at "
                            f"{_state_id(chosen[0])}"
                        ),
                        path=f"{_state_id(chosen[0])}.transitions",
                    )
                )

            if expected_class:
                actual_classes = _reachable_classes(_transition_target(chosen[1]), states)
                accepted = {expected_class}
                if expected_class == "reject":
                    accepted.add("end")
                if not (accepted & actual_classes):
                    target_bucket.append(
                        _issue(
                            "TERMINAL_CLASS_MISMATCH",
                            requirement=requirement,
                            expected=f"reachable terminal class={expected_class}",
                            actual=f"reachable classes={sorted(actual_classes)} via {_transition_target(chosen[1])}",
                            path=f"{_state_id(chosen[0])}.transitions",
                        )
                    )

        elif req_type == "fixed_script":
            script = str(requirement.get("text") or "")
            scope = str(requirement.get("expected_scope") or "")
            state = (
                next((item for item in states if _state_id(item) == scope), {})
                if requirement.get("condition") and scope
                else _resolve_state(states, node_id=scope, ref=scope, source_mode=source_mode)
            )
            scoped_blob = _state_text(state) if state else all_blob
            fidelity = str(requirement.get("fidelity_mode") or "semantic")
            if fidelity == "exact":
                matched = bool(_compact(script) and _compact(script) in _compact(scoped_blob))
            else:
                script_key = _compact(script)
                blob_key = _compact(scoped_blob)
                matched = bool(script_key and script_key in blob_key) or _text_score(script, scoped_blob) >= 0.55
            if not matched:
                target_bucket.append(
                    _issue(
                        "FIXED_SCRIPT_MISSING" if not state else "FIXED_SCRIPT_SCOPE_MISMATCH",
                        requirement=requirement,
                        expected=f"{fidelity} script in scope={scope or 'journey'}: {script}",
                        actual=f"scope resolved={_state_id(state) or 'global journey'}",
                    )
                )
            if state and requirement.get("condition"):
                runtime = str(state.get("chat_state") or state.get("instruction") or "")
                condition_key = _compact(requirement["condition"])
                runtime_key = _compact(runtime)
                script_parts = [
                    _compact(part)
                    for part in re.split(
                        r"\{\{[^{}]+\}\}|\{[^{}]+\}|【[^】]+】", script
                    )
                ]
                if condition_key and condition_key not in runtime_key:
                    target_bucket.append(
                        _issue(
                            "CONDITIONAL_SCRIPT_CONDITION_MISSING",
                            requirement=requirement,
                            expected=f"condition={requirement['condition']} in state={_state_id(state)}",
                            actual=runtime[:180],
                        )
                    )
                if any(len(part) >= 3 and part not in runtime_key for part in script_parts):
                    target_bucket.append(
                        _issue(
                            "CONDITIONAL_SCRIPT_MISSING",
                            requirement=requirement,
                            expected=f"source script in state={_state_id(state)}",
                            actual=runtime[:180],
                        )
                    )

        elif req_type == "required_action":
            action = str(requirement.get("action") or "")
            scope = str(requirement.get("expected_scope") or "")
            state = _resolve_state(states, node_id=scope, ref=scope, source_mode=source_mode)
            scoped_blob = _state_text(state) if state else ""
            if not state:
                advisories.append(
                    _issue("SCOPE_UNRESOLVED", requirement=requirement, expected=scope, actual="no unique state")
                )
            elif action and action not in scoped_blob:
                target_bucket.append(
                    _issue(
                        "REQUIRED_ACTION_MISSING",
                        requirement=requirement,
                        expected=f"action={action} in state={_state_id(state)}",
                        actual=_state_text(state)[:180],
                    )
                )

    return {"blockers": _dedupe_issues(blockers), "advisories": _dedupe_issues(advisories)}


def collect_package_candidate_fields(package_dir: Path) -> List[Tuple[str, str]]:
    """Collect user-visible business text fields while excluding IDs/metadata."""
    allowed_keys = {
        "state_name",
        "instruction",
        "description",
        "node_key_info",
        "exit_condition",
        "condition",
        "action",
        "content",
        "sop_title",
        "activation_condition",
    }
    fields: List[Tuple[str, str]] = []

    def walk(value: Any, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else str(key)
                if key in allowed_keys and isinstance(child, str) and child.strip():
                    fields.append((child_path, child.strip()))
                elif isinstance(child, (dict, list)):
                    walk(child, child_path)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, f"{path}[{index}]")

    for json_path in package_dir.rglob("*.json"):
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        walk(data, str(json_path.relative_to(package_dir)))
    return fields


def validate_candidate_grounding(
    candidate_fields: Iterable[Tuple[str, str]],
    *,
    source_text: str,
    approved_grounding_text: str = "",
) -> Dict[str, List[Dict[str, Any]]]:
    grounding = f"{source_text}\n{approved_grounding_text}".strip()
    allowed_facts = {fact["key"] for fact in extract_literal_facts(grounding)}
    grounding_grams = text_ngrams(grounding)
    blockers: List[Dict[str, Any]] = []
    advisories: List[Dict[str, Any]] = []
    for path, text in candidate_fields:
        for fact in extract_literal_facts(text):
            if fact["key"] not in allowed_facts:
                target_bucket = advisories if fact.get("confidence") == "medium" else blockers
                target_bucket.append(
                    _issue(
                        "UNSUPPORTED_FACT",
                        expected="fact must exist in source SOP or approved clarification",
                        actual=fact["raw"],
                        path=path,
                    )
                )
        for clause in _CLAUSE_SPLIT_RE.split(text):
            clause = clause.strip()
            if not clause or not _CLAIM_RE.search(clause) or _NON_ASSERTIVE_RE.search(clause):
                continue
            score = containment(text_ngrams(clause), grounding_grams)
            if score >= 0.45 or _compact(clause) in _compact(grounding):
                continue
            if _CLAIM_RE.search(clause):
                blockers.append(
                    _issue(
                        "UNSUPPORTED_CLAIM",
                        expected="specific claim must have source evidence",
                        actual=clause[:200],
                        path=path,
                    )
                )
            else:
                advisories.append(
                    _issue(
                        "CLAIM_GROUNDING_UNCERTAIN",
                        expected="review source evidence",
                        actual=clause[:200],
                        path=path,
                    )
                )
    return {"blockers": _dedupe_issues(blockers), "advisories": _dedupe_issues(advisories)}


def validate_repair_audit(
    journey: Dict[str, Any],
    audit: Dict[str, Any],
) -> Dict[str, List[Dict[str, Any]]]:
    """Reject applied synthetic edges that have no approved evidence record."""
    allowed_evidence = {"source_contract", "source_hierarchy", "configured_safety_policy"}
    records = [record for record in (audit.get("records") or []) if isinstance(record, dict)]
    blockers: List[Dict[str, Any]] = []
    advisories: List[Dict[str, Any]] = []
    audited_edges: set[Tuple[str, str]] = set()
    for record in records:
        if not bool(record.get("applied")):
            advisories.append(
                _issue(
                    "REPAIR_SUGGESTION_NOT_APPLIED",
                    expected="source-backed edge evidence",
                    actual=f"{record.get('from_state_id')}->{record.get('target_state_id')} evidence={record.get('evidence')}",
                )
            )
            continue
        source_id = str(record.get("from_state_id") or "")
        target_id = str(record.get("target_state_id") or "")
        if (
            not source_id and not target_id
            and record.get("source") == "post_polish_second_repair"
            and isinstance(record.get("notes"), list)
        ):
            continue
        if source_id and target_id:
            audited_edges.add((source_id, target_id))
        if str(record.get("evidence") or "") not in allowed_evidence:
            blockers.append(
                _issue(
                    "UNSUPPORTED_REPAIR_EDGE",
                    expected="source_contract/source_hierarchy/configured_safety_policy evidence",
                    actual=f"{source_id}->{target_id} evidence={record.get('evidence')}",
                    path="main_sop_repair_audit.json",
                )
            )

    for state in journey.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        source_id = _state_id(state)
        for transition in state.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            source_marker = str(transition.get("source") or "")
            if source_marker != "reachability_repair":
                continue
            edge = (source_id, _transition_target(transition))
            if edge not in audited_edges:
                blockers.append(
                    _issue(
                        "REPAIR_AUDIT_MISSING",
                        expected="audit record for applied reachability edge",
                        actual=f"{edge[0]}->{edge[1]}",
                        path=f"{source_id}.transitions",
                    )
                )
    return {"blockers": _dedupe_issues(blockers), "advisories": _dedupe_issues(advisories)}


def _dedupe_issues(issues: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str, str, str]] = set()
    for issue in issues:
        key = (
            str(issue.get("code") or ""),
            str(issue.get("requirement_id") or ""),
            str(issue.get("path") or ""),
            str(issue.get("actual") or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(issue)
    return result
