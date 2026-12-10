#!/usr/bin/env python3
"""Parlant Journey 四要素（Title / Description / Conditions / States&Transitions）与流水线字段对齐。"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Literal, Optional

from .business_text_utils import dedupe_business_text

ChildJourneyType = Literal["branch", "edge"]

_BRANCH_ANCHOR_ZH = "需走本 branch 处理完成后回归主流程"
_BRANCH_ANCHOR_EN = (
    "should activate this branch journey and return to the main SOP backbone when done"
)
_EDGE_ANCHOR_ZH = "需优先走本 edge journey 处置后再回归主流程"
_EDGE_ANCHOR_EN = "should prioritize this edge journey before returning to the main flow"


def _norm_text(s: str) -> str:
    s = (s or "").strip().lower()
    return re.sub(r"\s+", " ", s)


def _dedupe_strings_preserve_order(strings: List[str]) -> List[str]:
    seen: set = set()
    out: List[str] = []
    for s in strings:
        t = str(s).strip()
        if not t:
            continue
        k = _norm_text(t)
        if k in seen:
            continue
        seen.add(k)
        out.append(t)
    return out


def _collect_branch_journey_contextual_queries(
    sop_data: Dict[str, Any],
    *,
    node_name: str,
    node_key_info: str,
    fallback_primary: str,
    min_conditions: int = 2,
) -> List[str]:
    """Parlant Journey → Conditions：多条自然语言 contextual queries（初始激活匹配用）。"""
    sd = sop_data or {}
    raw: List[str] = []
    jc = sd.get("journey_conditions")
    if isinstance(jc, list):
        raw.extend(str(x).strip() for x in jc if str(x).strip())
    jt = sd.get("journey_activation_triggers")
    if isinstance(jt, list):
        raw.extend(str(x).strip() for x in jt if str(x).strip())
    ja = str(sd.get("journey_activation_condition") or "").strip()
    if ja:
        raw.append(ja)
    queries = _dedupe_strings_preserve_order(raw)
    if not queries:
        queries = [fallback_primary]
    if len(queries) == 1 and min_conditions > 1:
        hint = str(node_key_info or "").strip()[:80]
        suffix = f"（与节点语义相关：{hint}）" if hint else ""
        queries.append(
            f"用户在「{node_name}」交互中需要补充说明、核验、异议处理或临时偏离默认应答路径，且仍与本节点目标相关{suffix}"
        )
    return queries[:8]


def _extract_raw_journey_conditions_from_sop_data(sop_data: Dict[str, Any]) -> List[str]:
    sd = sop_data or {}
    raw: List[str] = []
    jc = sd.get("journey_conditions")
    if isinstance(jc, list):
        raw.extend(str(x).strip() for x in jc if str(x).strip())
    jt = sd.get("journey_activation_triggers")
    if isinstance(jt, list):
        raw.extend(str(x).strip() for x in jt if str(x).strip())
    ja = str(sd.get("journey_activation_condition") or "").strip()
    if ja:
        raw.append(ja)
    return _dedupe_strings_preserve_order(raw)


def _truncate_at_boundary(text: str, max_len: int) -> str:
    """Truncate without leaving half-words or broken quotes (avoids 如同时提及'套、)."""
    t = str(text or "").strip()
    if len(t) <= max_len:
        return t
    chunk = t[:max_len]
    for sep in ("，", ",", "、", "；", ";", " ", "」", "』"):
        idx = chunk.rfind(sep)
        if idx >= max(12, max_len // 3):
            return chunk[:idx].strip()
    return chunk.rstrip("'\"").rstrip("「『") + "…"


def looks_garbled_activation_text(text: str) -> bool:
    """Detect merge/truncation artifacts in activation conditions."""
    t = str(text or "").strip()
    if not t:
        return True
    for open_q, close_q in (("「", "」"), ("『", "』"), ("'", "'"), ('"', '"')):
        if t.count(open_q) != t.count(close_q):
            return True
    if re.search(r"提及['\"「『][\u4e00-\u9fff]{1,2}、", t):
        return True
    if "…" in t and re.search(r"['\"「『][\u4e00-\u9fff]{1,2}、", t):
        return True
    return False


def _summarize_llm_condition_themes(conditions: List[str], *, max_items: int = 4) -> str:
    clean = [str(c).strip() for c in conditions if str(c).strip()]
    if not clean:
        return ""
    if len(clean) == 1:
        return _first_sentence(clean[0], max_len=100)
    snippets: List[str] = []
    for item in clean[:max_items]:
        snippet = _first_sentence(item, max_len=56)
        if snippet and snippet not in snippets:
            snippets.append(snippet)
    if not snippets:
        return _first_sentence(clean[0], max_len=100)
    if len(snippets) == 1:
        return snippets[0]
    combined = "；".join(snippets[:2])
    if len(combined) <= 96 and not looks_garbled_activation_text(combined):
        return combined + "等情形"
    return _first_sentence(clean[0], max_len=100)


def _build_branch_activation_condition(
    *,
    parent_state_id: str = "",
    node_id: str = "",
    node_name: str = "",
    node_key_info: str = "",
    sop_title: str = "",
    sop_description: str = "",
    business_desc: str = "",
    primary_language: str = "zh-CN",
    llm_conditions: Optional[List[str]] = None,
    scenario_hint: str = "",
) -> str:
    parent = (parent_state_id or node_id or node_name or "当前主节点").strip()
    label = _first_sentence(sop_title or node_key_info or node_name, max_len=48)
    scenario = _summarize_llm_condition_themes(list(llm_conditions or []))
    if not scenario:
        scenario = _first_sentence(scenario_hint or node_key_info or business_desc, max_len=80)
    lang = (primary_language or "zh-CN").lower()
    parent_part = f"主节点 {parent}（{label}）" if label else f"主节点 {parent}"
    if lang.startswith("en"):
        parent_en = f"main state {parent}" + (f" ({label})" if label else "")
        scen = scenario or "a branch-specific request that default main-path handling cannot cover"
        return (
            f"While at {parent_en}, the customer shows {scen}, "
            f"{_BRANCH_ANCHOR_EN}"
        )
    mid = f"上出现{scenario}" if scenario else "上出现需分支处理的诉求"
    return f"客户在{parent_part}{mid}，{_BRANCH_ANCHOR_ZH}"


def _build_edge_activation_condition(
    *,
    parent_state_id: str = "",
    node_id: str = "",
    node_name: str = "",
    scene_description: str = "",
    sop_title: str = "",
    business_desc: str = "",
    primary_language: str = "zh-CN",
    llm_conditions: Optional[List[str]] = None,
    scenario_hint: str = "",
) -> str:
    parent = (parent_state_id or node_id or node_name or "当前主节点").strip()
    scene = _first_sentence(
        scene_description or sop_title or _summarize_llm_condition_themes(list(llm_conditions or [])),
        max_len=60,
    )
    if not scene:
        scene = _first_sentence(scenario_hint or business_desc, max_len=60) or "边缘异常场景"
    lang = (primary_language or "zh-CN").lower()
    if lang.startswith("en"):
        return (
            f"On main state {parent}, signals match edge scenario「{scene}」, "
            f"{_EDGE_ANCHOR_EN}"
        )
    return (
        f"在主干节点「{parent}」检测到与「{scene}」一致或高度相关的边缘信号，{_EDGE_ANCHOR_ZH}"
    )


def _merge_journey_conditions_to_single(
    *,
    sop_type: ChildJourneyType,
    raw_conditions: List[str],
    parent_state_id: str = "",
    node_id: str = "",
    node_name: str = "",
    node_key_info: str = "",
    sop_title: str = "",
    sop_description: str = "",
    business_desc: str = "",
    primary_language: str = "zh-CN",
    scene_description: str = "",
    scenario_hint: str = "",
) -> str:
    if sop_type == "edge":
        return _build_edge_activation_condition(
            parent_state_id=parent_state_id,
            node_id=node_id,
            node_name=node_name,
            scene_description=scene_description,
            sop_title=sop_title,
            business_desc=business_desc,
            primary_language=primary_language,
            llm_conditions=raw_conditions,
            scenario_hint=scenario_hint,
        )
    return _build_branch_activation_condition(
        parent_state_id=parent_state_id,
        node_id=node_id,
        node_name=node_name,
        node_key_info=node_key_info,
        sop_title=sop_title,
        sop_description=sop_description,
        business_desc=business_desc,
        primary_language=primary_language,
        llm_conditions=raw_conditions,
        scenario_hint=scenario_hint,
    )


def _finalize_branch_journey_parlant_shape(
    *,
    journey: dict,
    sop_data: dict,
    node_id: str,
    node_name: str,
    node_key_info: str,
    business_desc: str,
    conditions_fallback_primary: str = "",
    min_conditions: int = 1,
    sop_type: ChildJourneyType = "branch",
    parent_state_id: str = "",
    primary_language: str = "zh-CN",
    scene_description: str = "",
    activation_condition: str = "",
    activation_examples: Optional[List[str]] = None,
    activation_description_examples: Optional[List[str]] = None,
) -> None:
    """补全 Parlant Journey 四要素：Title / Description / Conditions / States&Transitions（含流水线兼容字段）。

    - branch / edge 共用；默认单条 activation condition（Parlant Quickstart 模式）。
    - sop_description 优先顺序：sop_data → journey 已有字段 → 默认段落。
    """
    if not isinstance(journey, dict):
        return
    sd = dict(sop_data or {})
    raw_desc = str(
        sd.get("sop_description") or journey.get("sop_description") or ""
    ).strip()
    if raw_desc:
        journey["sop_description"] = raw_desc
    else:
        journey["sop_description"] = (
            f"（Parlant Description）挂载于主干节点「{node_name}」的对话 Journey。"
            f"目的：当默认主干应答不足以覆盖用户在该节点的诉求时，沿理想状态图完成处理并回归主干。"
            f"边界：仅处理与本节点业务语义相关的场景；结束条件见末态回归主干。"
            f"业务锚点：{(business_desc or '')[:120].strip() or '见业务描述'}；节点语义：{node_key_info or '见主SOP'}。"
        )

    default_primary = (conditions_fallback_primary or "").strip() or (
        f"用户在[{node_name}]节点提出与当前步骤相关的分支需求、异议、澄清或异常，需要脱离默认主干应答"
    )
    default_examples = [
        "用户提出与当前节点相关的具体问题或异议",
        "用户要求先处理支线再回主流程",
        "用户表达困惑或需要额外确认",
    ]
    examples = sd.get("journey_activation_trigger_examples")
    ex_clean = (
        [str(x).strip() for x in examples if str(x).strip()][:4]
        if isinstance(examples, list)
        else []
    )

    raw_conditions = _extract_raw_journey_conditions_from_sop_data(sd)
    explicit_activation = str(activation_condition or "").strip()
    premerged = len(raw_conditions) == 1 and node_id == "main"
    if explicit_activation:
        single_condition = explicit_activation
    elif premerged:
        single_condition = raw_conditions[0]
    else:
        child_type: ChildJourneyType = "edge" if sop_type == "edge" else "branch"
        single_condition = _merge_journey_conditions_to_single(
            sop_type=child_type,
            raw_conditions=raw_conditions,
            parent_state_id=parent_state_id or node_id,
            node_id=node_id,
            node_name=node_name,
            node_key_info=node_key_info,
            sop_title=str(journey.get("sop_title") or ""),
            sop_description=str(journey.get("sop_description") or ""),
            business_desc=business_desc,
            primary_language=primary_language,
            scene_description=scene_description,
            scenario_hint=default_primary,
        )
    sd["journey_conditions"] = [single_condition]

    queries = _collect_branch_journey_contextual_queries(
        sd,
        node_name=node_name,
        node_key_info=node_key_info,
        fallback_primary=single_condition or default_primary,
        min_conditions=min_conditions,
    )
    if len(queries) > 1:
        queries = [single_condition or queries[0]]

    from .child_journey_activation_builder import tighten_child_activation_condition

    final_cond = tighten_child_activation_condition(queries[0] if queries else single_condition)
    queries = [final_cond]
    sd["journey_conditions"] = [final_cond]

    explicit_examples = [str(x).strip() for x in (activation_examples or []) if str(x).strip()]
    raw_examples = explicit_examples or (list(ex_clean) if ex_clean else list(default_examples))
    from .main_journey_activation_builder import (
        _customer_utterance_from_trigger,
        _is_complete_customer_example,
        _is_customer_utterance,
        build_rich_trigger_examples,
    )

    tex: List[str] = []
    for raw_example in raw_examples:
        example = str(raw_example or "").strip()
        if not _is_customer_utterance(example, primary_language=primary_language):
            example = _customer_utterance_from_trigger(
                example, primary_language=primary_language
            )
        if (
            example
            and _is_complete_customer_example(
                example, primary_language=primary_language
            )
            and example not in tex
        ):
            tex.append(example)
    if len(tex) < 2:
        for fallback in (
            ["I need help with this request.", "Can you guide me through the process?"]
            if str(primary_language or "").lower().startswith("en")
            else ["我想办理这项业务", "请帮我按完整流程处理"]
        ):
            if fallback not in tex:
                tex.append(fallback)
            if len(tex) >= 2:
                break
    trigger_examples = tex[:4]
    description_examples = build_rich_trigger_examples(
        trigger_examples,
        journey=journey,
        primary_language=primary_language,
        additional_examples=activation_description_examples,
    )
    journey["trigger_conditions"] = [
        {"trigger": final_cond, "trigger_examples": trigger_examples}
    ]
    journey["sop_description"] = _build_trigger_grounded_journey_description(
        base_description=str(journey.get("sop_description") or ""),
        trigger=final_cond,
        trigger_examples=description_examples,
        primary_language=primary_language,
    )

    journey["parlant_journey"] = {
        "title": journey.get("sop_title"),
        "description": journey.get("sop_description"),
        "conditions": [final_cond],
        "states_and_transitions_ref": "sop_states",
    }


def _build_trigger_grounded_journey_description(
    *,
    base_description: str,
    trigger: str,
    trigger_examples: List[str],
    primary_language: str = "zh-CN",
) -> str:
    """Render only complete customer trigger utterances for the Journey description."""
    del base_description, trigger
    examples = _dedupe_strings_preserve_order(
        [str(item or "").strip() for item in trigger_examples or []]
    )[:8]
    lang = str(primary_language or "zh-CN").lower()
    if lang.startswith("en"):
        return "; ".join(f'"{item.rstrip(".")}"' for item in examples) + (
            "." if examples else ""
        )
    return "；".join(f"“{item.rstrip('。')}”" for item in examples) + (
        "。" if examples else ""
    )


_MAIN_JOURNEY_GENERIC_DESCRIPTIONS = frozenset(
    {
        "主SOP主干流程，包含分支和边缘场景链接",
        "主SOP主干流程",
        "Main SOP backbone linking branch and edge child journeys for this business scenario.",
        "Main SOP backbone for this business scenario.",
    }
)

_MAIN_JOURNEY_ANCHOR_ZH = "当前应走主 SOP 主干（sop_states）而非仅处理单点支线"
_MAIN_JOURNEY_ANCHOR_EN = (
    "and should follow the main SOP backbone (sop_states) rather than only a single branch or edge journey"
)

_LEGACY_PARLANT_DESC_PREFIX_RE = re.compile(r"^（Parlant Description）")
_LEGACY_MAIN_DESC_TECH_MARKERS = (
    "按 sop_states 顺序",
    "agent_guidelines",
    "child_journeys",
    "主 Journey「",
)


def _first_sentence(text: str, *, max_len: int = 80) -> str:
    t = str(text or "").strip()
    if not t:
        return ""
    first = re.split(r"[。.!?？!]", t, maxsplit=1)[0].strip()
    if len(first) <= max_len:
        return first
    return _truncate_at_boundary(first, max_len)


def _build_main_journey_activation_condition(
    *,
    main_journey_name: str = "",
    business_desc: str = "",
    business_scenario: str = "",
    global_objective: str = "",
    core_goal: str = "",
    primary_language: str = "zh-CN",
    journey: Optional[dict] = None,
) -> str:
    """主 Journey 单条 Parlant activation condition（对齐官方 Quickstart 一条 condition 模式）。"""
    if isinstance(journey, dict) and journey.get("sop_states"):
        from .main_journey_activation_builder import build_rule_based_main_activation

        cond, _, _ = build_rule_based_main_activation(
            journey=journey,
            business_desc=business_desc,
            business_scenario=business_scenario,
            global_objective=global_objective,
            core_goal=core_goal,
            primary_language=primary_language,
        )
        if cond:
            return cond

    mj = (main_journey_name or "main").strip() or "main"
    bd_short = dedupe_business_text(business_desc, business_scenario)[:80]
    goal_first = _first_sentence(
        " ".join(str(x).strip() for x in (global_objective, core_goal) if str(x).strip())
    )

    lang = (primary_language or "zh-CN").lower()
    if lang.startswith("en"):
        if goal_first and bd_short:
            body = f"{goal_first} (context: {bd_short})"
        elif goal_first:
            body = goal_first
        elif bd_short:
            body = f"The customer needs main-journey service aligned with: {bd_short}"
        else:
            body = f'The customer session is in the main business journey "{mj}"'
        return f"{body}, {_MAIN_JOURNEY_ANCHOR_EN}"

    if goal_first and bd_short:
        return f"{goal_first}（业务：{bd_short}），{_MAIN_JOURNEY_ANCHOR_ZH}"
    if goal_first:
        return f"{goal_first}，{_MAIN_JOURNEY_ANCHOR_ZH}"
    if bd_short:
        return f"客户需要按与「{bd_short}」一致的主流程办理相关业务，{_MAIN_JOURNEY_ANCHOR_ZH}"
    return f"客户会话处于「{mj}」主业务流程中，{_MAIN_JOURNEY_ANCHOR_ZH}"


def _is_generic_main_journey_description(text: str) -> bool:
    """是否为流水线占位 / 旧版技术化主流程描述，需要重写。"""
    cur = str(text or "").strip()
    if not cur:
        return True
    if cur in _MAIN_JOURNEY_GENERIC_DESCRIPTIONS or len(cur) < 24:
        return True
    if _LEGACY_PARLANT_DESC_PREFIX_RE.match(cur):
        return True
    if any(m in cur for m in _LEGACY_MAIN_DESC_TECH_MARKERS):
        return True
    return False


def _pick_main_journey_scene_phrase(
    business_desc: str = "",
    business_scenario: str = "",
    *,
    max_len: int = 120,
) -> str:
    """从业务场景中挑选可读场景短语；优先说明句，避免仅用「xxx流程」短标题。"""
    scenario = str(business_scenario or "").strip()
    parts = [p.strip() for p in re.split(r"[。.!?？!]", scenario) if p.strip()]
    title = parts[0] if parts else ""
    detail = parts[1] if len(parts) > 1 else ""
    # 说明句：含「用于/处理/排障/咨询」等，比短标题更适合做描述主语
    for cand in (detail, title):
        if not cand:
            continue
        if any(k in cand for k in ("用于", "处理", "排障", "咨询", "服务", "办理")):
            return cand[:max_len]
    if detail:
        return detail[:max_len]
    if title:
        return title[:max_len]
    return _first_sentence(
        dedupe_business_text(business_desc, business_scenario), max_len=max_len
    )


def _build_main_journey_readable_description(
    *,
    business_desc: str = "",
    business_scenario: str = "",
    global_objective: str = "",
    core_goal: str = "",
    primary_language: str = "zh-CN",
) -> str:
    """生成面向业务读者的主 Journey 描述（不含内部字段名与 Parlant 标记）。"""
    scene = _pick_main_journey_scene_phrase(business_desc, business_scenario, max_len=120)
    goal = _first_sentence(
        " ".join(
            str(x).strip() for x in (global_objective, core_goal) if str(x).strip()
        ),
        max_len=100,
    )
    lang = (primary_language or "zh-CN").lower()
    if lang.startswith("en"):
        parts: List[str] = []
        if scene:
            parts.append(f"This main journey handles: {scene}.")
        else:
            parts.append("This is the main customer-service journey for the stated business scenario.")
        if goal:
            parts.append(f"Goal: {goal}.")
        parts.append(
            "Agents follow the main path end to end; unresolved cases may escalate with a complete handoff record. "
            "Global compliance rules apply throughout."
        )
        return " ".join(parts)

    parts = []
    if scene:
        # 说明句已自带「用于/处理」时，直接作首句，避免「本流程用于处理本分支流程用于…」
        if scene.startswith(("本", "用于", "处理")) or "用于处理" in scene[:12]:
            head = scene if scene.endswith("。") else f"{scene}。"
            parts.append(head)
        else:
            parts.append(f"本流程用于处理{scene}。")
    else:
        parts.append("本流程用于承接当前业务场景下的主服务路径。")
    if goal and goal not in "".join(parts):
        parts.append(goal if goal.endswith("。") else f"{goal}。")
    parts.append(
        "坐席按主路径依次完成问题定位、分支排查与收尾；未解决时可转人工并完整记录处理过程。"
        "合规与全局约束见全局规则。"
    )
    return "".join(parts)


def _finalize_main_journey_parlant_shape(
    *,
    journey: dict,
    business_desc: str = "",
    business_scenario: str = "",
    global_objective: str = "",
    core_goal: str = "",
    main_journey_name: str = "",
    primary_language: str = "zh-CN",
    activation_condition: str = "",
    activation_examples: Optional[List[str]] = None,
    activation_description_examples: Optional[List[str]] = None,
) -> None:
    """主 Journey（sop_type=main）：补齐 Parlant 四要素与 trigger_conditions。

    - 若仍为流水线占位或旧版技术化描述，则用业务可读文案重写 sop_description。
    - Conditions：单条主路径激活 contextual query（节点语义在 sop_states，不写入 conditions）。
    """
    if not isinstance(journey, dict):
        return
    mj = (main_journey_name or "main").strip() or "main"
    cur = str(journey.get("sop_description") or "").strip()
    if _is_generic_main_journey_description(cur):
        journey["sop_description"] = _build_main_journey_readable_description(
            business_desc=business_desc,
            business_scenario=business_scenario,
            global_objective=global_objective,
            core_goal=core_goal,
            primary_language=primary_language,
        )

    activation = str(activation_condition or "").strip()
    examples = [str(x).strip() for x in (activation_examples or []) if str(x).strip()]
    if not activation:
        activation = _build_main_journey_activation_condition(
            main_journey_name=mj,
            business_desc=business_desc,
            business_scenario=business_scenario,
            global_objective=global_objective,
            core_goal=core_goal,
            primary_language=primary_language,
            journey=journey,
        )
    if not examples:
        from .main_journey_activation_builder import build_rule_based_main_activation

        _, examples, _ = build_rule_based_main_activation(
            journey=journey,
            business_desc=business_desc,
            business_scenario=business_scenario,
            global_objective=global_objective,
            core_goal=core_goal,
            primary_language=primary_language,
        )
    sop_data = {
        "journey_conditions": [activation],
        "journey_activation_trigger_examples": examples[:4],
    }
    bd_short = dedupe_business_text(business_desc, business_scenario)[:140]
    objective_hint = (global_objective or core_goal or bd_short or "主流程")[:200]
    _finalize_branch_journey_parlant_shape(
        journey=journey,
        sop_data=sop_data,
        node_id="main",
        node_name=mj,
        node_key_info=objective_hint,
        business_desc=business_desc,
        conditions_fallback_primary=activation,
        min_conditions=1,
        sop_type="branch",
        parent_state_id="main",
        primary_language=primary_language,
        activation_examples=examples,
        activation_description_examples=activation_description_examples,
    )


def resolve_parlant_branch_states_and_transitions(journey: Dict[str, Any]) -> Any:
    """由 `parlant_journey.states_and_transitions_ref` 解析理想流状态图；兼容旧版内嵌 `states_and_transitions`。"""
    if not isinstance(journey, dict):
        return None
    pj = journey.get("parlant_journey")
    if isinstance(pj, dict):
        legacy = pj.get("states_and_transitions")
        if isinstance(legacy, list):
            return legacy
        ref = pj.get("states_and_transitions_ref")
        if isinstance(ref, str) and ref in journey:
            return journey.get(ref)
    return journey.get("sop_states")
