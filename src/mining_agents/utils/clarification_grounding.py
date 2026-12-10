"""Source grounding guard for Step2 clarification prefilled answers.

Rules are linguistic/structural only: no industry- or scenario-specific phrases.
Prefill / recommendation text is always a verbatim Procedure / Reference clause.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Sequence, Set, Tuple

from .text_ngram import containment, text_ngrams

_EMPTY_REFERENCE_RE = re.compile(r"^\s*(?:无|无。|none|n/?a|not\s+provided)\s*$", re.IGNORECASE)
_SOURCE_PREFIX_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\d+(?:\.\d+)*\s*[.、)）:：]?\s*)?"
)
_QUESTION_NOISE_RE = re.compile(
    r"(?:请问|想确认|需要确认|是否|是不是|有没有|能不能|可不可以|应该|具体|明确|"
    r"这种情况|所有情况下|的时候|什么情况下|相关|进行|处理|客户|用户)"
)
_ACTION_EVIDENCE_RE = re.compile(
    r"(?:则|如果|若|进入|继续|转人工|结束|挂机|引导|回答|告知|询问|提示|追问|"
    r"确认|不再|可以|只能|需要|要求|提供|提交|支付|记录|直接|联系|办理)"
)
_COMPLETE_ANSWER_RE = re.compile(
    r"(?:则|如果|若|进入|继续|转人工|结束|挂机|引导|回答|告知|询问|提示|追问|"
    r"确认|不再|可以|只能|需要|要求|提供|提交|支付|记录|直接|联系|办理|是指|定义为|包括|分为|指的是)"
)
_QUOTED_RE = re.compile(r"[‘’“”'\"]([^‘’“”'\"]{2,80})[‘’“”'\"]")
_CONSTRAINT_RE = re.compile(
    r"([\u4e00-\u9fffA-Za-z]{1,24}?)\s*(?:为|=|等于|大于|小于|不少于|不超过|大于等于|小于等于)\s*(\d+)"
)
# Preserve enough source evidence for downstream semantic coverage checks.
_MAX_ANSWER_CHARS = 320
_CLAUSE_SPLIT_RE = re.compile(r"[；;。！？!?]|(?<=[.])\s+")
# Do not treat 有没有 (whether-or-not) as existential 没有.
_ABSENT_ASK_RE = re.compile(r"(?<!有)没有|不存在|未有")
_ABSENT_EVIDENCE_RE = re.compile(
    r"(?:=|等于|为)\s*0|(?<!有)没有|不存在|全部都?(?:已)?(?:结清|完成|结束)|不需要(?:再)?办理"
)
_PRESENT_COUNT_RE = re.compile(r"(?:大于|超过|不少于)\s*[1-9]")
_SCRIPT_ASK_RE = re.compile(r"(?:话术|怎么回应|如何回应|怎么回复|如何回复|怎样回应)")
_CONDITION_ASK_RE = re.compile(r"(?:哪些|什么).{0,8}条件|具体要看哪些|看哪些条件")

# Interrogative type → evidence must carry the same *kind* of detail.
# Patterns are meta-linguistic (系统/字段/次数/定义…), never business entities.
_DETAIL_KINDS: Sequence[Tuple[re.Pattern[str], re.Pattern[str]]] = (
    (
        re.compile(r"(?:哪个|何种).{0,8}(?:系统|接口)|调用.{0,16}(?:系统|接口)"),
        re.compile(r"(?:系统|接口|API|平台)"),
    ),
    (
        re.compile(r"(?:哪些|什么).{0,12}字段|(?:返回|需要|包含).{0,16}字段"),
        re.compile(r"字段"),
    ),
    (
        re.compile(
            r"(?:哪些|什么).{0,12}(?:信息|资料|材料|内容)|"
            r"(?:信息|资料|材料).{0,12}(?:齐全|必填|完整)"
        ),
        re.compile(
            r"(?:信息|资料|材料|字段|地址|电话|手机号|姓名|名称|账号|编号|证件|数量)"
        ),
    ),
    (
        _CONDITION_ASK_RE,
        re.compile(r"条件"),
    ),
    (
        re.compile(r"(?:几次|多少次|最多能|上限是|最多可以)"),
        re.compile(r"(?:\d+\s*次|最多|不超过|上限)"),
    ),
    (
        re.compile(
            r"(?:区别(?:是什么|在哪里|在于)|(?:具体|明确)?定义(?:是什么|为|说明)?|"
            r"判断标准|(?:怎么|如何)判断.*(?:属于|类别|哪一类)|有没有明确的定义)"
        ),
        re.compile(r"(?:定义为|是指|区别在于|判断标准)"),
    ),
    (
        re.compile(r"(?:是否合规|禁止使用|禁止.*规定|哪些话不能说|禁止说什么)"),
        re.compile(r"(?:合规|禁止|不得|严禁|允许|不能说)"),
    ),
    (
        re.compile(r"必须使用"),
        re.compile(r"必须使用"),
    ),
    (
        re.compile(r"(?:记录凭证|(?:怎么|如何).*(?:确认|核实|验证)|有没有.*凭证)"),
        re.compile(r"(?:记录|凭证|核实|验证)"),
    ),
    (
        re.compile(r"(?:登录).{0,16}(?:依据|凭证|信号|识别方式)|Token|会话状态"),
        re.compile(r"(?:会话|账号|凭证|标识|身份验证|token|session)", re.IGNORECASE),
    ),
)


def _compact(text: str) -> str:
    return re.sub(r"[\s，,。；;：:（）()【】\[\]{}<>《》‘’“”'\"]+", "", str(text or "")).lower()


def _clean_reference(reference_text: str) -> str:
    reference = str(reference_text or "").strip()
    return "" if not reference or _EMPTY_REFERENCE_RE.match(reference) else reference


def _source_lines(source_text: str, reference_text: str) -> List[str]:
    """Return source-backed answer units, preserving complete business clauses."""
    evidence = "\n".join(
        part
        for part in (str(source_text or ""), _clean_reference(reference_text))
        if part.strip()
    )
    output: List[str] = []
    seen: set[str] = set()
    for raw_line in evidence.splitlines():
        line = raw_line.strip()
        if not line or _EMPTY_REFERENCE_RE.match(line):
            continue
        if re.match(r"^\s*#\s*(?:procedure|refer[ea]nce\s*file)\b", line, re.IGNORECASE):
            continue
        value = _SOURCE_PREFIX_RE.sub("", line).strip()
        if len(_compact(value)) < 6:
            continue
        if value.endswith(("：", ":")):
            continue
        if re.fullmatch(r"[^，,。；;：:]{2,30}(?:流程|阶段|环节)", value):
            continue
        compact_value = _compact(value)
        if compact_value not in seen:
            seen.add(compact_value)
            output.append(value)
    return output


def _question_probe(question: str) -> str:
    """Strip interrogative noise; keep only generic response-verb normalization."""
    probe = _QUESTION_NOISE_RE.sub("", str(question or ""))
    probe = re.sub(r"(?:不是|并非)", "非", probe)
    probe = re.sub(r"(?:来办|来做|去办)", "", probe)
    # Existential absence only (不是「有没有」); keep as bare zero cue, avoid gluing「不存在」.
    probe = re.sub(r"(?<!有)没有", " =0 ", probe)
    probe = re.sub(r"(?:怎样|怎么|如何)(?:回应|回复)", "告知", probe)
    probe = re.sub(r"(?:系统应如何响应|应如何处理|怎么处理)", "告知", probe)
    return probe.strip(" ，,。；;：:（）()？?")


def _constraint_atoms(text: str) -> Set[Tuple[str, str]]:
    """Extract (noun, number) comparison atoms, e.g. 数量=0 / 数量等于0."""
    atoms: Set[Tuple[str, str]] = set()
    for match in _CONSTRAINT_RE.finditer(str(text or "")):
        noun = _compact(match.group(1))
        number = match.group(2)
        if not noun or not number:
            continue
        atoms.add((noun, number))
        if len(noun) >= 2:
            atoms.add((noun[-2:], number))
    return atoms


def _constraint_bonus(question: str, evidence: str) -> float:
    q_atoms = _constraint_atoms(question)
    e_atoms = _constraint_atoms(evidence)
    # Question "没有…" is rewritten to include "=0"; also accept evidence zeros.
    if _ABSENT_ASK_RE.search(question or "") and _ABSENT_EVIDENCE_RE.search(evidence or ""):
        return 0.26
    if not q_atoms or not e_atoms:
        return 0.0
    best = 0.0
    for q_noun, q_num in q_atoms:
        for e_noun, e_num in e_atoms:
            if q_num != e_num:
                continue
            if q_noun == e_noun or q_noun in e_noun or e_noun in q_noun:
                best = max(best, 0.24)
            else:
                best = max(best, 0.10)
    return best


def _polarity_adjustment(question: str, evidence: str) -> float:
    compact_question = _compact(question)
    compact_evidence = _compact(evidence)
    score = 0.0
    # Align explicit「非/不是」polarity; do not treat「=0」as the same signal.
    if "非" in compact_question or "不是" in compact_question:
        if "非" in compact_evidence or "不是" in compact_evidence:
            score += 0.18
        else:
            score -= 0.10
    if _ABSENT_ASK_RE.search(question or ""):
        if re.search(r"(?:=|等于|为)\s*0", evidence or ""):
            score += 0.22
        elif _ABSENT_EVIDENCE_RE.search(evidence or ""):
            score += 0.10
        if _PRESENT_COUNT_RE.search(evidence or ""):
            score -= 0.20
    return score


def _length_penalty(evidence: str) -> float:
    """Long multi-clause lines inflate n-gram hits; prefer concise actionable clauses."""
    length = len(_compact(evidence))
    if length <= 36:
        return 0.0
    return min(0.24, (length - 36) / 280.0)


def _content_noun_bonus(question: str, evidence: str) -> float:
    """Prefer evidence that contains the question's multi-character content nouns."""
    probe = _question_probe(question)
    compact_evidence = _compact(evidence)
    bonus = 0.0
    for noun in re.findall(r"[\u4e00-\u9fff]{2,12}", probe):
        compact_noun = _compact(noun)
        if len(compact_noun) < 2 or compact_noun not in compact_evidence:
            continue
        if len(compact_noun) >= 4:
            bonus = max(bonus, 0.12)
        elif len(compact_noun) == 3:
            bonus = max(bonus, 0.07)
        else:
            bonus = max(bonus, 0.05)
    return bonus


