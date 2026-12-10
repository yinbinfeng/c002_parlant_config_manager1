"""Parlant 上下文信号目录：observation 门控 + guideline 窄动作，全部由 LLM+prompt+DeepResearch 驱动。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from json_repair import repair_json

from .logger import logger


def _extract_json_obj_from_text(text: str) -> Dict[str, Any]:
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


def load_mining_prompt(name: str) -> str:
    """加载 src/mining_agents/prompts 下的文本 prompt。"""
    return _load_prompt(name)


def render_mining_prompt(name: str, **tokens: Any) -> str:
    """加载 prompt 并用 replace 填入 {{token}}；禁止 str.format，以免 JSON 花括号冲突。

    只替换模板里的占位符，不会二次替换已经写入的动态文本。
    """
    text = _load_prompt(name)
    if not str(text or "").strip():
        logger.error("prompt template missing or empty: {}", name)
        raise FileNotFoundError(f"prompt template missing or empty: {name}")

    def _repl(match: Any) -> str:
        key = match.group(1)
        if key not in tokens:
            return match.group(0)
        value = tokens[key]
        return str(value if value is not None else "")

    return re.sub(r"\{\{([A-Za-z0-9_]+)\}\}", _repl, text)


def _load_prompt(name: str) -> str:
    prompt_path = Path(__file__).resolve().parents[1] / "prompts" / name
    if not prompt_path.exists():
        return ""
    try:
        return prompt_path.read_text(encoding="utf-8")
    except Exception:
        return ""


def build_context_signal_catalog_prompt(
    *,
    context: Dict[str, Any],
    clarification_answers_flat: Dict[str, str],
    deep_research_text: str,
    scene_catalog: str,
    opening_constraints: str,
    branch_anchors: str,
    scenario_block: str,
    language: str,
    retry: bool = False,
    language_instruction: str = "",
    failure_hint: str = "",
) -> Tuple[str, str]:
    system = _load_prompt("context_signal_catalog_system.txt")
    user_tpl = _load_prompt("context_signal_catalog_user.txt")
    if not system or not user_tpl:
        return "", ""
    retry_block = ""
    if retry:
        retry_block = (
            "【重试说明】上一轮未产出有效门控信号。请重新阅读澄清问答与 DeepResearch，"
            "至少输出 3 条有 evidence 的 agent_observations；仍无证据则输出空数组并说明 scene_analysis。\n\n"
        )
    if failure_hint:
        retry_block += f"【语言修正】{str(failure_hint).strip()}\n\n"
    user = (
        user_tpl.replace("{retry_block}", retry_block)
        .replace("{scene_catalog}", scene_catalog)
        .replace("{opening_constraints}", opening_constraints)
        .replace("{branch_anchors}", branch_anchors)
        .replace("{language}", language)
        .replace("{language_instruction}", str(language_instruction or language))
        .replace("{industry}", str(context.get("industry") or ""))
        .replace("{use_case}", str(context.get("use_case") or ""))
        .replace("{business_desc}", str(context.get("business_desc") or ""))
        .replace("{scenario_block}", scenario_block)
        .replace(
            "{clarification_answers}",
            json.dumps(clarification_answers_flat or {}, ensure_ascii=False, indent=2)[:8000],
        )
        .replace("{deep_research_text}", str(deep_research_text or "")[:6000])
    )
    return system, user


def parse_context_signal_catalog(obj: Any) -> Dict[str, Any]:
    if not isinstance(obj, dict):
        return {"scene_analysis": "", "agent_observations": [], "guideline_topics_required": []}
    obs = [dict(x) for x in _ensure_list(obj.get("agent_observations")) if isinstance(x, dict)]
    topics = [dict(x) for x in _ensure_list(obj.get("guideline_topics_required")) if isinstance(x, dict)]
    cleaned_obs: List[dict] = []
    seen_ids: set[str] = set()
    for item in obs:
        oid = str(item.get("observation_id") or "").strip()
        cond = str(item.get("condition") or "").strip()
        if not oid or not cond or oid in seen_ids:
            continue
        seen_ids.add(oid)
        cleaned_obs.append(
            {
                "observation_id": oid,
                "condition": cond,
                "remark": str(item.get("context_filter_role") or item.get("remark") or "上下文门控信号").strip(),
                "context_filter_role": str(item.get("context_filter_role") or "").strip(),
                "gates_journey_nodes": [
                    str(x).strip() for x in _ensure_list(item.get("gates_journey_nodes")) if str(x).strip()
                ],
                "gates_guideline_topics": [
                    str(x).strip() for x in _ensure_list(item.get("gates_guideline_topics")) if str(x).strip()
                ],
                "evidence": str(item.get("evidence") or "").strip(),
                "extraction_note": "llm_context_signal_catalog",
            }
        )
    return {
        "scene_analysis": str(obj.get("scene_analysis") or "").strip(),
        "agent_observations": cleaned_obs,
        "guideline_topics_required": topics,
    }


async def derive_context_signal_catalog_via_llm(
    *,
    context: Dict[str, Any],
    llm_agent: Any,
    clarification_answers_flat: Dict[str, str],
    deep_research_text: str,
    scene_catalog: str,
    opening_constraints: str,
    branch_anchors: str,
    scenario_block: str,
    language: str = "zh-CN",
    retry: bool = False,
    language_instruction: str = "",
    failure_hint: str = "",
) -> Dict[str, Any]:
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return parse_context_signal_catalog({})
    system, user = build_context_signal_catalog_prompt(
        context=context,
        clarification_answers_flat=clarification_answers_flat,
        deep_research_text=deep_research_text,
        scene_catalog=scene_catalog,
        opening_constraints=opening_constraints,
        branch_anchors=branch_anchors,
        scenario_block=scenario_block,
        language=language,
        retry=retry,
        language_instruction=language_instruction,
        failure_hint=failure_hint,
    )
    if not system or not user:
        logger.warning("context_signal_catalog prompts missing")
        return parse_context_signal_catalog({})
    try:
        response = await llm_agent.call_llm(f"{system}\n\n{user}", context)
        obj = _extract_json_obj_from_text(str(response or ""))
    except Exception as e:
        logger.warning("context_signal_catalog LLM failed: %s", e)
        return parse_context_signal_catalog({})
    catalog = parse_context_signal_catalog(obj)
    logger.info(
        "context_signal_catalog: observations=%d topics=%d retry=%s",
        len(catalog.get("agent_observations") or []),
        len(catalog.get("guideline_topics_required") or []),
        retry,
    )
    return catalog


async def ensure_context_signal_catalog_via_llm(
    *,
    catalog: Dict[str, Any],
    context: Dict[str, Any],
    llm_agent: Any,
    clarification_answers_flat: Dict[str, str],
    deep_research_text: str,
    scene_catalog: str,
    opening_constraints: str,
    branch_anchors: str,
    scenario_block: str,
    language: str = "zh-CN",
) -> Dict[str, Any]:
    """目录为空时用同一 LLM+prompt+DR 重试，禁止启发式/行业模板兜底。"""
    if _ensure_list(catalog.get("agent_observations")):
        return catalog
    logger.warning("context_signal_catalog empty; LLM retry with DeepResearch evidence")
    retried = await derive_context_signal_catalog_via_llm(
        context=context,
        llm_agent=llm_agent,
        clarification_answers_flat=clarification_answers_flat,
        deep_research_text=deep_research_text,
        scene_catalog=scene_catalog,
        opening_constraints=opening_constraints,
        branch_anchors=branch_anchors,
        scenario_block=scenario_block,
        language=language,
        retry=True,
    )
    if retried.get("agent_observations"):
        return retried
    return catalog


def observations_payload_from_catalog(
    catalog: Dict[str, Any],
    *,
    agent_id: str,
) -> Dict[str, Any]:
    obs = [dict(x) for x in _ensure_list(catalog.get("agent_observations")) if isinstance(x, dict)]
    return {
        "agent_id": agent_id,
        "remark": "业务驱动的上下文门控 observation（LLM+DR 信号目录）",
        "extraction_source": "context_signal_catalog",
        "scene_analysis": str(catalog.get("scene_analysis") or "").strip(),
        "agent_observations": obs,
    }


def apply_target_node_ids_from_catalog(
    guidelines: List[dict],
    catalog: Dict[str, Any],
) -> List[dict]:
    """将门控目录中 LLM 给出的 target_node_ids 回填到 guideline（仅结构映射，无业务硬编码）。"""
    topics = _ensure_list(catalog.get("guideline_topics_required"))
    topic_nodes: Dict[str, List[str]] = {}
    for t in topics:
        if not isinstance(t, dict):
            continue
        topic = str(t.get("topic") or "").strip()
        nodes = [str(x).strip() for x in _ensure_list(t.get("target_node_ids")) if str(x).strip()]
        if topic and nodes:
            topic_nodes[topic] = nodes
    if not topic_nodes:
        return guidelines
    out: List[dict] = []
    for g in guidelines:
        if not isinstance(g, dict):
            continue
        row = dict(g)
        if row.get("target_node_ids"):
            out.append(row)
            continue
        topic_ref = str(row.get("topic") or row.get("source_topic") or "").strip()
        if topic_ref and topic_ref in topic_nodes:
            row["target_node_ids"] = topic_nodes[topic_ref]
        out.append(row)
    return out


def detect_mirror_observation_conditions(
    guidelines: List[dict],
    observations: List[dict],
) -> List[Dict[str, str]]:
    """结构校验：observation.condition 与 bind_guideline 的 condition 完全相同即为镜像。"""
    gl_by_id = {
        str(g.get("guideline_id") or "").strip(): str(g.get("condition") or "").strip()
        for g in guidelines
        if isinstance(g, dict) and str(g.get("guideline_id") or "").strip()
    }
    mirrors: List[Dict[str, str]] = []
    for o in observations:
        if not isinstance(o, dict):
            continue
        o_cond = str(o.get("condition") or "").strip()
        oid = str(o.get("observation_id") or "").strip()
        for gid in _ensure_list(o.get("bind_guideline_ids")):
            gid_s = str(gid).strip()
            gc = gl_by_id.get(gid_s, "")
            if o_cond and gc and o_cond == gc:
                mirrors.append(
                    {
                        "observation_id": oid,
                        "guideline_id": gid_s,
                        "condition": o_cond,
                    }
                )
    return mirrors


def _build_mirror_retry_block(mirrors: List[Dict[str, str]]) -> str:
    if not mirrors:
        return ""
    lines = [
        "【上轮精炼未通过 - 必须修正】以下 observation 与绑定 guideline 的 condition 完全相同（禁止镜像）："
    ]
    for m in mirrors[:8]:
        lines.append(
            f"- {m.get('observation_id')} 镜像 {m.get('guideline_id')}: 「{m.get('condition', '')[:200]}」"
        )
    lines.append(
        "请将上述 observation.condition **加宽**为可从用户对话直接观测的门控状态；"
        "对应 guideline.condition 保持更窄的动作触发。禁止两者文本相同。\n"
    )
    return "\n".join(lines) + "\n"


def refine_observation_remarks_as_context_filters(
    observations: List[dict],
    *,
    primary_language: str = "zh-CN",
) -> List[dict]:
    from .language_utils import contains_cjk_text, is_english_language

    default_remark = (
        "Context gate: when matched, related guidelines may enter agent context."
        if is_english_language(primary_language)
        else "上下文门控：匹配时允许相关 guideline 进入 agent 上下文"
    )
    legacy_zh_remark_prefixes = ("宽口径门控：", "上下文门控", "上下文触发信号")
    out: List[dict] = []
    for o in observations:
        if not isinstance(o, dict):
            continue
        row = dict(o)
        role = str(row.get("context_filter_role") or "").strip()
        remark = str(row.get("remark") or "").strip()
        if role:
            row["remark"] = role
        elif is_english_language(primary_language) and contains_cjk_text(remark):
            row["remark"] = default_remark
        elif not remark or any(remark.startswith(p) for p in legacy_zh_remark_prefixes):
            row["remark"] = default_remark
        out.append(row)
    return out


async def refine_context_signal_package_via_llm(
    *,
    llm_agent: Any,
    context: Dict[str, Any],
    guidelines: List[dict],
    observations: List[dict],
    context_signal_catalog: Dict[str, Any] | None = None,
    deep_research_text: str = "",
    max_mirror_retries: int = 2,
) -> Tuple[List[dict], List[dict], List[str]]:
    """LLM 精炼门控分层：去重 guideline、修正宽/窄 condition、对齐 dependencies。"""
    if llm_agent is None or not hasattr(llm_agent, "call_llm"):
        return guidelines, observations, ["llm_refine_skipped:no_agent"]
    system = _load_prompt("context_signal_package_refine_system.txt")
    user_tpl = _load_prompt("context_signal_package_refine_user.txt")
    if not system or not user_tpl:
        return guidelines, observations, ["llm_refine_skipped:prompt_missing"]
    catalog = dict(context_signal_catalog or {})
    gl_work = [dict(x) for x in guidelines if isinstance(x, dict)]
    obs_work = [dict(x) for x in observations if isinstance(x, dict)]
    all_notes: List[str] = []
    mirror_retry_block = ""

    for attempt in range(max_mirror_retries + 1):
        user = (
            user_tpl.replace("{mirror_retry_block}", mirror_retry_block)
            .replace("{scene_analysis}", str(catalog.get("scene_analysis") or "")[:2000])
            .replace("{context_signal_catalog_json}", json.dumps(catalog, ensure_ascii=False, indent=2)[:6000])
            .replace("{deep_research_text}", str(deep_research_text or "")[:4000])
            .replace("{observations_json}", json.dumps(obs_work, ensure_ascii=False, indent=2)[:6000])
            .replace("{guidelines_json}", json.dumps(gl_work, ensure_ascii=False, indent=2)[:8000])
        )
        try:
            response = await llm_agent.call_llm(f"{system}\n\n{user}", context)
            obj = _extract_json_obj_from_text(str(response or ""))
        except Exception as e:
            logger.warning("context_signal_package_refine LLM failed: %s", e)
            return guidelines, observations, [f"llm_refine_failed:{e}"]
        gl_out = [dict(x) for x in _ensure_list(obj.get("agent_guidelines")) if isinstance(x, dict)]
        obs_out = [dict(x) for x in _ensure_list(obj.get("agent_observations")) if isinstance(x, dict)]
        notes = [str(x) for x in _ensure_list(obj.get("refinement_notes")) if str(x).strip()]
        if not gl_out:
            gl_out = gl_work
        if not obs_out:
            obs_out = obs_work
        obs_out = refine_observation_remarks_as_context_filters(
            obs_out,
            primary_language=str(context.get("primary_language") or "zh-CN"),
        )
        all_notes.extend(notes)
        mirrors = detect_mirror_observation_conditions(gl_out, obs_out)
        if not mirrors or attempt >= max_mirror_retries:
            if mirrors:
                all_notes.append(f"mirror_conditions_remain:{len(mirrors)}")
            logger.info(
                "context_signal_package_refine: guidelines=%d observations=%d notes=%d mirrors=%d attempt=%d",
                len(gl_out),
                len(obs_out),
                len(all_notes),
                len(mirrors),
                attempt,
            )
            return gl_out, obs_out, all_notes
        mirror_retry_block = _build_mirror_retry_block(mirrors)
        gl_work, obs_work = gl_out, obs_out
        logger.warning(
            "context_signal_package_refine mirror retry %d: %d pairs",
            attempt + 1,
            len(mirrors),
        )
    return gl_work, obs_work, all_notes


async def apply_context_signal_quality_pass_via_llm(
    *,
    guidelines_payload: Dict[str, Any],
    observations_payload: Dict[str, Any],
    context_signal_catalog: Dict[str, Any],
    context: Dict[str, Any],
    llm_agent: Any,
    deep_research_text: str = "",
) -> Tuple[Dict[str, Any], Dict[str, Any], List[str]]:
    gp = dict(guidelines_payload or {})
    op = dict(observations_payload or {})
    gl = [dict(x) for x in _ensure_list(gp.get("agent_guidelines")) if isinstance(x, dict)]
    obs = [dict(x) for x in _ensure_list(op.get("agent_observations")) if isinstance(x, dict)]
    gl = apply_target_node_ids_from_catalog(gl, context_signal_catalog)
    gl, obs, notes = await refine_context_signal_package_via_llm(
        llm_agent=llm_agent,
        context=context,
        guidelines=gl,
        observations=obs,
        context_signal_catalog=context_signal_catalog,
        deep_research_text=deep_research_text,
    )
    gp["agent_guidelines"] = gl
    op["agent_observations"] = obs
    if context_signal_catalog.get("scene_analysis"):
        op["scene_analysis"] = str(context_signal_catalog.get("scene_analysis") or "").strip()
    return gp, op, notes
