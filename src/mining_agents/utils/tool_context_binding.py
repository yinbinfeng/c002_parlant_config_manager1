"""Tool ↔ SOP state / guideline 绑定：由 LLM+prompt 推断，无行业硬编码表。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

from json_repair import repair_json

from .logger import logger


def _load_prompt(name: str) -> str:
    path = Path(__file__).resolve().parents[1] / "prompts" / name
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _extract_json_obj(text: str) -> Dict[str, Any]:
    if not (text or "").strip():
        return {}
    try:
        obj = repair_json(text, return_objects=True)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {}


def _ensure_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


async def infer_tool_context_bindings_via_llm(
    *,
    llm_agent: Any,
    context: Dict[str, Any],
    tools: List[dict],
    sop_states: List[dict],
    guidelines: List[dict],
    journey_name: str = "main",
) -> Tuple[Dict[str, Dict[str, List[str]]], List[str]]:
    """返回 tool_id -> {state_ids, guideline_ids}。"""
    if llm_agent is None or not hasattr(llm_agent, "call_llm") or not tools:
        return {}, ["tool_binding_llm_skipped"]
    system = _load_prompt("tool_context_binding_system.txt")
    user_tpl = _load_prompt("tool_context_binding_user.txt")
    if not system or not user_tpl:
        return {}, ["tool_binding_prompt_missing"]
    slim_tools = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        slim_tools.append(
            {
                "tool_id": str(t.get("tool_id") or t.get("id") or "").strip(),
                "tool_name": str(t.get("tool_name") or t.get("name") or "").strip(),
                "description": str(t.get("description") or "")[:400],
                "guideline_ids": [str(x).strip() for x in _ensure_list(t.get("guideline_ids")) if str(x).strip()],
            }
        )
    user = (
        user_tpl.replace("{journey_name}", journey_name)
        .replace("{sop_states_json}", json.dumps(sop_states, ensure_ascii=False, indent=2)[:6000])
        .replace("{guidelines_json}", json.dumps(guidelines, ensure_ascii=False, indent=2)[:6000])
        .replace("{tools_json}", json.dumps(slim_tools, ensure_ascii=False, indent=2)[:6000])
    )
    try:
        response = await llm_agent.call_llm(f"{system}\n\n{user}", context)
        obj = _extract_json_obj(str(response or ""))
    except Exception as e:
        logger.warning("tool_context_binding LLM failed: %s", e)
        return {}, [f"tool_binding_llm_failed:{e}"]
    out: Dict[str, Dict[str, List[str]]] = {}
    valid_states = {
        str(s.get("state_id") or "").strip()
        for s in sop_states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    }
    valid_gl = {
        str(g.get("guideline_id") or "").strip()
        for g in guidelines
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }
    for row in _ensure_list(obj.get("bindings")):
        if not isinstance(row, dict):
            continue
        tid = str(row.get("tool_id") or "").strip()
        tname = str(row.get("tool_name") or "").strip()
        key = tid or tname
        if not key:
            continue
        states = [str(x).strip() for x in _ensure_list(row.get("state_ids")) if str(x).strip() in valid_states]
        gls = [str(x).strip() for x in _ensure_list(row.get("guideline_ids")) if str(x).strip() in valid_gl]
        out[key] = {"state_ids": states, "guideline_ids": gls}
    notes = [str(x) for x in _ensure_list(obj.get("notes")) if str(x).strip()]
    logger.info("tool_context_binding: tools=%d mapped=%d", len(slim_tools), len(out))
    return out, notes