def _evidence_score(question: str, evidence: str) -> float:
    probe = _question_probe(question)
    probe_grams = text_ngrams(probe)
    evidence_grams = text_ngrams(evidence)
    if not probe_grams or not evidence_grams:
        return 0.0
    coverage = containment(probe_grams, evidence_grams)
    reverse = containment(evidence_grams, probe_grams)
    compact_probe = _compact(probe)
    compact_evidence = _compact(evidence)
    matcher = SequenceMatcher(None, compact_probe, compact_evidence)
    sequence = matcher.ratio()
    longest = matcher.find_longest_match().size
    anchor_bonus = 0.15 if longest >= 6 else (0.07 if longest >= 4 else 0.0)
    quote_bonus = 0.0
    for quoted in _QUOTED_RE.findall(question or ""):
        if _compact(quoted) and _compact(quoted) in compact_evidence:
            quote_bonus = max(quote_bonus, 0.18)
    if _SCRIPT_ASK_RE.search(question or ""):
        for quoted in _QUOTED_RE.findall(evidence or ""):
            quoted_cov = containment(probe_grams, text_ngrams(quoted))
            quoted_longest = SequenceMatcher(
                None, compact_probe, _compact(quoted)
            ).find_longest_match().size
            if quoted_cov >= 0.18 or quoted_longest >= 4:
                quote_bonus = max(quote_bonus, 0.10)
                break
    action_bonus = 0.08 if _ACTION_EVIDENCE_RE.search(evidence) else 0.0
    return (
        coverage * 0.62
        + reverse * 0.10
        + sequence * 0.16
        + quote_bonus
        + action_bonus
        + anchor_bonus
        + _constraint_bonus(question, evidence)
        + _polarity_adjustment(question, evidence)
        + _content_noun_bonus(question, evidence)
        - _length_penalty(evidence)
    )


