#!/usr/bin/env python3
"""Branch/edge journey activation: rule baseline + optional DR + LLM synthesis."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from json_repair import repair_json

from .business_text_utils import dedupe_business_text
from .logger import logger
from .main_journey_activation_builder import (
    _load_prompt,
    summarize_sop_states_for_activation,
)
from .parlant_journey_shape import (
    ChildJourneyType,
    _build_branch_activation_condition,
    _build_edge_activation_condition,
    _finalize_branch_journey_parlant_shape,
    _first_sentence,
    looks_garbled_activation_text,
)

_CHILD_FORBIDDEN = (
    "与「",
    "一致的主流程办理相关业务",
    "sop_states",
    "单点支线",
)

_BRANCH_MARKERS = (
    "branch journey",
    "branch Journey",
    "本 branch",
    "本子 branch",
    "分支 journey",
    "分支",
    "回归主 SOP",
    "回归主流程",
)
_EDGE_MARKERS = (
    "edge journey",
    "edge Journey",
    "本 edge",
    "边缘",
    "回归主流程",
    "优先走本 edge",
)


def _has_journey_type_anchor(text: str, journey_type: ChildJourneyType) -> bool:
    low = str(text or "").lower()
    markers = _BRANCH_MARKERS if journey_type == "branch" else _EDGE_MARKERS
    return any(m.lower() in low for m in markers)


def tighten_child_activation_condition(text: str, *, max_len: int = 160) -> str:
    """Strip verbose tails and upstream-main clutter from activation sentences."""
    t = str(text or "").strip()
    for pattern in (
        r"完成身份核验[^，。；]*[，、]",
        r"身份核验[^，。；]*[，、]",
        r"信息确认及[^，。；]*[，、]",
        r"[，、]?涵盖[^，。；]*等情形",
        r"等情形[。.]?",
        r"且高频意图选项已主动呈现[^，。；]*[，、]?",
    ):
        t = re.sub(pattern, "", t)
    t = re.sub(r"[，、]{2,}", "，", t)
    t = re.sub(r"^[\s，、]+", "", t)
    return _compact_activation_condition(t, max_len=max_len)


def _compact_activation_condition(text: str, *, max_len: int = 160) -> str:
    from .parlant_journey_shape import _truncate_at_boundary

    t = str(text or "").strip()
    if len(t) <= max_len:
        return t
    for sep in ("。", ".", "；", ";"):
        idx = t.rfind(sep, 0, max_len)
        if idx > max_len // 2:
            return t[: idx + 1].strip()
    return _truncate_at_boundary(t, max_len)


def _count_phrase_capability_hits(text: str, sop_phrases: List[str]) -> int:
    hits: set[str] = set()
    for p in sop_phrases:
        for kw in re.findall(r"[\u4e00-\u9fff]{2,6}", p):
            if len(kw) >= 2 and kw in text:
                hits.add(kw)
    return len(hits)


def _collect_transition_examples(journey: Dict[str, Any], *, max_n: int = 4) -> List[str]:
    out: List[str] = []
    for st in journey.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        for tr in st.get("transitions") or []:
            if not isinstance(tr, dict):
                continue
            for ex in tr.get("condition_examples") or []:
                t = str(ex).strip()
                if t and t not in out:
                    out.append(t[:72])
                if len(out) >= max_n:
                    return out
        for field in ("exit_condition_examples",):
            for ex in st.get(field) or []:
                t = str(ex).strip()
                if t and t not in out:
                    out.append(t[:72])
                if len(out) >= max_n:
                    return out
    return out[:max_n]


def summarize_child_sop_states_for_activation(journey: Dict[str, Any]) -> Dict[str, Any]:
    return summarize_sop_states_for_activation(journey)


def build_rule_based_child_activation(
    *,
    journey: Dict[str, Any],
    journey_type: ChildJourneyType,
    parent_state_id: str = "",
    parent_state_summary: str = "",
    node_id: str = "",
    node_name: str = "",
    node_key_info: str = "",
    business_desc: str = "",
    business_scenario: str = "",
    primary_language: str = "zh-CN",
    scene_description: str = "",
    llm_condition_hints: Optional[List[str]] = None,
    sop_title: str = "",
    sop_description: str = "",
    max_condition_chars: int = 280,
) -> Tuple[str, List[str], Dict[str, Any]]:
    summary = summarize_child_sop_states_for_activation(journey)
    phrases = summary.get("phrases") or []
    hints = [str(x).strip() for x in (llm_condition_hints or []) if str(x).strip()]
    parent = (parent_state_id or node_id or node_name or "当前主节点").strip()
    parent_label = _first_sentence(parent_state_summary or node_name or node_key_info, max_len=48)
    scenario_hint = _first_sentence(
        sop_title or " ".join(phrases) or scene_description or node_key_info,
        max_len=80,
    )
    hint_inputs = hints[:2] if len(hints) > 2 else hints

    if journey_type == "edge":
        cond = _build_edge_activation_condition(
            parent_state_id=parent,
            node_id=node_id,
            node_name=node_name,
            scene_description=scene_description or sop_title,
            sop_title=sop_title,
            business_desc=business_desc,
            primary_language=primary_language,
            llm_conditions=hint_inputs,
            scenario_hint=scenario_hint,
        )
    else:
        cond = _build_branch_activation_condition(
            parent_state_id=parent,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            sop_title=sop_title,
            sop_description=sop_description,
            business_desc=business_desc,
            primary_language=primary_language,
            llm_conditions=hint_inputs,
            scenario_hint=scenario_hint,
        )

    examples = _collect_transition_examples(journey)
    if len(examples) < 2 and hints:
        examples = (examples + hints[:3])[:4]
    if len(examples) < 2:
        blob = " ".join(phrases) + " " + (scene_description or sop_title)
        if journey_type == "edge":
            examples = [
                f"在{parent_label or node_name}环节客户情绪激动",
                "客户表示要投诉或挂断",
            ]
        else:
            examples = [
                f"客户在{parent_label or node_name}环节提出额外问题",
                "客户要求先处理支线再回到主流程",
            ]

    if looks_garbled_activation_text(cond):
        if journey_type == "edge":
            cond = _build_edge_activation_condition(
                parent_state_id=parent,
                node_id=node_id,
                node_name=node_name,
                scene_description=scene_description or sop_title,
                sop_title=sop_title,
                business_desc=business_desc,
                primary_language=primary_language,
                llm_conditions=[],
                scenario_hint=_first_sentence(" ".join(phrases), max_len=80),
            )
        else:
            cond = _build_branch_activation_condition(
                parent_state_id=parent,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                sop_title=sop_title,
                sop_description=sop_description,
                business_desc=business_desc,
                primary_language=primary_language,
                llm_conditions=[],
                scenario_hint=scenario_hint,
            )

    cond = tighten_child_activation_condition(cond, max_len=max_condition_chars)

    meta = {
        "source": "rule",
        "journey_type": journey_type,
        "phrases": phrases,
        "parent_state_id": parent,
    }
    return cond, examples[:4], meta


def validate_child_activation_output(
    *,
    condition: str,
    examples: List[str],
    sop_phrases: List[str],
    journey_type: ChildJourneyType,
    business_desc: str = "",
    sop_title: str = "",
    parent_state_id: str = "",
) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    text = str(condition or "").strip()
    if not text or len(text) < 18:
        issues.append("condition_too_short")
    if len(text) > 180:
        issues.append("condition_too_long")
    if looks_garbled_activation_text(text):
        issues.append("garbled_truncation")
    for bad in _CHILD_FORBIDDEN:
        if bad in text:
            issues.append(f"forbidden:{bad}")
    if "主干节点「node_" in text and "：" in text:
        issues.append("forbidden:node_instruction_snippet")

    if not _has_journey_type_anchor(text, journey_type):
        issues.append("missing_journey_type_anchor")

    bd = dedupe_business_text(business_desc)[:80]
    if bd and len(bd) >= 24 and bd in text:
        issues.append("raw_business_desc_pasted")

    phrase_hits = _count_phrase_capability_hits(text, sop_phrases)
    parent_hit = bool(
        re.search(r"node_\d{3}|主节点", text)
        or (parent_state_id and parent_state_id in text)
    )
    title_fragment = _first_sentence(sop_title, max_len=16)
    title_hit = bool(title_fragment and title_fragment[: min(6, len(title_fragment))] in text)
    if sop_phrases and phrase_hits < 1 and not parent_hit and not title_hit:
        issues.append("insufficient_child_phrase_coverage")

    ex = [str(x).strip() for x in (examples or []) if str(x).strip()]
    if len(ex) < 2:
        issues.append("too_few_examples")
    if len(ex) > 4:
        issues.append("too_many_examples")

    return (len(issues) == 0), issues


def _language_instruction(primary_language: str) -> str:
    lang = (primary_language or "zh-CN").strip()
    if lang.lower().startswith("en"):
        return "Write activation_condition and trigger_examples in English."
    if lang.lower().startswith("ja"):
        return "activation_condition と trigger_examples は日本語で書くこと。"
    return "activation_condition 与 trigger_examples 使用简体中文。"


async def fetch_deep_research_for_child_activation(
    *,
    orchestrator: Any,
    context: Dict[str, Any],
    journey_type: ChildJourneyType,
    business_desc: str,
    business_scenario: str,
    parent_summary: str,
    child_summary: str,
    scene_description: str,
    cfg: Dict[str, Any],
) -> Tuple[str, bool]:
    from .main_journey_activation_builder import resolve_reused_deep_research_snippet

    mode = str(cfg.get("use_deep_research") or "reuse_step3").strip().lower()
    max_chars = int(cfg.get("dr_snippet_max_chars") or 800)
    if mode in ("off", "false", "0", "no"):
        return "", False

    if mode in ("reuse_step3", "step3", "reuse", "reuse_step5", "step5"):
        # edge 优先 step6；否则走 Step3→Step5 复用链
        if journey_type == "edge":
            edge_snip = str(context.get("step6_deep_research_results") or "").strip()[:max_chars]
            if edge_snip:
                return edge_snip, True
        prefer = "step5" if mode in ("reuse_step5", "step5") else "step3"
        snippet = resolve_reused_deep_research_snippet(
            context,
            max_chars=max_chars,
            prefer=prefer,
        )
        if snippet:
            return snippet, True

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

    jlabel = "分支 branch" if journey_type == "branch" else "边缘 edge"
    query = (
        f"{jlabel} Journey 激活场景：业务={dedupe_business_text(business_desc, business_scenario)[:100]}；"
        f"父节点={parent_summary[:120]}；子路径={child_summary[:200]}；"
        f"场景={scene_description[:80]}。"
        "列举 3～5 条典型用户原话，说明何时应激活本子 journey 而非继续主路径。"
    )
    try:
        result = str(
            await tool.search(
                query,
                caller_agent="ChildJourneyActivationBuilder",
                query_tag="child_journey_activation",
            )
        ).strip()[:max_chars]
        return result, bool(result)
    except Exception as e:
        logger.warning(f"Child journey activation deep research failed: {e}")
        snippet = resolve_reused_deep_research_snippet(context, max_chars=max_chars, prefer="step3")
        return snippet, bool(snippet)


async def build_child_journey_activation(
    *,
    journey: Dict[str, Any],
    journey_type: ChildJourneyType,
    orchestrator: Any,
    parent_state_id: str = "",
    parent_state_summary: str = "",
    node_id: str = "",
    node_name: str = "",
    node_key_info: str = "",
    business_desc: str = "",
    business_scenario: str = "",
    primary_language: str = "zh-CN",
    scene_description: str = "",
    llm_condition_hints: Optional[List[str]] = None,
    context: Optional[Dict[str, Any]] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = cfg or {}
    ctx = context or {}
    max_cond_chars = int(cfg.get("max_condition_chars") or 160)
    sop_title = str(journey.get("sop_title") or "")
    sop_description = str(journey.get("sop_description") or "")

    rule_cond, rule_ex, rule_meta = build_rule_based_child_activation(
        journey=journey,
        journey_type=journey_type,
        parent_state_id=parent_state_id,
        parent_state_summary=parent_state_summary,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        business_scenario=business_scenario,
        primary_language=primary_language,
        scene_description=scene_description,
        llm_condition_hints=llm_condition_hints,
        sop_title=sop_title,
        sop_description=sop_description,
        max_condition_chars=max_cond_chars,
    )
    rule_cond = tighten_child_activation_condition(rule_cond, max_len=max_cond_chars)
    summary = summarize_child_sop_states_for_activation(journey)
    phrases = summary.get("phrases") or []

    if not bool(cfg.get("use_llm", True)):
        return {
            "activation_condition": rule_cond,
            "trigger_examples": rule_ex,
            "meta": {**rule_meta, "dr_used": False},
        }

    dr_snippet, dr_used = await fetch_deep_research_for_child_activation(
        orchestrator=orchestrator,
        context=ctx,
        journey_type=journey_type,
        business_desc=business_desc,
        business_scenario=business_scenario,
        parent_summary=parent_state_summary or node_name,
        child_summary=str(summary.get("flow_summary") or ""),
        scene_description=scene_description or sop_title,
        cfg=cfg,
    )

    hints_text = "\n".join(llm_condition_hints or []) or "无"
    system_prompt = _load_prompt("child_journey_activation_system.txt")
    user_tpl = _load_prompt("child_journey_activation_user.txt")
    if not system_prompt or not user_tpl:
        return {
            "activation_condition": rule_cond,
            "trigger_examples": rule_ex,
            "meta": {**rule_meta, "source": "rule", "dr_used": dr_used, "errors": ["prompt_missing"]},
        }

    user_prompt = (
        user_tpl.replace("{journey_type}", journey_type)
        .replace("{parent_state_summary}", parent_state_summary or node_name or parent_state_id or "无")
        .replace("{sop_title}", sop_title or "无")
        .replace("{scene_description}", scene_description or "无")
        .replace("{child_path_summary}", str(summary.get("flow_summary") or "无") or "无")
        .replace("{rule_draft}", rule_cond)
        .replace("{llm_condition_hints}", hints_text)
        .replace("{deep_research_snippet}", dr_snippet or "无")
        .replace("{language_instruction}", _language_instruction(primary_language))
    )

    max_retry = int(cfg.get("max_retry") or 2)
    retry_hints: List[str] = []
    for attempt in range(max_retry + 1):
        try:
            await orchestrator.initialize_agent(
                agent_type="CoordinatorAgent",
                agent_name="ChildJourneyActivationBuilder",
            )
            agent = orchestrator.agents.get("ChildJourneyActivationBuilder")
            if agent is None:
                raise RuntimeError("ChildJourneyActivationBuilder agent init failed")
            err_block = ""
            if retry_hints:
                err_block = "\n\n校验错误（请修正后重试）:\n- " + "\n- ".join(retry_hints)
            response = await agent.call_llm(
                f"{system_prompt}\n\n{user_prompt}{err_block}",
                context={"task": "child_journey_activation", "journey_type": journey_type},
            )
            parsed = repair_json(str(response or ""), return_objects=True)
            if not isinstance(parsed, dict):
                raise ValueError("output not json object")
            cond = tighten_child_activation_condition(
                str(parsed.get("activation_condition") or "").strip(),
                max_len=max_cond_chars,
            )
            ex_raw = parsed.get("trigger_examples") or []
            ex = [str(x).strip() for x in ex_raw if str(x).strip()][:4]
            ok, val_issues = validate_child_activation_output(
                condition=cond,
                examples=ex,
                sop_phrases=phrases,
                journey_type=journey_type,
                business_desc=business_desc,
                sop_title=sop_title,
                parent_state_id=parent_state_id or node_id,
            )
            if not ok:
                retry_hints = list(val_issues)
                raise ValueError(";".join(val_issues))
            return {
                "activation_condition": cond,
                "trigger_examples": ex,
                "meta": {
                    "source": "llm",
                    "journey_type": journey_type,
                    "dr_used": dr_used,
                    "retries": attempt,
                    "phrases": phrases,
                },
            }
        except Exception as e:
            if not retry_hints:
                retry_hints = [f"{type(e).__name__}: {e}"]
            logger.warning(
                f"Child journey activation LLM attempt {attempt + 1} failed: {retry_hints[0]}"
            )

    return {
        "activation_condition": rule_cond,
        "trigger_examples": rule_ex,
        "meta": {
            **rule_meta,
            "source": "rule",
            "fallback": True,
            "dr_used": dr_used,
            "errors": retry_hints,
        },
    }


def resolve_child_activation_sync(
    *,
    journey: Dict[str, Any],
    journey_type: ChildJourneyType,
    cfg: Optional[Dict[str, Any]],
    parent_state_id: str = "",
    parent_state_summary: str = "",
    node_id: str = "",
    node_name: str = "",
    node_key_info: str = "",
    business_desc: str = "",
    business_scenario: str = "",
    primary_language: str = "zh-CN",
    scene_description: str = "",
    llm_condition_hints: Optional[List[str]] = None,
) -> Tuple[str, List[str], Dict[str, Any]]:
    """无 orchestrator 时仅规则层（模板/fallback 路径）。"""
    cfg = cfg or {}
    if not bool(cfg.get("enabled", True)):
        return "", [], {}
    cond, ex, meta = build_rule_based_child_activation(
        journey=journey,
        journey_type=journey_type,
        parent_state_id=parent_state_id,
        parent_state_summary=parent_state_summary,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        business_scenario=business_scenario,
        primary_language=primary_language,
        scene_description=scene_description,
        llm_condition_hints=llm_condition_hints,
        sop_title=str(journey.get("sop_title") or ""),
        sop_description=str(journey.get("sop_description") or ""),
    )
    return cond, ex, meta


async def finalize_child_journey_with_activation(
    *,
    journey: dict,
    sop_data: dict,
    journey_type: ChildJourneyType,
    orchestrator: Any,
    context: Dict[str, Any],
    activation_cfg: Dict[str, Any],
    node_id: str,
    node_name: str,
    node_key_info: str,
    business_desc: str,
    business_scenario: str = "",
    parent_state_id: str = "",
    parent_state_summary: str = "",
    primary_language: str = "zh-CN",
    scene_description: str = "",
    conditions_fallback_primary: str = "",
    min_conditions: int = 1,
    prescribed_activation_condition: str = "",
    prescribed_trigger_examples: List[str] | None = None,
    **finalize_kwargs: Any,
) -> Dict[str, Any]:
    """Step5/6：可选语义 builder 后 finalize。

    当主侧已给出 prescribed_activation_condition（Step3 蓝图）时，子 journey 仅消费该条件，不再 LLM 另写激活句。
    """
    sd = dict(sop_data or {})
    hints: List[str] = []
    for key in ("journey_conditions",):
        raw = sd.get(key)
        if isinstance(raw, list):
            hints = [str(x).strip() for x in raw if str(x).strip()]
        elif isinstance(raw, str) and raw.strip():
            hints = [raw.strip()]

    activation_condition = ""
    activation_examples: List[str] = []
    meta: Dict[str, Any] = {}

    prescribed = str(prescribed_activation_condition or "").strip()
    if prescribed:
        activation_condition = prescribed
        activation_examples = [
            str(x).strip()
            for x in (prescribed_trigger_examples or [])
            if str(x).strip()
        ]
        meta = {
            "source": "main_blueprint",
            "journey_type": journey_type,
            "prescribed": True,
        }
    elif bool(activation_cfg.get("enabled", True)):
        if bool(activation_cfg.get("use_llm", True)) and orchestrator is not None:
            result = await build_child_journey_activation(
                journey=journey,
                journey_type=journey_type,
                orchestrator=orchestrator,
                parent_state_id=parent_state_id or node_id,
                parent_state_summary=parent_state_summary,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                business_desc=business_desc,
                business_scenario=business_scenario,
                primary_language=primary_language,
                scene_description=scene_description,
                llm_condition_hints=hints,
                context=context,
                cfg=activation_cfg,
            )
            activation_condition = str(result.get("activation_condition") or "").strip()
            activation_examples = [
                str(x).strip()
                for x in (result.get("trigger_examples") or [])
                if str(x).strip()
            ]
            meta = dict(result.get("meta") or {})
        else:
            activation_condition, activation_examples, meta = resolve_child_activation_sync(
                journey=journey,
                journey_type=journey_type,
                cfg=activation_cfg,
                parent_state_id=parent_state_id or node_id,
                parent_state_summary=parent_state_summary,
                node_id=node_id,
                node_name=node_name,
                node_key_info=node_key_info,
                business_desc=business_desc,
                business_scenario=business_scenario,
                primary_language=primary_language,
                scene_description=scene_description,
                llm_condition_hints=hints,
            )

    _finalize_branch_journey_parlant_shape(
        journey=journey,
        sop_data=sd,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        business_desc=business_desc,
        conditions_fallback_primary=conditions_fallback_primary,
        min_conditions=min_conditions,
        sop_type=journey_type,
        parent_state_id=parent_state_id or node_id,
        primary_language=primary_language,
        scene_description=scene_description,
        activation_condition=activation_condition,
        activation_examples=activation_examples or None,
        **{k: v for k, v in finalize_kwargs.items() if k not in ("activation_condition", "activation_examples")},
    )
    if meta:
        journey["child_journey_activation_meta"] = meta
    return meta
