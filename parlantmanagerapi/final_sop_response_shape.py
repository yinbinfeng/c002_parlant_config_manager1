"""接口 3 返回前：仅裁剪/重排 final_sop JSON，不改变 Step3–Step9 落盘产物。"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Dict, List, Tuple

from src.mining_agents.utils.business_text_utils import dedupe_business_text
from src.mining_agents.utils.parlant_element_policy import (
    generate_agent_observability_enabled,
    generate_agent_observations_enabled,
    generate_sop_observations_enabled,
    generate_user_profiles_in_package_enabled,
    strip_observation_links_from_guidelines,
)
from src.mining_agents.utils.runtime_payload_shape import (
    normalize_agent_guidelines_payload,
    normalize_sop_guidelines_payload,
    strip_source_fields,
)
from src.mining_agents.utils.runtime_canned_response_shape import normalize_agent_canned_responses_payload
from src.mining_agents.utils.runtime_glossary_shape import normalize_glossary_master_payload
from src.mining_agents.utils.runtime_tool_filter import filter_and_normalize_agent_tool_files
from src.mining_agents.utils.retriever_normalization import normalize_retriever_record
from src.mining_agents.utils.variable_values_enrichment import parse_variable_values_from_description


GUIDELINE_ID_MAX_LENGTH = 32


def _compact_guideline_ids_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """Compact oversized legacy IDs and rewrite every known reference."""

    out = deepcopy(final_sop)
    section = out.get("guidelines")
    if not isinstance(section, dict):
        return out
    rows = [
        item
        for key in ("agent_guidelines", "sop_scoped_guidelines")
        for item in (section.get(key) or [])
        if isinstance(item, dict)
    ]
    used = {
        str(item.get("guideline_id") or "").strip()
        for item in rows
        if str(item.get("guideline_id") or "").strip()
    }
    id_map: Dict[str, str] = {}
    next_index = 1
    for item in rows:
        old_id = str(item.get("guideline_id") or "").strip()
        if not old_id or len(old_id) <= GUIDELINE_ID_MAX_LENGTH:
            continue
        while f"gl_{next_index:03d}" in used:
            next_index += 1
        new_id = f"gl_{next_index:03d}"
        next_index += 1
        id_map[old_id] = new_id
        used.add(new_id)
        item["guideline_id"] = new_id
    if not id_map:
        return out

    reference_keys = {
        "bind_guideline_ids",
        "guideline_ids",
        "dependencies",
        "sop_global_bind_guideline_ids",
    }

    def rewrite(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key in reference_keys and isinstance(child, list):
                    value[key] = [id_map.get(str(ref), ref) for ref in child]
                else:
                    rewrite(child)
        elif isinstance(value, list):
            for child in value:
                rewrite(child)

    rewrite(out)
    return out
from src.mining_agents.utils.runtime_variable_filter import filter_and_normalize_agent_variables
from src.mining_agents.utils.runtime_variable_filter import _is_main_sop_path

# 接口 3 返回中始终剔除（与 Step7 开关无关，避免旧包/配置误开漏出）
_ALWAYS_DROP_FROM_API_RETURN = frozenset(
    {
        "00_agent_base/agent_observability.json",
        "00_agent_base/agent_user_profiles.json",
    }
)
_FINAL_SOP_TOP_KEY_ORDER: Tuple[str, ...] = (
    "agentId",
    "productionReady",
    "productionReadyReasons",
    "packageSource",
    "validationPassed",
    "complianceGatePassed",
    "complianceWarnings",
    "highValueBlueprintSummary",
    "fullAgent",
)

# 接口 3 返回：从各 JSON 文件中剔除（落盘产物不变）
_METADATA_API_STRIP_KEYS = frozenset(
    {
        "default_language",
        "supported_languages",
        "runtime_enabled",
        "runtime_binding_name",
        "status",
        "conversation_timeout",
        "playground_port",
        "remark",
        "variables",
    }
)
_AGENT_FILE_API_STRIP_KEYS = frozenset({"agent_id", "remark"})
_SOP_TOP_API_STRIP_KEYS = frozenset({"timeout", "relationship_map"})
_SOP_CANNED_FILE_API_STRIP_KEYS = frozenset(
    {"remark", "extraction_source", "extraction_time"}
)
_TRANSITION_API_STRIP_KEYS = frozenset({"edge_kind"})
# 扁平 final_sop.tools[] 返回前剔除（权威 variables 在 final_sop.variables）
_TOOL_ITEM_API_STRIP_KEYS = frozenset({"state_ids", "guideline_ids"})
# 扁平 final_sop.guidelines.agent_guidelines[] 返回前剔除（落盘保留，仅 HTTP 响应裁剪）
_GUIDELINE_ITEM_API_STRIP_KEYS = frozenset(
    {
        "canned_response_id",
        "canned_response_ids",
        "target_node_ids",
        "source",
        "dependencies",
        "evidence",
    }
)
_OBSERVATION_ITEM_API_STRIP_KEYS = frozenset(
    {
        "source_sop_id",
        "source_node_id",
        "source_node_name",
        "extraction_note",
        "remark",
    }
)
_GLOSSARY_WRAPPER_API_STRIP_KEYS = frozenset({"agent_id", "remark"})
# 扁平 final_sop.retrievers.retrievers[] 返回前剔除（落盘保留，仅 HTTP 响应裁剪）
_RETRIEVER_ITEM_API_STRIP_KEYS = frozenset({"used_by", "source_node_id", "source_journey"})
_RETRIEVER_API_FIELD_ORDER: Tuple[str, ...] = (
    "id",
    "name",
    "title",
    "description",
    "query_intent",
    "scope",
    "retriever_id",
)
_VARIABLE_API_FIELD_ORDER: Tuple[str, ...] = (
    "id",
    "name",
    "title",
    "description",
    "values",
    "scope",
)
_GUIDELINES_WRAPPER_API_STRIP_KEYS = frozenset({"agent_id", "remark", "agent_observations"})
_CANNED_WRAPPER_API_STRIP_KEYS = frozenset({"agent_id", "remark"})
_OBSERVATIONS_WRAPPER_API_STRIP_KEYS = frozenset(
    {"agent_id", "remark", "extraction_source", "extraction_time"}
)

# journey 内文件顺序
_JOURNEY_FILE_ORDER: Tuple[str, ...] = (
    "sop.json",
    "sop_guidelines.json",
    "sop_canned_responses.json",
)

_TEXT_DEDUPE_KEYS = frozenset(
    {
        "agent_description",
        "target_market",
        "primary_use_case",
        "description",
        "remark",
        "query_intent",
    }
)


def _journey_rank(journey_name: str) -> Tuple[int, str]:
    name = (journey_name or "").lower()
    if name.startswith("main"):
        return (0, name)
    if name.startswith("branch"):
        return (1, name)
    if name.startswith("edge"):
        return (2, name)
    return (3, name)


def _agent_file_sort_key(rel_path: str) -> Tuple[int, int, int, str]:
    """00_base → 01_rules → 02_journeys(main→branch→edge) → 03_tools。"""
    path = str(rel_path or "")
    if path.startswith("00_agent_base/"):
        return (0, 0, 0, path)
    if path.startswith("01_agent_rules/"):
        return (1, 0, 0, path)
    if path.startswith("02_journeys/"):
        parts = path.split("/")
        journey = parts[1] if len(parts) > 1 else ""
        fname = parts[-1] if parts else ""
        try:
            f_idx = _JOURNEY_FILE_ORDER.index(fname)
        except ValueError:
            f_idx = 99
        j_rank = _journey_rank(journey)
        return (2, j_rank[0], f_idx, path)
    if path.startswith("03_tools/"):
        return (3, 0, 0, path)
    return (9, 0, 0, path)


def _trim_text_value(value: Any, *, max_len: int = 520) -> Any:
    if not isinstance(value, str):
        return value
    text = dedupe_business_text(value)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        return text[: max_len - 1].rstrip("，、；;,. ") + "…"
    return text


def _dedupe_text_fields_in_obj(obj: Any) -> None:
    if isinstance(obj, dict):
        for key, val in list(obj.items()):
            if key in _TEXT_DEDUPE_KEYS and isinstance(val, str):
                obj[key] = _trim_text_value(val)
            else:
                _dedupe_text_fields_in_obj(val)
    elif isinstance(obj, list):
        for item in obj:
            _dedupe_text_fields_in_obj(item)


def _should_drop_agent_file(
    rel_path: str,
    *,
    include_sop_observations: bool,
    include_agent_observations: bool = True,
    include_agent_observability: bool = True,
    include_user_profiles: bool = True,
) -> bool:
    path = str(rel_path or "")
    if path in _ALWAYS_DROP_FROM_API_RETURN:
        return True
    if path == "00_agent_base/relation_overview.json" or path.endswith("/relation_summary.json"):
        return True
    if not include_sop_observations and path.endswith("/sop_observations.json"):
        return True
    if not include_agent_observations and path == "01_agent_rules/agent_observations.json":
        return True
    if not include_agent_observability and path == "00_agent_base/agent_observability.json":
        return True
    if not include_user_profiles and path == "00_agent_base/agent_user_profiles.json":
        return True
    return False


def _reorder_top_level(payload: Dict[str, Any]) -> Dict[str, Any]:
    ordered: Dict[str, Any] = {}
    for key in _FINAL_SOP_TOP_KEY_ORDER:
        if key in payload:
            ordered[key] = payload[key]
    for key, value in payload.items():
        if key not in ordered:
            ordered[key] = value
    return ordered


_SOP_INTERNAL_METADATA_KEYS = frozenset(
    {
        "fallback_source",
        "fallback_warning",
        "child_sop_generation_meta",
        "parlant_journey",
        "child_journey_activation_meta",
        "parent_child_relation",
        "split_decision_reason",
        "keep_mode",
        "keep_reason",
    }
)


def format_main_sop_title(agent_name: str | None) -> str:
    name = str(agent_name or "").strip()
    return f"{name} main sop" if name else "main sop"


def _should_apply_agent_name_main_sop_title(default_language: str) -> bool:
    """zh-CN 沿用 agentName + main sop；其它主语言保留 Step7 落盘的 sop_title。"""
    lang = str(default_language or "").strip().lower()
    return bool(lang) and lang.startswith("zh")


def _is_child_sop(sop: Dict[str, Any], rel_path: str) -> bool:
    sop_type = str(sop.get("sop_type") or "").strip().lower()
    if sop_type in {"branch", "edge"}:
        return True
    path = str(rel_path or "")
    return "/branch_" in path or "/edge_" in path


def _strip_exit_conditions_from_sop(sop: Dict[str, Any]) -> None:
    states = sop.get("sop_states")
    if not isinstance(states, list):
        return
    for state in states:
        if isinstance(state, dict):
            state.pop("exit_condition", None)


def _strip_sop_internal_metadata(sop: Dict[str, Any]) -> None:
    for key in _SOP_INTERNAL_METADATA_KEYS:
        sop.pop(key, None)


def _strip_child_sop_state_fields(sop: Dict[str, Any]) -> None:
    states = sop.get("sop_states")
    if not isinstance(states, list):
        return
    for state in states:
        if isinstance(state, dict):
            state.pop("bind_guideline_ids", None)
            state.pop("transition_compiler_legacy_condition", None)


def _strip_transition_internal_fields(sop: Dict[str, Any]) -> None:
    for state in sop.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        for tr in state.get("transitions") or []:
            if isinstance(tr, dict):
                for key in _TRANSITION_API_STRIP_KEYS:
                    tr.pop(key, None)


def _strip_dict_keys_inplace(obj: Dict[str, Any], keys: frozenset[str]) -> None:
    for key in keys:
        obj.pop(key, None)


def trim_grouped_flat_tools_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：裁剪 tools 段冗余字段，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    tools_section = final_sop.get("tools")
    if not isinstance(tools_section, dict):
        return final_sop
    trimmed = dict(tools_section)
    trimmed.pop("variables", None)
    tools_list = trimmed.get("tools")
    if isinstance(tools_list, list):
        trimmed["tools"] = [
            {k: v for k, v in item.items() if k not in _TOOL_ITEM_API_STRIP_KEYS}
            if isinstance(item, dict)
            else item
            for item in tools_list
        ]
    out = dict(final_sop)
    out["tools"] = trimmed
    return out


def _normalize_scope_for_api(value: Any) -> str:
    return str(value or "").strip().lower()


def _normalize_guideline_item_for_api(item: dict) -> dict:
    row = {k: v for k, v in item.items() if k not in _GUIDELINE_ITEM_API_STRIP_KEYS}
    if "scope" in row:
        row["scope"] = _normalize_scope_for_api(row.get("scope"))
    row["priority"] = 1
    return row


def trim_grouped_flat_guidelines_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：裁剪 guidelines 冗余字段（global+journey 两类同对象收纳），落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    guidelines_section = final_sop.get("guidelines")
    if not isinstance(guidelines_section, dict):
        return final_sop
    trimmed = {k: v for k, v in guidelines_section.items() if k not in _GUIDELINES_WRAPPER_API_STRIP_KEYS}
    for list_key in ("agent_guidelines", "sop_scoped_guidelines"):
        gl_list = trimmed.get(list_key)
        if isinstance(gl_list, list):
            trimmed[list_key] = [
                _normalize_guideline_item_for_api(item) if isinstance(item, dict) else item
                for item in gl_list
            ]
    out = dict(final_sop)
    out["guidelines"] = trimmed
    return out


def _order_fields(row: dict, order: Tuple[str, ...]) -> dict:
    out: Dict[str, Any] = {}
    for key in order:
        if key in row:
            out[key] = row[key]
    for key, value in row.items():
        if key not in out:
            out[key] = value
    return out


def _normalize_retriever_item_for_api(item: dict) -> dict:
    row = normalize_retriever_record(item)
    if not row:
        row = dict(item or {})
    row = {k: v for k, v in row.items() if k not in _RETRIEVER_ITEM_API_STRIP_KEYS}
    rid = str(row.get("id") or row.get("retriever_id") or row.get("name") or "").strip()
    if rid:
        row["id"] = rid
        row["name"] = rid
        row["retriever_id"] = str(row.get("retriever_id") or rid).strip()
    if not str(row.get("description") or "").strip():
        row["description"] = (
            str(row.get("query_intent") or row.get("title") or rid).strip()
        )
    return _order_fields(row, _RETRIEVER_API_FIELD_ORDER)


def _normalize_variable_item_for_api(item: dict) -> dict:
    row = dict(item or {})
    vid = str(row.get("id") or row.get("name") or row.get("title") or "").strip()
    if vid:
        row["id"] = vid
        row["name"] = str(row.get("name") or vid).strip()
        row["title"] = str(row.get("title") or vid).strip()
    if "default_value" in row:
        if "values" in row and "allowed_values" not in row:
            row["allowed_values"] = row["values"]
        row.pop("values", None)
    else:
        existing = row.get("values")
        if isinstance(existing, list) and existing:
            row["values"] = existing
        else:
            row["values"] = parse_variable_values_from_description(row.get("description"))
    return _order_fields(row, _VARIABLE_API_FIELD_ORDER)


def trim_grouped_flat_retrievers_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：统一 retriever 字段并裁剪冗余，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    retrievers_section = final_sop.get("retrievers")
    if not isinstance(retrievers_section, dict):
        return final_sop
    trimmed = dict(retrievers_section)
    ret_list = trimmed.get("retrievers")
    if isinstance(ret_list, list):
        trimmed["retrievers"] = [
            _normalize_retriever_item_for_api(item) if isinstance(item, dict) else item
            for item in ret_list
        ]
    out = dict(final_sop)
    out["retrievers"] = trimmed
    return out


def trim_grouped_flat_variables_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：为 variables 补充 values 列表，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    variables_section = final_sop.get("variables")
    if not isinstance(variables_section, dict):
        return final_sop
    trimmed = dict(variables_section)
    var_list = trimmed.get("variables")
    if isinstance(var_list, list):
        trimmed["variables"] = [
            _normalize_variable_item_for_api(item) if isinstance(item, dict) else item
            for item in var_list
        ]
    out = dict(final_sop)
    out["variables"] = trimmed
    return out


def trim_grouped_flat_agent_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：裁剪 agent 运行时/落盘元数据，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    agent = final_sop.get("agent")
    if not isinstance(agent, dict):
        return final_sop
    out = dict(final_sop)
    out["agent"] = {k: v for k, v in agent.items() if k not in _METADATA_API_STRIP_KEYS}
    return out


def trim_grouped_flat_canned_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：裁剪 canned_responses 包装元数据，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    section = final_sop.get("canned_responses")
    if not isinstance(section, dict):
        return final_sop
    trimmed = {k: v for k, v in section.items() if k not in _CANNED_WRAPPER_API_STRIP_KEYS}
    out = dict(final_sop)
    out["canned_responses"] = trimmed
    return out


def trim_grouped_flat_observations_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：裁剪 observations 包装/元素元数据，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    section = final_sop.get("observations")
    if not isinstance(section, dict):
        return final_sop
    trimmed = {k: v for k, v in section.items() if k not in _OBSERVATIONS_WRAPPER_API_STRIP_KEYS}
    obs_list = trimmed.get("agent_observations")
    if isinstance(obs_list, list):
        trimmed["agent_observations"] = [
            {k: v for k, v in item.items() if k not in _OBSERVATION_ITEM_API_STRIP_KEYS}
            if isinstance(item, dict)
            else item
            for item in obs_list
        ]
    out = dict(final_sop)
    out["observations"] = trimmed
    return out


def trim_grouped_flat_glossary_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop：裁剪 glossary 包装元数据，落盘产物不变。"""
    if not isinstance(final_sop, dict):
        return final_sop
    section = final_sop.get("glossary")
    if not isinstance(section, dict):
        return final_sop
    trimmed = {k: v for k, v in section.items() if k not in _GLOSSARY_WRAPPER_API_STRIP_KEYS}
    out = dict(final_sop)
    out["glossary"] = trimmed
    return out