def _answers_requested_detail(question: str, evidence: str) -> bool:
    """Reject topical near-misses when the question asks for a detail kind absent in evidence."""
    return all(
        not trigger.search(question) or required.search(evidence)
        for trigger, required in _DETAIL_KINDS
    )


def _split_answer_units(text: str, *, max_chars: int = _MAX_ANSWER_CHARS) -> List[str]:
    """Split a source line into complete, reviewable answer units."""
    value = str(text or "").strip()
    if not value:
        return []
    parts = [part.strip(" ，,、") for part in _CLAUSE_SPLIT_RE.split(value) if part.strip(" ，,、")]
    if not parts:
        parts = [value]
    units: List[str] = []
    for part in parts:
        if len(_compact(part)) < 6:
            continue
        if len(part) <= max_chars:
            units.append(part)
            continue
        # Oversized clause: keep a head window ending at a natural break when possible.
        window = part[:max_chars]
        cut = max(window.rfind(ch) for ch in "，,、 ")
        units.append(window[: cut + 1].strip(" ，,、") if cut >= max_chars // 2 else window.rstrip())
    if not units:
        return [value[:max_chars].rstrip()]
    # Keep the whole line only when it is already short and not multi-clause.
    if len(value) <= max_chars and len(parts) == 1 and value not in units:
        units.append(value)
    return units


def _comma_window_units(text: str, *, max_chars: int = _MAX_ANSWER_CHARS) -> List[str]:
    """Expose local clauses from flat comma-delimited SOP prose without losing list items."""
    value = str(text or "").strip()
    fragments = [part.strip(" ，,、") for part in re.split(r"[，,]", value) if part.strip(" ，,、")]
    if len(fragments) < 3:
        return []
    units: List[str] = []
    seen: set[str] = set()
    for width in range(1, min(4, len(fragments)) + 1):
        for start in range(0, len(fragments) - width + 1):
            unit = "，".join(fragments[start : start + width]).strip()
            key = _compact(unit)
            if len(key) < 6 or len(unit) > max_chars or key in seen:
                continue
            seen.add(key)
            units.append(unit)
    return units


def _answer_units(source_text: str, reference_text: str = "") -> List[str]:
    """Source-backed answer candidates, preferring complete clauses."""
    output: List[str] = []
    seen: set[str] = set()
    for line in _source_lines(source_text, reference_text):
        candidates = _split_answer_units(line)
        if len(_compact(line)) > 48 and re.search(r"[，,]", line):
            candidates.extend(_comma_window_units(line))
        for unit in candidates:
            key = _compact(unit)
            if not key or key in seen:
                continue
            seen.add(key)
            output.append(unit)
    return output


def _finalize_answer(question: str, answer: str, *, max_chars: int = _MAX_ANSWER_CHARS) -> str:
    """Ensure the returned answer stays within the review length budget."""
    text = str(answer or "").strip()
    if not text or len(text) <= max_chars:
        return text
    units = _split_answer_units(text, max_chars=max_chars)
    if not units:
        return text[:max_chars].rstrip()
    ranked = sorted(
        ((_evidence_score(question, unit), unit) for unit in units),
        key=lambda item: (item[0], -len(_compact(item[1]))),
        reverse=True,
    )
    best = ranked[0][1]
    return best if len(best) <= max_chars else best[:max_chars].rstrip()


def _rank_source_lines(
    question: str,
    *,
    source_text: str,
    reference_text: str = "",
    require_detail_kind: bool = True,
) -> List[Tuple[float, str]]:
    lines = _answer_units(source_text, reference_text)
    eligible = [
        line
        for line in lines
        if (not require_detail_kind or _answers_requested_detail(question, line))
        and _ACTION_EVIDENCE_RE.search(line)
    ]
    ranked = sorted(
        ((_evidence_score(question, line), line) for line in eligible),
        # Prefer higher score, then shorter answers for reviewability.
        key=lambda item: (item[0], -len(_compact(item[1]))),
        reverse=True,
    )
    return ranked


def infer_answer_from_source(
    question: str,
    *,
    source_text: str,
    reference_text: str = "",
) -> str:
    """Extract a high-confidence answer verbatim from SOP/reference evidence."""
    if len(_compact(question)) < 6:
        return ""
    ranked = _rank_source_lines(
        question,
        source_text=source_text,
        reference_text=reference_text,
        require_detail_kind=True,
    )
    if not ranked:
        return ""
    best_score, best = ranked[0]
    second_score = ranked[1][0] if len(ranked) > 1 else 0.0
    if best_score < 0.22:
        return ""
    if best_score < 0.34 and best_score - second_score < 0.04:
        return ""
    return best


def recommend_related_source_answer(
    question: str,
    *,
    source_text: str,
    reference_text: str = "",
    require_minimum_overlap: bool = True,
) -> str:
    """Best-effort related SOP clause for human review when strict grounding fails.

    Still returns only verbatim source text (never industry invention). Detail-kind
    gates are relaxed so gap questions can surface the nearest actionable clause.
    When ``require_minimum_overlap`` is false, always return the top-ranked clause
    so API payloads can guarantee every question has a recommended answer.
    """
    if len(_compact(question)) < 6:
        return ""
    ranked = _rank_source_lines(
        question,
        source_text=source_text,
        reference_text=reference_text,
        require_detail_kind=False,
    )
    if not ranked:
        # Last resort: any actionable concise unit, then any unit.
        lines = [
            line
            for line in _answer_units(source_text, reference_text)
            if _ACTION_EVIDENCE_RE.search(line)
        ] or _answer_units(source_text, reference_text)
        return _finalize_answer(question, lines[0]) if lines else ""
    best_score, best = ranked[0]
    if not require_minimum_overlap:
        return _finalize_answer(question, best)
    second_score = ranked[1][0] if len(ranked) > 1 else 0.0
    if best_score < 0.12:
        return ""
    # Require real topical overlap; avoid dumping a high-bonus unrelated clause.
    probe = _question_probe(question)
    probe_grams = text_ngrams(probe)
    best_grams = text_ngrams(best)
    coverage = containment(probe_grams, best_grams)
    shared = len(probe_grams & best_grams)
    longest = SequenceMatcher(None, _compact(probe), _compact(best)).find_longest_match().size
    if coverage < 0.08 and longest < 2 and shared < 2:
        return ""
    # Tight races: keep only when the winner has clear lexical overlap with the question.
    if best_score < 0.22 and best_score - second_score < 0.015 and shared < 3 and longest < 2:
        return ""
    return _finalize_answer(question, best)


def is_adequate_source_answer(question: str, answer: str) -> bool:
    """Whether a source-derived answer is topically adequate for the question."""
    text = str(answer or "").strip()
    if len(_compact(text)) < 6:
        return False
    probe = _question_probe(question)
    probe_grams = text_ngrams(probe)
    answer_grams = text_ngrams(text)
    if not probe_grams or not answer_grams:
        return False
    coverage = containment(probe_grams, answer_grams)
    longest = SequenceMatcher(None, _compact(probe), _compact(text)).find_longest_match().size
    # Long questions usually contain several requested aspects. A short source clause
    # that only matches one aspect must not be presented as a complete sourced answer.
    if len(_compact(question)) >= 36 and coverage < 0.28:
        return False
    if _constraint_bonus(question, text) >= 0.20:
        return True
    if _polarity_adjustment(question, text) >= 0.14 and (coverage >= 0.10 or longest >= 3):
        return True
    return coverage >= 0.14 or longest >= 4


def ensure_every_question_has_answer(
    questions: List[Dict[str, Any]] | None,
    *,
    source_text: str,
    reference_text: str = "",
) -> List[Dict[str, Any]]:
    """Finalize grounded answers; leave genuine gaps empty for LLM fill upstream."""
    _ = (source_text, reference_text)  # retained for call-site compatibility
    output = [dict(item) for item in (questions or []) if isinstance(item, dict)]
    for item in output:
        question = str(item.get("question") or "")
        current = str(item.get("answer") or "").strip()
        if not current:
            continue
        finalized = _finalize_answer(question, current)
        item["answer"] = finalized if is_adequate_source_answer(question, finalized) else ""
    return output


def ground_prefilled_answer(
    question: str,
    answer: str,
    *,
    source_text: str,
    reference_text: str = "",
    allow_related_recommendation: bool = False,
) -> str:
    """Return an answer supported by SOP/reference evidence.

    By default only high-confidence grounded answers are kept. When
    ``allow_related_recommendation`` is true, a related source clause may be used
    only if topical overlap is adequate; otherwise return empty for LLM inference.
    Answers are condensed to at most 100 characters for review.
    """
    candidate = str(answer or "").strip()
    reference = _clean_reference(reference_text)
    evidence = "\n".join(part for part in (str(source_text or ""), reference) if part.strip())
    compact_candidate = _compact(candidate)
    compact_evidence = _compact(evidence)
    selected = ""
    if (
        len(compact_candidate) >= 4
        and compact_candidate in compact_evidence
        and _COMPLETE_ANSWER_RE.search(candidate)
        and _answers_requested_detail(question, candidate)
        and is_adequate_source_answer(question, candidate)
    ):
        selected = candidate
        if len(compact_candidate) > 72 and len(re.findall(r"[，,]", candidate)) >= 2:
            concise = infer_answer_from_source(
                question,
                source_text=source_text,
                reference_text=reference,
            )
            if (
                concise
                and len(_compact(concise)) < len(compact_candidate)
                and is_adequate_source_answer(question, concise)
            ):
                selected = concise
    else:
        grounded = infer_answer_from_source(
            question,
            source_text=source_text,
            reference_text=reference,
        )
        if grounded and is_adequate_source_answer(question, grounded):
            selected = grounded
        elif allow_related_recommendation:
            related = recommend_related_source_answer(
                question,
                source_text=source_text,
                reference_text=reference,
                require_minimum_overlap=True,
            )
            if related and is_adequate_source_answer(question, related):
                selected = related
    return _finalize_answer(question, selected) if selected else ""


def ground_clarification_questions(
    questions: List[Dict[str, Any]] | None,
    *,
    source_text: str,
    reference_text: str = "",
    allow_related_recommendation: bool = False,
) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    for raw in questions or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        item["answer"] = ground_prefilled_answer(
            str(item.get("question") or ""),
            str(item.get("answer") or item.get("suggested_answer") or item.get("suggestedAnswer") or ""),
            source_text=source_text,
            reference_text=reference_text,
            allow_related_recommendation=allow_related_recommendation,
        )
        output.append(item)
    return output


def _confirmation_question(evidence: str) -> str:
    """Turn a source condition/action clause into a concise review question."""
    value = str(evidence or "").strip()
    condition = ""
    patterns = (
        r"^(?:若|如果|当)(?P<condition>.+?)(?:，?则|，?那么|时[，,])",
        r"^(?P<condition>.+?)(?:时|的情况下)[，,]",
        r"^(?P<condition>.+?)[，,](?=(?:直接|不再|继续|告知|询问|提示|进入|礼貌|发起|引导))",
    )
    for pattern in patterns:
        match = re.search(pattern, value)
        if match:
            condition = match.group("condition").strip(" ，,。；;：:")
            break
    condition = re.sub(r"^(?:若|如果|当)", "", condition).strip()
    compact_condition = _compact(condition)
    if not 4 <= len(compact_condition) <= 70:
        return ""
    if re.search(r"[\u3400-\u9fff]", condition):
        return f"当{condition}时，应如何处理？"
    return f"How should the agent proceed when {condition}?"


def ensure_source_answer_coverage(
    questions: List[Dict[str, Any]] | None,
    *,
    source_text: str,
    reference_text: str = "",
    target_count: int = 2,
) -> List[Dict[str, Any]]:
    """Keep a useful mix of source confirmations and genuine unanswered gaps.

    Step2 primarily asks about missing policy, so a compliant model can naturally
    return an all-empty answer set. Replace only enough unanswered tail items with
    deterministic source-confirmation questions to make the review payload useful.
    Answers remain verbatim source clauses and never come from industry inference.
    """
    output = [dict(item) for item in (questions or []) if isinstance(item, dict)]
    target = max(0, min(int(target_count), len(output)))
    answered = sum(1 for item in output if str(item.get("answer") or "").strip())
    needed = target - answered
    if needed <= 0:
        return output

    existing_questions = {_compact(str(item.get("question") or "")) for item in output}
    confirmations: List[Dict[str, str]] = []
    evidence_lines = _source_lines(source_text, reference_text)
    for max_length in (180, 320):
        for evidence in evidence_lines:
            if len(evidence) > max_length or not _ACTION_EVIDENCE_RE.search(evidence):
                continue
            question = _confirmation_question(evidence)
            question_key = _compact(question)
            if not question or question_key in existing_questions:
                continue
            answer = ground_prefilled_answer(
                question,
                evidence,
                source_text=source_text,
                reference_text=reference_text,
            )
            if not answer:
                continue
            confirmations.append({"question": question, "answer": answer})
            existing_questions.add(question_key)
            if len(confirmations) >= needed:
                break
        if len(confirmations) >= needed:
            break

    blank_indexes = [
        index
        for index, item in enumerate(output)
        if not str(item.get("answer") or "").strip()
    ]
    for index, confirmation in zip(reversed(blank_indexes), confirmations):
        output[index] = confirmation
    return output


__all__ = [
    "ensure_every_question_has_answer",
    "ensure_source_answer_coverage",
    "ground_clarification_questions",
    "ground_prefilled_answer",
    "infer_answer_from_source",
    "is_adequate_source_answer",
    "recommend_related_source_answer",
]
