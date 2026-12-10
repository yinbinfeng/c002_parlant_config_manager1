#!/usr/bin/env python3
"""主 Journey 级 guideline 生成：LLM 规划 + 同层/跨层语义去重。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from json_repair import repair_json

from .guideline_semantic_dedupe import (
    dedupe_guidelines_intra,
    filter_journey_overlap_with_global,
)
from .domain_lexicon import sanitize_generated_items_cross_domain
from .logger import logger
from .runtime_payload_shape import (
    GUIDELINE_DESCRIPTION_MAX_LEN,
    ensure_guideline_description,
)

_MAX_JOURNEY_GUIDELINES = 5


def build_journey_guidelines_from_seeds(
    journey_sop: Dict[str, Any],
    semantic_routing_map: Dict[str, Any],
    global_guidelines: List[Dict[str, Any]],
    *,
    journey_name: str = "main",
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Build grounded fallback guidelines from Step3 routing seeds."""

    valid_ids = {
        str(state.get("state_id") or "").strip()
        for state in (journey_sop.get("sop_states") or [])
        if isinstance(state, dict) and str(state.get("state_id") or "").strip()
    }
    raw = (
        semantic_routing_map.get("journey_rule_seeds")
        if isinstance(semantic_routing_map, dict)
        else []
    )
    candidates = []
    for index, seed in enumerate(raw or [], start=1):
        if not isinstance(seed, dict):
            continue
        content = str(seed.get("content") or seed.get("text") or "").strip()
        target = str(seed.get("target_node_id") or seed.get("node_id") or "").strip()
        if not content or target not in valid_ids:
            continue
        candidates.append(
            {
                "guideline_id": f"{journey_name}_seed_gl_{index:03d}",
                "scope": "journey",
                "condition": f"当流程进入目标状态 {target} 时",
                "action": content,
                "description": "由已确认 SOP 的 Journey rule seed 生成。",
                "priority": 1,
                "target_state_ids": [target],
            }
        )
    candidates, intra_notes = dedupe_guidelines_intra(candidates)
    candidates, cross_notes = filter_journey_overlap_with_global(
        candidates, global_guidelines
    )
    if not candidates:
        return [], [*intra_notes, *cross_notes, "journey_guidelines_seed_fallback:empty"]
    return candidates[:_MAX_JOURNEY_GUIDELINES], [
        *intra_notes,
        *cross_notes,
        f"journey_guidelines_seed_fallback:kept={len(candidates[:_MAX_JOURNEY_GUIDELINES])}",
    ]


def _load_prompt(name: str) -> str:
    path = Path(__file__).resolve().parents[1] / "prompts" / name
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _extract_json_obj(text: str) -> Dict[str, Any]:
    if not str(text or "").strip():
        return {}
    try:
        obj = repair_json(str(text), return_objects=True)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {}


def _compact_journey_states(journey_sop: Dict[str, Any]) -> List[Dict[str, Any]]:
    states = journey_sop.get("sop_states") or []
    out: List[Dict[str, Any]] = []
    for s in states:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("state_id") or "").strip()
        if not sid:
            continue
        out.append(
            {
                "state_id": sid,
                "state_name": str(s.get("state_name") or "")[:80],
                "description": str(s.get("description") or s.get("instruction") or "")[:240],
                "instruction": str(s.get("instruction") or s.get("description") or "")[:400],
                "exit_condition": str(s.get("exit_condition") or "")[:160],
                "is_end_state": s.get("is_end_state") is True,
                "transitions": [
                    {
                        "target_state_id": str(
                            edge.get("target_state_id") or edge.get("to") or ""
                        )[:100],
                        "condition": str(edge.get("condition") or "")[:240],
                    }
                    for edge in (s.get("transitions") or [])
                    if isinstance(edge, dict)
                ],
            }
        )
    return out