def _prefer_state_chat_state_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve the legacy instruction/chat_state alias before V2 projection."""

    if not isinstance(final_sop, dict):
        return final_sop
    out = deepcopy(final_sop)
    journeys = out.get("journeys")
    journey_items = journeys if isinstance(journeys, list) else [journeys]
    for journey in journey_items:
        if not isinstance(journey, dict):
            continue
        states = (
            journey.get("sop_states")
            if isinstance(journey.get("sop_states"), list)
            else journey.get("states")
        )
        for state in states or []:
            if not isinstance(state, dict):
                continue
            if str(state.get("chat_state") or "").strip():
                state.pop("instruction", None)
    return out


def trim_grouped_flat_final_sop_for_api(final_sop: Dict[str, Any]) -> Dict[str, Any]:
    """接口 3 扁平 final_sop 返回前统一裁剪（agent / tools / guidelines / canned / observations / glossary / retrievers / variables）。"""
    final_sop = _compact_guideline_ids_for_api(final_sop)
    final_sop = _prefer_state_chat_state_for_api(final_sop)
    journeys = final_sop.get("journeys") if isinstance(final_sop, dict) else None
    if isinstance(journeys, dict):
        journeys.setdefault("priority", 1)
    elif isinstance(journeys, list):
        for journey in journeys:
            if isinstance(journey, dict):
                journey.setdefault("priority", 1)
    return trim_grouped_flat_agent_for_api(
        trim_grouped_flat_glossary_for_api(
            trim_grouped_flat_variables_for_api(
                trim_grouped_flat_retrievers_for_api(
                    trim_grouped_flat_observations_for_api(
                        trim_grouped_flat_canned_for_api(
                            trim_grouped_flat_guidelines_for_api(trim_grouped_flat_tools_for_api(final_sop))
                        )
                    )
                )
            )
        )
    )


def reshape_final_sop_return_payload(
    payload: Dict[str, Any],
    *,
    system_config: Dict[str, Any] | None = None,
    agent_name: str | None = None,
    primary_language: str | None = None,
) -> Dict[str, Any]:
    """在 _clean_final_sop_return_payload 之后调用：剪辑文案、调整字段与文件顺序。"""
    if not isinstance(payload, dict):
        return payload

    out = dict(payload)
    out.pop("generationTrace", None)
    out.pop("validationReport", None)
    out.pop("validationReportMarkdown", None)
    # highValueBlueprintSummary 保留，供 E2E 验收 A+B

    include_sop_obs = generate_sop_observations_enabled(system_config)
    include_agent_obs = generate_agent_observations_enabled(system_config)
    include_observability = generate_agent_observability_enabled(system_config)
    include_user_profiles = generate_user_profiles_in_package_enabled(system_config)

    full_agent = out.get("fullAgent")
    if not isinstance(full_agent, dict):
        return _reorder_top_level(out)

    files = full_agent.get("files")
    if not isinstance(files, dict):
        return _reorder_top_level(out)

    new_files: Dict[str, Any] = {}
    semantic_variables_for_metadata: Any = None
    metadata_key = "00_agent_base/agent_metadata.json"
    semantic_key = "00_agent_base/agent_semantic.json"
    default_language = str(primary_language or "").strip()
    if not default_language:
        metadata_for_lang = files.get(metadata_key)
        if isinstance(metadata_for_lang, dict):
            default_language = str(metadata_for_lang.get("default_language") or "").strip()
    apply_agent_name_main_title = _should_apply_agent_name_main_sop_title(default_language)
    for rel_path in sorted(files.keys(), key=_agent_file_sort_key):
        if _should_drop_agent_file(
            rel_path,
            include_sop_observations=include_sop_obs,
            include_agent_observations=include_agent_obs,
            include_agent_observability=include_observability,
            include_user_profiles=include_user_profiles,
        ):
            continue
        file_payload = files.get(rel_path)
        if not isinstance(file_payload, dict):
            new_files[rel_path] = file_payload
            continue

        cloned = dict(file_payload)

        if rel_path == metadata_key:
            _strip_dict_keys_inplace(cloned, _METADATA_API_STRIP_KEYS)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path == semantic_key:
            semantic_variables_for_metadata = cloned.pop("variables", None)
            cloned.pop("journey", None)
            cloned.pop("retrievers", None)
            _strip_dict_keys_inplace(cloned, _AGENT_FILE_API_STRIP_KEYS)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path.startswith("03_tools/") and rel_path.endswith("/tool_meta.json"):
            cloned.pop("retrievers", None)
            cloned.pop("variables", None)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path.startswith("02_journeys/") and rel_path.endswith("/sop.json"):
            cloned.pop("sop_tools", None)
            cloned.pop("sop_retrievers", None)
            cloned.pop("sop_variables", None)
            cloned.pop("sop_scoped_guidelines", None)
            cloned.pop("sop_canned_responses", None)
            cloned.pop("sop_observations", None)
            cloned.pop("sop_glossary_terms", None)
            _strip_dict_keys_inplace(cloned, _SOP_TOP_API_STRIP_KEYS)
            if (
                apply_agent_name_main_title
                and agent_name
                and (
                    _is_main_sop_path(rel_path)
                    or str(cloned.get("sop_type") or "").strip().lower() == "main"
                )
            ):
                cloned["sop_title"] = format_main_sop_title(agent_name)
            _strip_exit_conditions_from_sop(cloned)
            _strip_sop_internal_metadata(cloned)
            _strip_transition_internal_fields(cloned)
            if _is_child_sop(cloned, rel_path):
                _strip_child_sop_state_fields(cloned)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path.endswith("/sop_canned_responses.json"):
            _strip_dict_keys_inplace(cloned, _SOP_CANNED_FILE_API_STRIP_KEYS)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path == "00_agent_base/glossary/glossary_master.json":
            cloned = normalize_glossary_master_payload(cloned)
            _strip_dict_keys_inplace(cloned, _AGENT_FILE_API_STRIP_KEYS)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path == "01_agent_rules/agent_guidelines.json":
            cloned = normalize_agent_guidelines_payload(cloned)
            _strip_dict_keys_inplace(cloned, _AGENT_FILE_API_STRIP_KEYS)
            if not include_agent_obs:
                cloned.pop("agent_observations", None)
                strip_observation_links_from_guidelines(cloned.get("agent_guidelines"))
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if rel_path == "01_agent_rules/agent_canned_responses.json":
            cloned = normalize_agent_canned_responses_payload(cloned)
            _strip_dict_keys_inplace(cloned, _AGENT_FILE_API_STRIP_KEYS)
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        if not include_agent_obs and rel_path in (
            "01_agent_rules/agent_observations.json",
        ):
            cloned.pop("agent_observations", None)
            strip_observation_links_from_guidelines(cloned.get("agent_guidelines"))
            for g in cloned.get("sop_scoped_guidelines") or []:
                if isinstance(g, dict):
                    g.pop("dependencies", None)
                    g.pop("bind_observation_ids", None)

        if rel_path.endswith("/sop_guidelines.json"):
            cloned = normalize_sop_guidelines_payload(cloned)
            if not include_sop_obs:
                cloned.pop("sop_observations", None)
            strip_observation_links_from_guidelines(cloned.get("sop_scoped_guidelines"))
            _dedupe_text_fields_in_obj(cloned)
            new_files[rel_path] = cloned
            continue

        _dedupe_text_fields_in_obj(cloned)
        new_files[rel_path] = cloned

    if metadata_key in new_files and isinstance(new_files[metadata_key], dict):
        meta_obj = new_files[metadata_key]
        # variables 权威落点为 agent_metadata；metadata 的 variables 已被 strip 删除，
        # 故从原始 files 取源（metadata 自带优先，否则取 semantic 移来的）。
        original_meta = files.get(metadata_key)
        original_meta_vars = (
            original_meta.get("variables") if isinstance(original_meta, dict) else None
        )
        base_variables = original_meta_vars or semantic_variables_for_metadata
        # 引用判定基于原始 files 中完整的全局 guideline condition/action。
        normalized_variables = filter_and_normalize_agent_variables(
            base_variables or [], file_map=files
        )
        if normalized_variables:
            meta_obj["variables"] = normalized_variables
        else:
            meta_obj.pop("variables", None)

    full_agent = dict(full_agent)
    new_files = filter_and_normalize_agent_tool_files(new_files)
    full_agent["files"] = new_files
    strip_source_fields(full_agent["files"])
    out["fullAgent"] = full_agent
    return _reorder_top_level(out)
