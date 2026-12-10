"""Parlant Tools/Glossary/Variables 全局语义规划蓝图。"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from json_repair import repair_json

from .language_utils import build_final_sop_language_instruction, filter_items_wrong_language
from .logger import logger
CONTEXT_ELEMENT_BLUEPRINT_FILENAME = "context_element_blueprint.json"
_AGENT_KEYS = ("tools", "glossary_terms", "variables", "retrievers")


def _safe_int(value: Any, default: int, *, min_value: int = 0, max_value: int = 10) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(min_value, min(max_value, parsed))


def _safe_float(value: Any, default: float, *, min_value: float = 0.0, max_value: float = 3600.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    return max(min_value, min(max_value, parsed))


def _format_exception(error: Exception) -> str:
    text = str(error).strip()
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


def _load_prompt(name: str) -> str:
    p = Path(__file__).resolve().parents[1] / "prompts" / name
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return ""


def _ensure_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _dict_items(value: Any) -> List[Dict[str, Any]]:
    return [x for x in _ensure_list(value) if isinstance(x, dict)]


def _planning_node_view(node: Dict[str, Any]) -> Dict[str, Any]:
    fields = ("instruction", "node_key_info", "source_body")
    full_text = "\n".join(str(node.get(key) or "") for key in fields)
    placeholders = list(dict.fromkeys(
        re.findall(r"\{\{[^{}]+\}\}|\{[^{}]+\}", full_text)
    ))
    return {
        "node_id": str(node.get("node_id") or ""),
        "node_name": str(node.get("node_name") or ""),
        "instruction": str(node.get("instruction") or "")[:400],
        "node_key_info": str(node.get("node_key_info") or "")[:300],
        "source_body": str(node.get("source_body") or "")[:500],
        "source_placeholders": placeholders,
        "transitions": [
            {
                "target_state_id": str(edge.get("target_state_id") or ""),
                "condition": str(edge.get("condition") or "")[:180],
            }
            for edge in _dict_items(node.get("transitions"))
        ],
    }


def _blueprint_payload_chunks(payload: Dict[str, Any], max_nodes: int) -> List[Dict[str, Any]]:
    nodes = _dict_items(payload.get("main_sop_nodes"))
    if not nodes:
        return [payload]
    return [
        {**payload, "main_sop_nodes": nodes[start : start + max_nodes]}
        for start in range(0, len(nodes), max_nodes)
    ]


def _merge_blueprint_chunks(chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
    merged: Dict[str, Any] = {
        "agent_level": {key: [] for key in _AGENT_KEYS},
        "journey_level": [],
    }
    seen_items = {key: set() for key in _AGENT_KEYS}
    seen_nodes: set[str] = set()
    for chunk in chunks:
        agent_level = chunk.get("agent_level") if isinstance(chunk.get("agent_level"), dict) else {}
        for key in _AGENT_KEYS:
            for item in _dict_items(agent_level.get(key)):
                identity = str(item.get("name") or item.get("id") or "").strip()
                if identity and identity not in seen_items[key]:
                    merged["agent_level"][key].append(item)
                    seen_items[key].add(identity)
        for item in _dict_items(chunk.get("journey_level")):
            node_id = str(item.get("node_id") or "").strip()
            if node_id and node_id not in seen_nodes:
                merged["journey_level"].append(item)
                seen_nodes.add(node_id)
    return merged


def _resolve_guardrail_mode(sys_cfg: Dict[str, Any] | None, section: str) -> str:
    cfg = sys_cfg if isinstance(sys_cfg, dict) else {}
    section_cfg = cfg.get(section, {}) if isinstance(cfg.get(section), dict) else {}
    policy_cfg = cfg.get("dehardcode_policy", {}) if isinstance(cfg.get("dehardcode_policy"), dict) else {}
    mode = str(
        section_cfg.get("guardrail_mode")
        or policy_cfg.get("guardrail_mode")
        or "off"
    ).strip().lower()
    if mode not in {"off", "fill_missing_only", "legacy_industry_templates"}:
        mode = "off"
    return mode


def load_context_element_blueprint(step3_dir: Path) -> Optional[Dict[str, Any]]:
    p = Path(step3_dir) / CONTEXT_ELEMENT_BLUEPRINT_FILENAME
    if not p.is_file():
        return None
    try:
        data = repair_json(p.read_text(encoding="utf-8"), return_objects=True)
        return data if isinstance(data, dict) else None
    except Exception as e:
        logger.warning("load_context_element_blueprint failed: %s", e)
        return None


def normalize_context_element_blueprint(
    *,
    refined_sop: Dict[str, Any],
    parsed: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    parsed = parsed if isinstance(parsed, dict) else {}
    agent_level_src = parsed.get("agent_level") if isinstance(parsed.get("agent_level"), dict) else {}
    agent_level = {key: _dict_items(agent_level_src.get(key)) for key in _AGENT_KEYS}

    jl_by_id: Dict[str, Dict[str, Any]] = {}
    for item in _dict_items(parsed.get("journey_level")):
        nid = str(item.get("node_id") or "").strip()
        if nid:
            jl_by_id[nid] = item

    nodes = refined_sop.get("main_sop_nodes") or []
    if not isinstance(nodes, list):
        nodes = []

    journey_level: List[Dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        nid = str(node.get("node_id") or "").strip()
        if not nid:
            continue
        src = jl_by_id.get(nid, {})
        reasoning = src.get("reasoning") if isinstance(src.get("reasoning"), dict) else {}
        journey_level.append(
            {
                "node_id": nid,
                "node_name": str(src.get("node_name") or node.get("node_name") or nid),
                "needed_tools": _dict_items(src.get("needed_tools")),
                "needed_glossary": _dict_items(src.get("needed_glossary")),
                "needed_variables": _dict_items(src.get("needed_variables")),
                "needed_retrievers": _dict_items(src.get("needed_retrievers")),
                "reasoning": {
                    "tools": str(reasoning.get("tools") or "未规划专属 tool；如需要，后续 Step5 可按子 Journey 场景补充。"),
                    "glossary": str(reasoning.get("glossary") or "未规划专属 glossary；复用全局术语库或由子 Journey 按需补充。"),
                    "variables": str(reasoning.get("variables") or "未规划专属 variable；仅保留运行时有决策价值的变量。"),
                    "retrievers": str(reasoning.get("retrievers") or "未规划专属 retriever；复用全局知识检索器或由节点按需补充。"),
                },
            }
        )

    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "main_sop_id": str(refined_sop.get("sop_id") or "main_sop_backbone_v2"),
        "agent_level": agent_level,
        "journey_level": journey_level,
    }


def apply_context_element_guardrails(
    doc: Dict[str, Any],
    *,
    sys_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Apply structural-only guardrails without injecting industry semantic items."""
    if not isinstance(doc, dict):
        return doc
    mode = _resolve_guardrail_mode(sys_cfg, "context_element_blueprint")
    doc["guardrail_mode"] = mode
    doc["guardrail_applied"] = mode != "off"
    if mode == "legacy_industry_templates":
        doc["guardrail_warning"] = "legacy_industry_templates is deprecated; no industry semantic items are injected."
    return doc