def _global_digest(global_guidelines: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for g in global_guidelines or []:
        if not isinstance(g, dict):
            continue
        cond = str(g.get("condition") or "").strip()
        if not cond:
            continue
        out.append(
            {
                "guideline_id": str(g.get("guideline_id") or ""),
                "condition": cond[:140],
                "action": str(g.get("action") or "")[:240],
                "scope": str(g.get("scope") or "")[:40],
            }
        )
    return out


def _sanitize_journey_guidelines(
    raw_list: Any,
    valid_state_ids: set,
    journey_name: str,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    seen_gids: set = set()
    if not isinstance(raw_list, list):
        return out
    for i, row in enumerate(raw_list):
        if not isinstance(row, dict):
            continue
        cond = str(row.get("condition") or "").strip()
        act = str(row.get("action") or "").strip()
        if len(cond) < 8 or len(act) < 6:
            continue
        raw_targets = row.get("target_state_ids")
        if not isinstance(raw_targets, list):
            raw_targets = [raw_targets] if raw_targets else []
        targets = [str(t).strip() for t in raw_targets if str(t).strip() in valid_state_ids]
        gid = str(row.get("guideline_id") or "").strip()
        if not gid or gid in seen_gids:
            gid = f"{journey_name}_gl_{i + 1:03d}"
        seen_gids.add(gid)
        item = {
            "guideline_id": gid,
            "scope": "journey",
            "condition": cond[:400],
            "action": act[:400],
            "description": str(row.get("description") or "").strip()[
                :GUIDELINE_DESCRIPTION_MAX_LEN
            ],
            "priority": 1,
            "target_state_ids": targets,
        }
        out.append(ensure_guideline_description(item))
        if len(out) >= _MAX_JOURNEY_GUIDELINES:
            break
    return out


async def generate_journey_scoped_guidelines(
    journey_sop: Dict[str, Any],
    global_guidelines: List[Dict[str, Any]],
    *,
    llm_agent: Any,
    context: Dict[str, Any],
    journey_name: str = "main",
    max_retries: int = 1,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """生成主 Journey 专属 guideline；失败/为空时返回空列表（调用方回退 stub）。"""
    notes: List[str] = []
    states = _compact_journey_states(journey_sop)
    if not states:
        return [], ["journey_guidelines_skipped:no_states"]
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return [], ["journey_guidelines_skipped:no_agent"]
    system = _load_prompt("journey_guidelines_system.txt")
    user_tpl = _load_prompt("journey_guidelines_user.txt")
    if not system or not user_tpl:
        return [], ["journey_guidelines_skipped:prompt_missing"]

    primary_language = str(context.get("primary_language") or "zh-CN")
    business_desc = str(context.get("business_desc") or "")[:1200]
    business_scenario = str(context.get("business_scenario") or "")[:600]
    valid_ids = {s["state_id"] for s in states}
    # 语义路由种子：step3 semantic_routing_map.journey_rule_seeds（含 target_node_id 归属提示）
    journey_seeds: List[Dict[str, str]] = []
    routing = context.get("semantic_routing_map")
    if isinstance(routing, dict):
        raw_seeds = routing.get("journey_rule_seeds")
        if isinstance(raw_seeds, list):
            for it in raw_seeds[:20]:
                if isinstance(it, dict):
                    content = str(it.get("content") or it.get("text") or "").strip()
                    if not content:
                        continue
                    journey_seeds.append(
                        {
                            "content": content[:200],
                            "target_node_id": str(
                                it.get("target_node_id") or it.get("node_id") or ""
                            ).strip(),
                            "source": str(it.get("source") or "")[:40],
                        }
                    )
                elif isinstance(it, str) and it.strip():
                    journey_seeds.append({"content": it.strip()[:200], "target_node_id": "", "source": ""})
    user = (
        user_tpl.replace("{business_desc}", business_desc)
        .replace("{business_scenario}", business_scenario)
        .replace(
            "{journey_rule_seeds_block}",
            json.dumps(journey_seeds, ensure_ascii=False, indent=2) if journey_seeds else "（无）",
        )
        .replace("{journey_states_json}", json.dumps(states, ensure_ascii=False, indent=2))
        .replace(
            "{global_guidelines_json}",
            json.dumps(_global_digest(global_guidelines), ensure_ascii=False, indent=2),
        )
    )
    system = system.replace("{primary_language}", primary_language).replace(
        "{journey_name}", journey_name
    )

    parsed: Dict[str, Any] = {}
    for attempt in range(max_retries + 1):
        try:
            retry_feedback = ""
            if attempt:
                retry_feedback = (
                    "\n\n【上一轮输出校验失败】\n"
                    + json.dumps(
                        {
                            "reason": "empty_sop_scoped_guidelines_array",
                            "required_state_ids": sorted(valid_ids),
                        },
                        ensure_ascii=False,
                    )
                    + "\n请仅修复上述问题并返回完整 JSON。"
                )
                notes.append(
                    "journey_guidelines_retry_feedback:empty_sop_scoped_guidelines_array"
                )
            response = await llm_agent.call_llm(
                f"{system}\n\n{user}{retry_feedback}",
                context={"task": "journey_guidelines", "primary_language": primary_language},
            )
            parsed = _extract_json_obj(str(response or ""))
            if parsed.get("sop_scoped_guidelines"):
                break
        except Exception as e:
            logger.warning("journey_guidelines LLM failed attempt=%d: %s", attempt, e)
            notes.append(f"journey_guidelines_llm_failed:{type(e).__name__}")
            break

    items = _sanitize_journey_guidelines(
        parsed.get("sop_scoped_guidelines"), valid_ids, journey_name
    )
    if not items:
        notes.append("journey_guidelines_llm_empty")
        return [], notes

    approved_corpus = "\n".join(
        [
            business_desc,
            business_scenario,
            *[
                " ".join(str(value or "") for value in state.values())
                for state in states
            ],
        ]
    )
    items, domain_notes = sanitize_generated_items_cross_domain(
        items,
        approved_corpus=approved_corpus,
        text_fields=("condition", "action", "description"),
    )
    items = [
        item
        for item in items
        if str(item.get("condition") or "").strip()
        and str(item.get("action") or "").strip()
    ]
    notes.extend(
        f"journey_guideline_domain_sanitize:{note}" for note in domain_notes
    )
    items, intra_notes = dedupe_guidelines_intra(items)
    items, cross_notes = filter_journey_overlap_with_global(items, global_guidelines)
    notes.extend(intra_notes)
    notes.extend(cross_notes)
    logger.info(
        "journey_guidelines: kept=%d dropped_intra=%d dropped_cross=%d",
        len(items),
        len(intra_notes),
        len(cross_notes),
    )
    return items, notes
