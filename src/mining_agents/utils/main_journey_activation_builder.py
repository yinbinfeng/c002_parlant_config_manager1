#!/usr/bin/env python3
"""Main journey activation: SOP-driven rule baseline + DR context + LLM synthesis."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from json_repair import repair_json

from .business_text_utils import dedupe_business_text, is_low_signal_clarification_answer
from .language_utils import is_english_language
from .logger import logger
from .parlant_journey_shape import _build_main_journey_activation_condition, _first_sentence

_FORBIDDEN_SUBSTRINGS = (
    "主干节点「node_",
    "sop_states",
    "单点支线",
    "与「",
    "一致的主流程办理相关业务",
)


def _activation_max_condition_len(primary_language: str, cfg: Optional[Dict[str, Any]] = None) -> int:
    block = cfg if isinstance(cfg, dict) else {}
    if is_english_language(primary_language):
        return int(block.get("max_condition_chars_en") or 280)
    return int(block.get("max_condition_chars_zh") or 220)


def _load_prompt(name: str) -> str:
    p = Path(__file__).resolve().parents[1] / "prompts" / name
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def _is_machine_state_label(label: str) -> bool:
    s = str(label or "").strip()
    return bool(re.match(r"^(branch_state|edge_state|node)_\d+$", s, flags=re.IGNORECASE))


def summarize_sop_states_for_activation(journey: Dict[str, Any]) -> Dict[str, Any]:
    phrases: List[str] = []
    for st in journey.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        raw_name = str(st.get("state_name") or "").strip()
        name = (
            ""
            if _is_machine_state_label(raw_name)
            else _first_sentence(raw_name, max_len=40)
        )
        inst = _first_sentence(str(st.get("instruction") or ""), max_len=48)
        pick = name or inst
        if pick:
            if not any(_norm_text(p) == _norm_text(pick) for p in phrases):
                phrases.append(pick)
    return {
        "phrases": phrases[:6],
        "flow_summary": " → ".join(phrases[:6]),
    }


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def _compress_business_label(business_desc: str, business_scenario: str, *, max_len: int = 36) -> str:
    raw = dedupe_business_text(business_desc, business_scenario)
    if not raw:
        return "客户服务"
    parts = re.split(r"[。；;]", raw)
    label = (parts[0] if parts else raw).strip()
    label = re.sub(r"[。]{2,}", "。", label)
    return label[:max_len].strip() or "客户服务"


def _clarification_examples(clarification_items: List[Dict[str, Any]], *, max_n: int = 4) -> List[str]:
    out: List[str] = []
    for item in clarification_items or []:
        if not isinstance(item, dict):
            continue
        ans = str(item.get("answer") or "").strip()
        if not ans or is_low_signal_clarification_answer(ans):
            continue
        snippet = _first_sentence(ans, max_len=48)
        if snippet and snippet not in out:
            out.append(snippet)
        if len(out) >= max_n:
            break
    return out


def _customer_utterance_from_trigger(text: str, *, primary_language: str) -> str:
    """Turn a planner-side trigger statement into a short customer utterance."""
    value = _first_sentence(str(text or ""), max_len=96).strip(" ：:，,。.!！?？\"'“”")
    if not value:
        return ""
    if is_english_language(primary_language):
        if re.match(r"^(?:i|i'm|i’d|i'd|my|please|can|could|would|how|why|what)\b", value, re.I):
            return value
        value = re.sub(
            r"^(?:when\s+)?(?:the\s+)?customer\s+(?:asks?|needs?|wants?|calls?)(?:\s+about|\s+for|\s+to)?\s*",
            "",
            value,
            flags=re.I,
        )
        value = re.sub(
            r"\s+(?:should\s+)?(?:enter|activate|trigger)(?:s)?\s+(?:the\s+)?(?:main\s+)?(?:journey|flow|process).*$",
            "",
            value,
            flags=re.I,
        ).strip(" .")
        return f"I need help with {value}." if value else ""

    if re.match(r"^(?:我|我的|请|麻烦|能否|能不能|可以|怎么|为什么|想|要|帮我)", value):
        return value
    if value.startswith("系统"):
        issue = re.sub(r"^系统(?:返回|显示|提示)?", "", value).strip()
        return f"我遇到了{issue}" if issue else "我遇到了系统问题"
    value = re.sub(r"^(?:当)?(?:用户|客户)(?:主动)?(?:呼入|来电|致电)?(?:来)?", "", value)
    value = re.sub(r"^(?:表示|提出|反馈|询问)", "", value)
    value = re.sub(r"^处于(.+?)用例", r"想办理\1", value)
    value = re.sub(r"^处于(.+?)业务场景(?:时)?", r"想办理\1", value)
    value = re.sub(
        r"(?:时)?(?:可|应|需要)?(?:进入|触发|激活|适用)(?:线上|本|该|完整|主)?[^，。；]*流程.*$",
        "",
        value,
    )
    value = re.sub(r"(?:时)?[，,]?(?:应|可|需要)?$", "", value).strip()
    value = re.sub(r"(?:或|和|以及|并且)$", "", value).strip()
    value = re.sub(r"^咨询或(?:表达)?(.+?)意向$", r"想咨询或\1", value)
    value = re.sub(r"^咨询或(?:希望|想要)(.+)$", r"想咨询或\1", value)
    value = re.sub(r"^(?:agent|坐席|客服)(?:需要)?确认", "咨询", value, flags=re.I)
    value = value.replace("并提供库存与价格", "库存和价格")
    value = value.strip(" ：:，,。.!！?？\"'“”")
    if not value:
        return ""
    if value.startswith(("无法", "不能", "没有", "不想", "不愿", "遇到", "发现")):
        return f"我{value}"
    if value.startswith(("想", "要", "咨询", "了解", "办理", "购买", "查询", "确认")):
        return f"我{value}"
    return f"我想咨询一下{value}"


def _is_customer_utterance(text: str, *, primary_language: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    if is_english_language(primary_language):
        return bool(
            re.match(
                r"^(?:i|i'm|i’d|i'd|my|please|can|could|would|how|why|what)\b",
                value,
                re.I,
            )
        )
    if re.match(r"^(?:用户|客户|坐席|客服|系统|流程|当客户|当用户)", value):
        return False
    return bool(
        re.match(r"^(?:我|我的|请|麻烦|能否|能不能|可以|怎么|为什么|想|要|帮我)", value)
    )


_ZH_DANGLING_EXAMPLE_END_RE = re.compile(
    r"(?:或|和|以及|并且|如果|若|当|时|则|应|可|需要|相关|关于|进入|触发|激活)[，,：:]?$"
)
_ZH_PLANNER_EXAMPLE_RE = re.compile(
    r"(?:进入|触发|激活|适用)(?:本|该|完整|主)?(?:购买|服务)?流程|"
    r"(?:业务场景|适用场景|用例)"
)
_EN_DANGLING_EXAMPLE_END_RE = re.compile(
    r"\b(?:and|or|when|if|then|should|must|need(?:s)?\s+to|enter|trigger|activate|about|with|for|to|the|a|an)$",
    re.I,
)
_EN_PLANNER_EXAMPLE_RE = re.compile(
    r"\b(?:enter|trigger|activate)\s+(?:the\s+)?(?:main\s+)?(?:journey|flow|process)\b",
    re.I,
)


def _is_complete_customer_example(text: str, *, primary_language: str) -> bool:
    """Reject planner prose, hard truncation, and dangling customer fragments."""
    value = str(text or "").strip()
    if not _is_customer_utterance(value, primary_language=primary_language):
        return False
    if "…" in value or value.endswith("..."):
        return False
    for left, right in (("“", "”"), ("「", "」"), ("(", ")"), ("（", "）")):
        if value.count(left) != value.count(right):
            return False
    if is_english_language(primary_language):
        words = re.findall(r"[A-Za-z0-9']+", value)
        return 3 <= len(words) <= 28 and not (
            _EN_DANGLING_EXAMPLE_END_RE.search(value.rstrip(" .!?"))
            or _EN_PLANNER_EXAMPLE_RE.search(value)
        )
    compact = value.rstrip("。！？!? ")
    return 4 <= len(compact) <= 80 and not (
        _ZH_DANGLING_EXAMPLE_END_RE.search(compact)
        or _ZH_PLANNER_EXAMPLE_RE.search(compact)
    )


def _direct_customer_examples_from_triggers(
    journey_triggers: Optional[List[Any]],
    *,
    primary_language: str,
    field: str = "trigger_examples",
    max_n: int = 8,
) -> List[str]:
    """Use planner-provided utterances directly; never character-truncate them."""
    out: List[str] = []
    for trigger in journey_triggers or []:
        if not isinstance(trigger, dict):
            continue
        raw_examples = trigger.get(field) or []
        if not isinstance(raw_examples, list):
            raw_examples = [raw_examples]
        for raw in raw_examples:
            value = " ".join(str(raw or "").split()).strip()
            if not value or len(value) > 120:
                continue
            candidate = value
            if not _is_customer_utterance(candidate, primary_language=primary_language):
                candidate = _customer_utterance_from_trigger(
                    candidate, primary_language=primary_language
                )
            if (
                candidate
                and _is_complete_customer_example(
                    candidate, primary_language=primary_language
                )
                and not any(_norm_text(item) == _norm_text(candidate) for item in out)
            ):
                out.append(candidate)
    return out[:max_n]


def _examples_from_sop_phrases(phrases: List[str], *, primary_language: str) -> List[str]:
    """Rule 兜底：仅从主路径短语派生例句，不依赖行业词典。"""
    if not phrases:
        if is_english_language(primary_language):
            return [
                "I need help completing the full service process.",
                "Can you walk me through the main steps?",
            ]
        return ["我想按完整流程办理", "请帮我继续主流程上的事"]

    out: List[str] = []
    for p in phrases[:4]:
        short = _first_sentence(p, max_len=32)
        if not short:
            continue
        candidate = _customer_utterance_from_trigger(
            short, primary_language=primary_language
        )
        if (
            candidate not in out
            and _is_complete_customer_example(
                candidate, primary_language=primary_language
            )
        ):
            out.append(candidate)
        if len(out) >= 4:
            break
    fallback_examples = (
        ["I need help with this request.", "Can you guide me through the process?"]
        if is_english_language(primary_language)
        else ["我想办理这项业务", "请帮我按完整流程处理"]
    )
    for fallback in fallback_examples:
        if len(out) >= 2:
            break
        if fallback not in out:
            out.append(fallback)
    return out[:4]


def _customer_example_variants(
    example: str, *, primary_language: str
) -> List[str]:
    value = str(example or "").strip().rstrip("。.!！?？")
    if not value:
        return []
    if is_english_language(primary_language):
        help_match = re.match(r"^I need help with\s+(.+)$", value, re.I)
        if help_match:
            subject = str(help_match.group(1) or "").strip(" .")
            return [
                f"Can you help me with {subject}?",
                f"Please help me with {subject}.",
            ]
        action_match = re.match(r"^I (?:want to|would like to)\s+(.+)$", value, re.I)
        if action_match:
            action = str(action_match.group(1) or "").strip(" .")
            return [
                f"Can you help me {action}?",
                f"Please help me {action}.",
            ]
        request_match = re.match(r"^Can you\s+(.+?)[?]?$", value, re.I)
        if request_match:
            request = str(request_match.group(1) or "").strip(" .?")
            return [f"Could you {request}?", f"Please {request}."]
        return []

    variants: List[str] = []
    transformations = (
        (r"^我想咨询(?:一下)?", "我想了解"),
        (r"^我想咨询(?:一下)?", "请帮我介绍一下"),
        (r"^我想咨询(?:一下)?", "能帮我解答一下"),
        (r"^我咨询", "我想了解"),
        (r"^我想了解", "请帮我介绍一下"),
        (r"^请帮我查询", "我想查一下"),
        (r"^请帮我查询", "麻烦帮我确认"),
        (r"^请帮我查询", "能帮我看看"),
        (r"^我想买", "请帮我确认"),
        (r"^我想购买", "请帮我确认"),
        (r"^我购买", "我想购买"),
        (r"^我想办理", "请帮我办理"),
        (r"^我想查询", "请帮我查询"),
        (r"^我需要", "请帮我处理"),
    )
    for pattern, replacement in transformations:
        if re.search(pattern, value):
            candidate = re.sub(pattern, replacement, value, count=1)
            if pattern == r"^我想购买" and not candidate.endswith("是否可以买"):
                candidate += "是否可以买"
            variants.append(candidate)
    return variants


def build_rich_trigger_examples(
    examples: List[str],
    *,
    journey: Dict[str, Any],
    primary_language: str,
    additional_examples: Optional[List[str]] = None,
    max_n: int = 8,
) -> List[str]:
    """Build a richer, complete example set for sop_description."""
    out: List[str] = []

    def add(candidate: Any) -> None:
        value = " ".join(str(candidate or "").split()).strip()
        if not value or not _is_complete_customer_example(
            value, primary_language=primary_language
        ):
            return
        if any(_norm_text(item) == _norm_text(value) for item in out):
            return
        out.append(value)

    for item in examples or []:
        add(item)
    for item in additional_examples or []:
        add(item)

    target = min(max_n, max(5, len(examples or []) + 2))
    source_snapshot = list(out)
    for item in source_snapshot:
        for variant in _customer_example_variants(
            item, primary_language=primary_language
        ):
            add(variant)
            if len(out) >= target:
                return out[:max_n]

    phrases = summarize_sop_states_for_activation(journey).get("phrases") or []
    for item in _examples_from_sop_phrases(phrases, primary_language=primary_language):
        add(item)
        if len(out) >= target:
            return out[:max_n]

    source_snapshot = list(out)
    for item in source_snapshot:
        for variant in _customer_example_variants(
            item, primary_language=primary_language
        ):
            add(variant)
            if len(out) >= target:
                return out[:max_n]

    fallbacks = (
        [
            "I need help with this request.",
            "Can you guide me through the full process?",
            "Please help me complete these steps.",
        ]
        if is_english_language(primary_language)
        else [
            "我想咨询这项业务的具体办理方式",
            "请帮我确认接下来需要完成哪些步骤",
            "我想按完整流程继续办理这项业务",
        ]
    )
    for item in fallbacks:
        add(item)
        if len(out) >= target:
            break
    return out[:max_n]


def _journey_trigger_texts(journey_triggers: Optional[List[Any]]) -> List[str]:
    out: List[str] = []
    for raw in journey_triggers or []:
        if isinstance(raw, dict):
            text = str(raw.get("content") or raw.get("trigger") or "").strip()
        else:
            text = str(raw or "").strip()
        text = _first_sentence(text, max_len=64)
        if text and not any(_norm_text(item) == _norm_text(text) for item in out):
            out.append(text)
        if len(out) >= 4:
            break
    return out


def build_rule_based_main_activation(
    *,
    journey: Dict[str, Any],
    business_desc: str = "",
    business_scenario: str = "",
    global_objective: str = "",
    core_goal: str = "",
    primary_language: str = "zh-CN",
    clarification_items: Optional[List[Dict[str, Any]]] = None,
    journey_triggers: Optional[List[Any]] = None,
) -> Tuple[str, List[str], Dict[str, Any]]:
    summary = summarize_sop_states_for_activation(journey)
    phrases = summary.get("phrases") or []
    label = _compress_business_label(business_desc, business_scenario)
    trigger_texts = _journey_trigger_texts(journey_triggers)

    if trigger_texts:
        trigger_summary = " / ".join(trigger_texts[:2])
        if is_english_language(primary_language):
            condition = (
                f"Activate the full main journey when the customer asks about "
                f"{trigger_summary}."
            )
        else:
            condition = f"当客户表达“{trigger_summary}”相关诉求并需要完整处理时，激活本主流程。"
    elif phrases:
        short_phrases = []
        for p in phrases[:4]:
            sp = _first_sentence(p, max_len=28)
            if sp and sp not in short_phrases:
                short_phrases.append(sp)
        core_path = (
            ", ".join(short_phrases[:4])
            if is_english_language(primary_language)
            else "、".join(short_phrases if short_phrases else phrases[:4])
        )
        if is_english_language(primary_language):
            condition = (
                f"When a customer engages for {label}, the full main journey applies "
                f"and covers: {core_path}."
            )
        else:
            condition = (
                f"客户就{label}发起服务请求且需走完整主流程时，"
                f"主路径包括{core_path}。"
            )
    else:
        condition = _build_main_journey_activation_condition(
            main_journey_name=str(journey.get("sop_title") or "main_main"),
            business_desc=business_desc,
            business_scenario=business_scenario,
            global_objective=global_objective,
            core_goal=core_goal,
            primary_language=primary_language,
        )

    direct_examples = _direct_customer_examples_from_triggers(
        journey_triggers, primary_language=primary_language
    )
    direct_description_examples = _direct_customer_examples_from_triggers(
        journey_triggers,
        primary_language=primary_language,
        field="description_examples",
        max_n=8,
    )
    converted_examples = [
        utterance
        for utterance in (
            _customer_utterance_from_trigger(item, primary_language=primary_language)
            for item in trigger_texts[:4]
        )
        if utterance
        and _is_complete_customer_example(
            utterance, primary_language=primary_language
        )
    ]
    examples: List[str] = []
    for item in [*direct_examples, *converted_examples]:
        if not any(_norm_text(existing) == _norm_text(item) for existing in examples):
            examples.append(item)
    if not examples:
        examples = _examples_from_sop_phrases(phrases, primary_language=primary_language)
    elif len(examples) < 2:
        examples.extend(
            item
            for item in _examples_from_sop_phrases(
                phrases, primary_language=primary_language
            )
            if item not in examples
        )
    meta = {
        "source": "rule",
        "phrases": phrases,
        "business_label": label,
        "journey_triggers_used": trigger_texts,
        "description_examples": build_rich_trigger_examples(
            examples[:4],
            journey=journey,
            primary_language=primary_language,
            additional_examples=[*direct_description_examples, *examples[4:]],
        ),
    }
    return condition, examples[:4], meta


def validate_activation_output(
    *,
    condition: str,
    examples: List[str],
    sop_phrases: Optional[List[str]] = None,
    business_desc: str = "",
    primary_language: str = "zh-CN",
    activation_cfg: Optional[Dict[str, Any]] = None,
    reasoning: str = "",
    require_reasoning: bool = False,
) -> Tuple[bool, List[str]]:
    """仅做格式与泄露校验；语义覆盖由 LLM reasoning + prompt 负责。"""
    del sop_phrases  # 保留参数以兼容既有调用方
    issues: List[str] = []
    text = str(condition or "").strip()
    max_len = _activation_max_condition_len(primary_language, activation_cfg)
    if not text or len(text) < 20:
        issues.append("condition_too_short")
    if len(text) > max_len:
        issues.append("condition_too_long")
    for bad in _FORBIDDEN_SUBSTRINGS:
        if bad in text:
            issues.append(f"forbidden:{bad}")
    bd = dedupe_business_text(business_desc)[:80]
    if bd and bd in text:
        issues.append("raw_business_desc_pasted")

    if require_reasoning:
        min_reasoning = int((activation_cfg or {}).get("min_reasoning_chars") or 40)
        if min_reasoning > 0 and len(str(reasoning or "").strip()) < min_reasoning:
            issues.append("reasoning_too_short")

    ex = [str(x).strip() for x in (examples or []) if str(x).strip()]
    if len(ex) < 2:
        issues.append("too_few_examples")
    if len(ex) > 4:
        issues.append("too_many_examples")
    if any(not _is_customer_utterance(item, primary_language=primary_language) for item in ex):
        issues.append("example_not_customer_utterance")
    if any(
        not _is_complete_customer_example(
            item, primary_language=primary_language
        )
        for item in ex
    ):
        issues.append("example_incomplete_or_truncated")

    return (len(issues) == 0), issues


def resolve_reused_deep_research_snippet(
    context: Optional[Dict[str, Any]],
    *,
    max_chars: int = 1000,
    prefer: str = "step3",
) -> str:
    """优先复用管线内已有 DR（Step3/通用 → Step5 → 落盘文件）。"""
    ctx = context if isinstance(context, dict) else {}
    max_n = max(200, int(max_chars or 1000))

    step3_keys = (
        "step3_deep_research_results",
        "deep_research_results",
    )
    step5_keys = ("step5_deep_research_results",)
    if str(prefer or "step3").strip().lower() in ("step5", "reuse_step5"):
        key_order = step5_keys + step3_keys
    else:
        key_order = step3_keys + step5_keys

    for key in key_order:
        text = str(ctx.get(key) or "").strip()
        if text:
            return text[:max_n]

    base_candidates = [
        ctx.get("output_base_dir"),
        ctx.get("output_dir"),
    ]
    # output_dir 常为 step7 子目录，向上找 session 根
    for raw in list(base_candidates):
        try:
            p = Path(str(raw or ""))
            if p.is_dir():
                base_candidates.append(str(p.parent))
                base_candidates.append(str(p.parent.parent))
        except Exception:
            pass

    rel_files = (
        "step3_global_rules_and_glossary/deep_research_results.md",
        "step2_objective_alignment_main_sop/deep_research_results.md",
        "step2_requirement_clarification/deep_research_results.md",
        "deep_research_results.md",
    )
    seen: set[str] = set()
    for base in base_candidates:
        root = str(base or "").strip()
        if not root or root in seen:
            continue
        seen.add(root)
        root_path = Path(root)
        for rel in rel_files:
            fp = root_path / rel
            if not fp.is_file():
                continue
            try:
                text = fp.read_text(encoding="utf-8").strip()
            except Exception:
                text = ""
            if text:
                return text[:max_n]
    return ""


async def fetch_deep_research_for_activation(
    *,
    orchestrator: Any,
    context: Dict[str, Any],
    business_desc: str,
    business_scenario: str,
    main_path_summary: str,
    cfg: Dict[str, Any],
) -> Tuple[str, bool]:
    mode = str(cfg.get("use_deep_research") or "reuse_step3").strip().lower()
    max_chars = int(cfg.get("dr_snippet_max_chars") or 1000)
    if mode in ("off", "false", "0", "no"):
        return "", False

    reuse_modes = (
        "reuse_step3",
        "step3",
        "reuse",
        "reuse_step5",
        "step5",
    )
    if mode in reuse_modes:
        prefer = "step5" if mode in ("reuse_step5", "step5") else "step3"
        snippet = resolve_reused_deep_research_snippet(
            context,
            max_chars=max_chars,
            prefer=prefer,
        )
        if snippet:
            logger.info(
                "Main journey activation DR reused (mode={}, chars={})",
                mode,
                len(snippet),
            )
            return snippet, True
        # 无缓存时降级 fresh，避免激活完全无检索上下文
        logger.info(
            "Main journey activation DR reuse miss (mode={}), falling back to fresh",
            mode,
        )

    tool = None
    if orchestrator and hasattr(orchestrator, "get_tool"):
        try:
            if "deep_research" in (orchestrator.list_tools() or []):
                tool = orchestrator.get_tool("deep_research")
        except Exception:
            tool = None
    if tool is None:
        snippet = resolve_reused_deep_research_snippet(context, max_chars=max_chars, prefer="step3")
        return snippet, bool(snippet)

    biz = dedupe_business_text(business_desc, business_scenario)[:120]
    query = (
        f"客服主流程 Journey 激活场景调研：业务={biz}；"
        f"主路径步骤={main_path_summary[:300]}。"
        "请列出 5～8 条典型用户意图/原话，说明客户何时应进入完整主路径（而非单点处理或提前结束）。"
    )
    try:
        result = str(
            await tool.search(
                query,
                caller_agent="MainJourneyActivationBuilder",
                query_tag="main_journey_activation",
            )
        ).strip()[:max_chars]
        return result, bool(result)
    except Exception as e:
        logger.warning(f"Main journey activation deep research failed: {e}")
        snippet = resolve_reused_deep_research_snippet(context, max_chars=max_chars, prefer="step3")
        return snippet, bool(snippet)


def _language_instruction(primary_language: str) -> str:
    lang = (primary_language or "zh-CN").strip()
    if lang.lower().startswith("en"):
        return (
            "Write reasoning, activation_condition and trigger_examples in English. "
            "Keep activation_condition to one sentence under 200 characters."
        )
    if lang.lower().startswith("ja"):
        return "reasoning、activation_condition、trigger_examples は日本語で書くこと。"
    return "reasoning、activation_condition 与 trigger_examples 使用简体中文。"


def _format_sop_phrases_block(phrases: List[str]) -> str:
    if not phrases:
        return "无"
    return "\n".join(f"- {p}" for p in phrases)


def _parse_llm_activation_payload(parsed: Dict[str, Any]) -> Tuple[str, List[str], str]:
    reasoning = str(parsed.get("reasoning") or "").strip()
    cond = str(parsed.get("activation_condition") or "").strip()
    ex_raw = parsed.get("trigger_examples") or []
    ex = [str(x).strip() for x in ex_raw if str(x).strip()][:4]
    return cond, ex, reasoning


def _format_journey_triggers_block(journey_triggers: Optional[List[Any]]) -> str:
    """journey_triggers 种子（规划层 semantic_routing_map 产出）渲染为 prompt 块。"""
    if not journey_triggers:
        return "无"
    lines: List[str] = []
    for t in journey_triggers[:6]:
        if isinstance(t, dict):
            content = str(t.get("content") or t.get("trigger") or "").strip()
            source = str(t.get("source") or "").strip()
            line = f"- {content}" + (f"（来源：{source}）" if source else "")
            raw_examples = t.get("trigger_examples") or []
            if not isinstance(raw_examples, list):
                raw_examples = [raw_examples]
            examples = [str(item).strip() for item in raw_examples if str(item).strip()]
            if examples:
                line += "；客户原话=" + " / ".join(examples[:4])
        else:
            line = f"- {str(t or '').strip()}"
        if line.strip("- "):
            lines.append(line)
    return "\n".join(lines) if lines else "无"


async def build_main_journey_activation(
    *,
    journey: Dict[str, Any],
    orchestrator: Any,
    business_desc: str = "",
    business_scenario: str = "",
    global_objective: str = "",
    core_goal: str = "",
    primary_language: str = "zh-CN",
    clarification_items: Optional[List[Dict[str, Any]]] = None,
    journey_triggers: Optional[List[Any]] = None,
    context: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = cfg or {}
    ctx = context or {}
    rule_cond, rule_ex, rule_meta = build_rule_based_main_activation(
        journey=journey,
        business_desc=business_desc,
        business_scenario=business_scenario,
        global_objective=global_objective,
        core_goal=core_goal,
        primary_language=primary_language,
        clarification_items=clarification_items,
        journey_triggers=journey_triggers,
    )
    summary = summarize_sop_states_for_activation(journey)
    phrases = summary.get("phrases") or []

    if not bool(cfg.get("use_llm", True)):
        return {
            "activation_condition": rule_cond,
            "trigger_examples": rule_ex,
            "description_examples": list(rule_meta.get("description_examples") or []),
            "meta": {**rule_meta, "dr_used": False},
        }

    dr_snippet, dr_used = await fetch_deep_research_for_activation(
        orchestrator=orchestrator,
        context=ctx,
        business_desc=business_desc,
        business_scenario=business_scenario,
        main_path_summary=str(summary.get("flow_summary") or ""),
        cfg=cfg,
    )

    clar_snip = "\n".join(_clarification_examples(clarification_items or [], max_n=3)) or "无"
    system_prompt = _load_prompt("main_journey_activation_system.txt")
    user_tpl = _load_prompt("main_journey_activation_user.txt")
    if not system_prompt or not user_tpl:
        return {
            "activation_condition": rule_cond,
            "trigger_examples": rule_ex,
            "description_examples": list(rule_meta.get("description_examples") or []),
            "meta": {**rule_meta, "source": "rule", "dr_used": dr_used, "errors": ["prompt_missing"]},
        }

    user_prompt = (
        user_tpl.replace("{business_desc}", _compress_business_label(business_desc, business_scenario, max_len=80))
        .replace("{business_scenario}", str(business_scenario or "")[:80])
        .replace("{main_path_summary}", str(summary.get("flow_summary") or "无") or "无")
        .replace("{sop_phrases_block}", _format_sop_phrases_block(phrases))
        .replace("{rule_draft}", rule_cond)
        .replace("{deep_research_snippet}", dr_snippet or "无")
        .replace("{clarification_snippet}", clar_snip)
        .replace("{journey_triggers_block}", _format_journey_triggers_block(journey_triggers))
        .replace("{language_instruction}", _language_instruction(primary_language))
    )

    max_retry = int(cfg.get("max_retry") or 2)
    retry_hints: List[str] = []
    for attempt in range(max_retry + 1):
        try:
            await orchestrator.initialize_agent(
                agent_type="CoordinatorAgent",
                agent_name="MainJourneyActivationBuilder",
            )
            agent = orchestrator.agents.get("MainJourneyActivationBuilder")
            if agent is None:
                raise RuntimeError("MainJourneyActivationBuilder agent init failed")
            err_block = ""
            if retry_hints:
                err_block = "\n\n校验错误（请修正后重试）:\n- " + "\n- ".join(retry_hints)
            response = await agent.call_llm(
                f"{system_prompt}\n\n{user_prompt}{err_block}",
                context={"task": "main_journey_activation"},
            )
            parsed = repair_json(str(response or ""), return_objects=True)
            if not isinstance(parsed, dict):
                raise ValueError("output not json object")
            cond, ex, reasoning = _parse_llm_activation_payload(parsed)
            ok, val_issues = validate_activation_output(
                condition=cond,
                examples=ex,
                business_desc=business_desc,
                primary_language=primary_language,
                activation_cfg=cfg,
                reasoning=reasoning,
                require_reasoning=True,
            )
            if not ok:
                retry_hints = list(val_issues)
                raise ValueError(";".join(val_issues))
            return {
                "activation_condition": cond,
                "trigger_examples": ex,
                "description_examples": build_rich_trigger_examples(
                    ex,
                    journey=journey,
                    primary_language=primary_language,
                    additional_examples=list(
                        rule_meta.get("description_examples") or []
                    ),
                ),
                "meta": {
                    "source": "llm",
                    "dr_used": dr_used,
                    "retries": attempt,
                    "phrases": phrases,
                    "reasoning_chars": len(reasoning),
                },
            }
        except Exception as e:
            if not retry_hints:
                retry_hints = [f"{type(e).__name__}: {e}"]
            logger.warning(
                f"Main journey activation LLM attempt {attempt + 1} failed: {retry_hints[0]}"
            )

    on_failure = str(cfg.get("on_failure") or "rule_fallback").strip().lower()
    if on_failure in {"fail", "raise", "error"}:
        raise RuntimeError(
            f"Main journey activation LLM failed after {max_retry + 1} attempts: "
            + "; ".join(retry_hints[:5])
        )

    return {
        "activation_condition": rule_cond,
        "trigger_examples": rule_ex,
        "description_examples": list(rule_meta.get("description_examples") or []),
        "meta": {
            **rule_meta,
            "source": "rule",
            "dr_used": dr_used,
            "fallback": True,
            "errors": retry_hints,
        },
    }