def enrich_context_element_blueprint_for_business(
    doc: Dict[str, Any],
    *,
    business_desc: str = "",
    business_scenario: str = "",
    clarification_snippet: str = "",
) -> Dict[str, Any]:
    """Backward-compatible alias. Industry enrichment is disabled; only structural guardrails remain."""
    return apply_context_element_guardrails(doc, sys_cfg=None)


def _prune_wrong_language_context_elements(doc: Dict[str, Any], primary_language: str) -> Dict[str, Any]:
    """剔除 variables/tools/glossary 中语言明显不符的描述字段。"""
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    agent_level = dict(out.get("agent_level") or {})
    for key, fields in (
        ("variables", ("description", "title")),
        ("tools", ("description", "reason")),
        ("glossary_terms", ("description", "name")),
        ("retrievers", ("description", "title", "query_intent")),
    ):
        items = [dict(x) for x in _dict_items(agent_level.get(key))]
        kept, removed = filter_items_wrong_language(items, primary_language, field_keys=fields)
        if removed:
            logger.warning(
                "Context element blueprint pruned wrong-language %s: removed=%d",
                key,
                len(removed),
            )
        agent_level[key] = kept
    journey_level: List[Dict[str, Any]] = []
    for node in _dict_items(out.get("journey_level")):
        local = dict(node)
        for key, fields in (
            ("needed_variables", ("description", "title")),
            ("needed_tools", ("description", "reason")),
            ("needed_retrievers", ("description", "title", "query_intent")),
        ):
            items = [dict(x) for x in _dict_items(local.get(key))]
            kept, removed = filter_items_wrong_language(items, primary_language, field_keys=fields)
            if removed:
                logger.warning(
                    "Context element blueprint pruned wrong-language journey %s: node=%s removed=%d",
                    key,
                    local.get("node_id"),
                    len(removed),
                )
            local[key] = kept
        journey_level.append(local)
    out["agent_level"] = agent_level
    out["journey_level"] = journey_level
    return out


def build_heuristic_context_element_blueprint(refined_sop: Dict[str, Any], *, source: str = "heuristic") -> Dict[str, Any]:
    doc = normalize_context_element_blueprint(refined_sop=refined_sop, parsed={})
    doc["source"] = source
    doc["guardrail_mode"] = "off"
    return doc


async def _call_context_element_blueprint_llm(
    *,
    agent: Any,
    sys_prompt: str,
    user_tpl: str,
    payload: Dict[str, Any],
    language_instruction: str,
    timeout_sec: float,
    attempt: int,
    task_id: str = "",
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    prompt = (
        user_tpl.replace("{language_instruction}", language_instruction)
        .replace("{context_element_input_json}", json.dumps(payload, ensure_ascii=False, indent=2))
    )
    logger.info(
        "Context element blueprint LLM attempt {}: timeout={:.1f}s payload_chars={}",
        attempt,
        timeout_sec,
        len(prompt),
    )
    task = asyncio.create_task(
        agent.call_llm(
            f"{sys_prompt}\n\n{prompt}",
            context={
                "task": "context_element_blueprint",
                "attempt": attempt,
                "task_id": task_id,
                "outer_timeout_sec": timeout_sec,
            },
        )
    )
    done, _pending = await asyncio.wait({task}, timeout=timeout_sec)
    if not done:
        task.cancel()

        def _consume_late_result(completed: asyncio.Task[Any]) -> None:
            try:
                completed.result()
            except BaseException:
                pass

        task.add_done_callback(_consume_late_result)
        raise TimeoutError(
            f"context_element_blueprint exceeded hard deadline {timeout_sec:.1f}s"
        )
    response = task.result()
    obj = repair_json(str(response or "").strip(), return_objects=True)
    parsed = obj if isinstance(obj, dict) else None
    if parsed is None:
        raise ValueError("context_element_blueprint LLM response is not a JSON object")
    return parsed, {"attempt": attempt, "response_chars": len(str(response or ""))}


async def generate_and_write_context_element_blueprint(
    *,
    orchestrator: Any,
    refined_sop: Dict[str, Any],
    child_journey_blueprint: Optional[Dict[str, Any]],
    business_desc: str,
    business_scenario: str,
    step3_output_dir: Path,
    mock_mode: bool,
    sys_cfg: Dict[str, Any],
    glossary_payload: Optional[Dict[str, Any]] = None,
    main_sop_markdown: str = "",
    clarification_snippet: str = "",
    primary_language: str = "zh-CN",
    supported_languages: Optional[List[str]] = None,
    use_llm: Optional[bool] = None,
    runtime_context_payloads: Optional[List[Dict[str, Any]]] = None,
    task_id: str = "",
    agent_scenario: str = "",
    source_sop_text: str = "",
    confirmed_variables: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    cfg = (sys_cfg.get("context_element_blueprint", {}) or {}) if isinstance(sys_cfg, dict) else {}
    if not bool(cfg.get("enabled", True)):
        return None, {"mode": "disabled"}

    out_path = Path(step3_output_dir) / CONTEXT_ELEMENT_BLUEPRINT_FILENAME
    meta: Dict[str, Any] = {"path": str(out_path), "mode": "unknown"}

    if use_llm is not None or runtime_context_payloads is not None:
        from .sop_variable_extract import extract_variables_from_sop_context

        source_variables = extract_variables_from_sop_context(
            sop_text=main_sop_markdown,
            nodes=refined_sop.get("main_sop_nodes") or [],
            business_desc=business_desc,
            business_scenario=business_scenario,
            max_variables=20,
        )
        runtime_variables = extract_variables_from_sop_context(
            sop_text=json.dumps(runtime_context_payloads or [], ensure_ascii=False),
            max_variables=20,
        )
        source_ids = {str(item.get("id") or "") for item in source_variables}
        gaps = [
            item for item in runtime_variables
            if str(item.get("id") or "") not in source_ids
        ]
        variables = [*source_variables, *gaps]
        doc = normalize_context_element_blueprint(refined_sop=refined_sop, parsed={})
        doc["agent_level"]["variables"] = variables
        doc = apply_context_element_guardrails(doc, sys_cfg=sys_cfg)
        meta.update({"mode": "deterministic", "llm_attempts": 0})

        fallback_enabled = bool(cfg.get("llm_fallback_on_explicit_gaps", True))
        if bool(use_llm) and fallback_enabled and gaps:
            try:
                await orchestrator.initialize_agent(
                    agent_type="CoordinatorAgent",
                    agent_name="ContextElementBlueprintPlanner",
                )
                agent = orchestrator.agents.get("ContextElementBlueprintPlanner")
                if agent is None:
                    raise RuntimeError("ContextElementBlueprintPlanner init failed")
                gap_ids = [str(item.get("id") or "") for item in gaps]
                prompt = (
                    "补齐下列运行时 variable 的描述。仅输出 JSON："
                    '{"variables":[{"id":"...","description":"...","source_evidence":"..."}]}。\n'
                    + json.dumps(
                        {"gap_ids": gap_ids, "runtime_payloads": runtime_context_payloads},
                        ensure_ascii=False,
                    )
                )
                raw = await agent.call_llm(
                    prompt,
                    context={
                        "task": "context_variable_gap_fallback",
                        "call_purpose": "api3.step3.variables.gap_fallback",
                        "llm_connection_retry_count": 0,
                    },
                )
                parsed = repair_json(str(raw or ""), return_objects=True)
                accepted = {
                    str(item.get("id") or ""): item
                    for item in (parsed.get("variables") if isinstance(parsed, dict) else []) or []
                    if isinstance(item, dict) and str(item.get("id") or "") in gap_ids
                }
                doc["agent_level"]["variables"] = [
                    accepted.get(str(item.get("id") or ""), item)
                    for item in variables
                ]
                meta.update(
                    {
                        "mode": "deterministic_with_gap_fallback",
                        "llm_attempts": 1,
                        "accepted_fallback_variables": len(accepted),
                    }
                )
            except Exception as exc:
                meta.update(
                    {
                        "mode": "deterministic_after_fallback_failure",
                        "llm_attempts": 1,
                        "warnings": ["variable_gap_fallback_failed"],
                        "llm_error": _format_exception(exc),
                    }
                )
        doc["source"] = meta["mode"]
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return doc, meta

    if mock_mode:
        doc = build_heuristic_context_element_blueprint(refined_sop, source="heuristic_mock")
        doc = apply_context_element_guardrails(doc, sys_cfg=sys_cfg)
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return doc, {"path": str(out_path), "mode": "heuristic_mock"}

    # 上下文元素不再使用 DeepResearch 调研（Tools/Glossary/Variables 规划不需要外部检索）
    dr_snippet = ""

    sys_prompt = _load_prompt("context_element_blueprint_system.txt")
    user_tpl = _load_prompt("context_element_blueprint_user.txt")
    if not sys_prompt or not user_tpl:
        doc = normalize_context_element_blueprint(refined_sop=refined_sop, parsed={})
        doc["source"] = "normalize_only_prompt_missing"
        out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return doc, {"path": str(out_path), "mode": "prompt_missing_normalize"}

    payload = {
        "agent_scenario": agent_scenario,
        "source_sop_text": (source_sop_text or "")[:8000] if confirmed_variables is None else "",
        "confirmed_variable_ids": [
            str(item.get("id") or "") for item in (confirmed_variables or [])
            if isinstance(item, dict) and str(item.get("id") or "")
        ] if confirmed_variables is not None else None,
        "confirmed_variables": [
            {
                "id": str(item.get("id") or ""),
                "source_evidence": str(item.get("source_evidence") or ""),
                "value_source": str(item.get("value_source") or ""),
            }
            for item in (confirmed_variables or []) if isinstance(item, dict)
        ] if confirmed_variables is not None else None,
        "business_desc": business_desc,
        "business_scenario": business_scenario,
        "main_sop_nodes": [
            _planning_node_view(node)
            for node in _dict_items(refined_sop.get("main_sop_nodes"))
        ],
        "child_journey_blueprint": (child_journey_blueprint or {}).get("nodes", []) if isinstance(child_journey_blueprint, dict) else [],
        "existing_glossary_terms": (glossary_payload or {}).get("terms", []) if isinstance(glossary_payload, dict) else [],
        "deep_research_snippet": (dr_snippet or "")[:4500],
        "main_sop_markdown": (main_sop_markdown or "")[:2500],
        "clarification_snippet": (clarification_snippet or "")[:2500],
    }
    langs = supported_languages or [primary_language]
    language_instruction = build_final_sop_language_instruction(primary_language, langs)
    parsed: Optional[Dict[str, Any]] = None
    llm_attempts = _safe_int(cfg.get("llm_attempts", cfg.get("llm_max_attempts", 2)), 2, min_value=1, max_value=4)
    max_nodes_per_call = _safe_int(cfg.get("llm_max_nodes_per_call", 12), 12, min_value=1, max_value=100)
    llm_timeout_sec = _safe_float(cfg.get("llm_timeout_sec", 180), 180.0, min_value=30.0, max_value=1800.0)
    retry_delay_sec = _safe_float(cfg.get("llm_retry_delay_sec", 2), 2.0, min_value=0.0, max_value=60.0)
    last_error: Optional[Exception] = None
    payload_chunks = _blueprint_payload_chunks(payload, max_nodes_per_call)
    completed_chunks: List[Dict[str, Any]] = []
    total_attempts = 0
    try:
        await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="ContextElementBlueprintPlanner")
        agent = orchestrator.agents.get("ContextElementBlueprintPlanner")
        if agent is None:
            raise RuntimeError("ContextElementBlueprintPlanner init failed")
        for chunk_index, chunk_payload in enumerate(payload_chunks, start=1):
            expected_ids = {
                str(node.get("node_id") or "").strip()
                for node in chunk_payload["main_sop_nodes"]
                if str(node.get("node_id") or "").strip()
            }
            for attempt in range(1, llm_attempts + 1):
                total_attempts += 1
                try:
                    chunk_result, attempt_meta = await _call_context_element_blueprint_llm(
                        agent=agent,
                        sys_prompt=sys_prompt,
                        user_tpl=user_tpl,
                        payload=chunk_payload,
                        language_instruction=language_instruction,
                        timeout_sec=llm_timeout_sec,
                        attempt=attempt,
                        task_id=task_id,
                    )
                    actual_ids = {
                        str(item.get("node_id") or "").strip()
                        for item in _dict_items(chunk_result.get("journey_level"))
                    }
                    missing_ids = expected_ids - actual_ids
                    if missing_ids:
                        raise ValueError(
                            f"context_element_blueprint chunk {chunk_index} omitted nodes: {sorted(missing_ids)}"
                        )
                    completed_chunks.append(chunk_result)
                    meta["response_chars"] = meta.get("response_chars", 0) + attempt_meta["response_chars"]
                    logger.info(
                        "Context element blueprint chunk {}/{} completed: nodes={}",
                        chunk_index,
                        len(payload_chunks),
                        len(expected_ids),
                    )
                    break
                except Exception as e:
                    last_error = e
                    meta["failed_chunk"] = chunk_index
                    logger.warning(
                        "Context element blueprint chunk {}/{} attempt {}/{} failed: {}",
                        chunk_index,
                        len(payload_chunks),
                        attempt,
                        llm_attempts,
                        _format_exception(e),
                    )
                    if attempt < llm_attempts and retry_delay_sec > 0:
                        await asyncio.sleep(retry_delay_sec)
            if len(completed_chunks) != chunk_index:
                break
        if len(completed_chunks) == len(payload_chunks):
            parsed = _merge_blueprint_chunks(completed_chunks)
            last_error = None
    except Exception as e:
        last_error = e

    if last_error is not None and parsed is None:
        logger.warning(
            "Context element blueprint LLM failed after {} attempt(s) across {} chunk(s): {}",
            total_attempts,
            len(payload_chunks),
            _format_exception(last_error),
        )
        meta["llm_error"] = _format_exception(last_error)
    meta["llm_attempts"] = total_attempts
    meta["llm_chunks"] = len(payload_chunks)
    meta["llm_timeout_sec"] = llm_timeout_sec

    doc = normalize_context_element_blueprint(refined_sop=refined_sop, parsed=parsed)
    doc = _prune_wrong_language_context_elements(doc, primary_language)
    doc = apply_context_element_guardrails(doc, sys_cfg=sys_cfg)
    doc["deep_research_snippet"] = (dr_snippet or "")[:8000]
    doc["source"] = "llm" if parsed else "normalize_after_llm_failure"
    meta["mode"] = doc["source"]
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return doc, meta
