"""按技能包内实际引用裁剪 agent 级 variables，并规范化为 API 输出 schema。"""

from __future__ import annotations

import json
import hashlib
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence, Tuple

# Runtime variables are agent-level rule state. Journey text must stay readable
# without exposing variable placeholders.
_VARIABLE_USAGE_PATH_SUFFIXES: Tuple[str, ...] = (
    "/agent_guidelines.json",
    "/agent_canned_responses.json",
    "/sop_canned_responses.json",
    "/sop_guidelines.json",
)

_VARIABLE_REWRITE_PATH_SUFFIXES: Tuple[str, ...] = (
    "/sop.json",
    "/sop_guidelines.json",
    "/agent_guidelines.json",
    "/agent_canned_responses.json",
    "/sop_canned_responses.json",
)

_USED_BY_ORDER: Tuple[str, ...] = (
    "guideline_condition",
    "guideline_action",
    "canned_response",
)

_MIN_REFERENCE_KEY_LEN = 3
_VARIABLE_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_CANNED_DOUBLE_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}\r\n]{1,64}?)\s*\}\}")
_CANNED_SINGLE_PLACEHOLDER_RE = re.compile(
    r"(?<!\{)\{\s*([^{}\r\n:\"']{1,64}?)\s*\}(?!\})"
)
_CANNED_PLACEHOLDER_IDS = {
    "商品价格": "product_price",
    "库存状态": "inventory_status",
    "配送范围": "delivery_area",
}
_VARIABLE_USAGE_SENTENCE_RE = re.compile(
    r"(?:^|(?<=[。！？.!?]))\s*(?:使用|Use)\s*"
    r"\{\{\s*[a-z][a-z0-9_]*\s*\}\}"
    r"[^。！？.!?]*(?:[。！？.!?]|$)",
    re.IGNORECASE,
)
_AUTO_BOUND_VARIABLE_SENTENCE_RE = re.compile(
    r"(?:^|(?<=[。！？.!?]))\s*将该项业务状态记录到\s*"
    r"\{\{\s*[a-z][a-z0-9_]*\s*\}\}\s*[。.]?",
    re.IGNORECASE,
)


def normalize_variable_identifier(value: Any, *, max_len: int = 64) -> str:
    """Return a stable lowercase ASCII identifier for runtime variables."""
    source = " ".join(str(value or "").split()).strip().strip("#{}[]")
    if not source:
        return ""
    basis = source
    if not source.isascii():
        try:
            from pypinyin import lazy_pinyin

            parts = lazy_pinyin(source)
            basis = "_".join(part for part in parts if str(part).strip())
        except Exception:
            basis = ""
    identifier = re.sub(r"[^a-zA-Z0-9]+", "_", basis).strip("_").lower()
    identifier = re.sub(r"_+", "_", identifier)
    if not identifier:
        digest = hashlib.sha1(source.encode("utf-8")).hexdigest()[:12]
        identifier = f"variable_{digest}"
    if identifier[0].isdigit():
        identifier = f"var_{identifier}"
    return identifier[:max_len].rstrip("_")


def _is_usage_scan_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    return any(path.endswith(suffix) for suffix in _VARIABLE_USAGE_PATH_SUFFIXES)


def _is_variable_rewrite_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    return any(path.endswith(suffix) for suffix in _VARIABLE_REWRITE_PATH_SUFFIXES)


def _max_runtime_variables() -> int:
    try:
        from .journey_quality_config import variable_extract_settings

        return max(0, int(variable_extract_settings().get("max_variables", 3)))
    except Exception:
        return 3


def _is_main_sop_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    return path.endswith("_main/sop.json") or path.endswith("/main/sop.json")


def _is_global_guideline_path(rel_path: str) -> bool:
    return str(rel_path or "").replace("\\", "/").endswith("/agent_guidelines.json")


def _is_canned_response_path(rel_path: str) -> bool:
    path = str(rel_path or "").replace("\\", "/")
    return path.endswith(
        (
            "/agent_canned_responses.json",
            "/sop_canned_responses.json",
            "/sop_guidelines.json",
        )
    )


def _variable_reference_keys(item: dict) -> List[str]:
    keys: List[str] = []
    for field in ("id", "variable_id", "name", "title"):
        val = str(item.get(field) or "").strip()
        if len(val) >= _MIN_REFERENCE_KEY_LEN and val not in keys:
            keys.append(val)
    return keys


def _canonical_variable_id(item: dict) -> str:
    for field in ("name", "title", "id"):
        val = str(item.get(field) or "").strip()
        if len(val) >= _MIN_REFERENCE_KEY_LEN:
            return val
    return ""


def _payload_text(payload: Any) -> str:
    if isinstance(payload, (dict, list)):
        return json.dumps(payload, ensure_ascii=False)
    return str(payload or "")


def _append_text(parts: List[str], value: Any) -> None:
    text = str(value or "").strip()
    if text:
        parts.append(text)


def _guideline_semantic_parts(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return []
    parts: List[str] = []
    for key in ("agent_guidelines", "sop_scoped_guidelines", "guidelines"):
        for item in payload.get(key) or []:
            if not isinstance(item, dict):
                continue
            _append_text(parts, item.get("condition"))
            _append_text(parts, item.get("action"))
    return parts


def _sop_semantic_parts(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return []
    parts: List[str] = []
    for state in payload.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        _append_text(parts, state.get("instruction"))
        for transition in state.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            _append_text(parts, transition.get("condition"))
    return parts


def _tool_semantic_parts(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return [_payload_text(payload)]
    parts: List[str] = []
    tools = payload.get("tools") if isinstance(payload.get("tools"), list) else [payload]
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        for key in ("inputs_schema", "outputs_schema", "name", "tool_name"):
            block = tool.get(key)
            if block is not None:
                parts.append(_payload_text(block))
    return parts or [_payload_text(payload)]


def _canned_semantic_parts(payload: Any) -> List[str]:
    if not isinstance(payload, dict):
        return []
    parts: List[str] = []
    for key in ("agent_canned_responses", "sop_canned_responses", "canned_responses"):
        for item in payload.get(key) or []:
            if not isinstance(item, dict):
                continue
            _append_text(parts, item.get("content"))
            signals = item.get("signals")
            if isinstance(signals, list):
                parts.append(_payload_text(signals))
            elif signals:
                _append_text(parts, signals)
    return parts


def _iter_canned_response_items(payload: Any) -> Iterable[dict]:
    if not isinstance(payload, dict):
        return
    for key in ("agent_canned_responses", "sop_canned_responses", "canned_responses"):
        for item in payload.get(key) or []:
            if isinstance(item, dict):
                yield item


def _canned_placeholder_id(raw_name: Any) -> str:
    name = " ".join(str(raw_name or "").split()).strip().strip("#{}[]")
    if not name:
        return ""
    return _CANNED_PLACEHOLDER_IDS.get(name) or normalize_variable_identifier(name)


def _canned_placeholder_tokens(text: Any) -> List[Tuple[str, str]]:
    value = str(text or "")
    matches: List[Tuple[int, int, str]] = []
    for pattern in (_CANNED_DOUBLE_PLACEHOLDER_RE, _CANNED_SINGLE_PLACEHOLDER_RE):
        for match in pattern.finditer(value):
            matches.append((match.start(), match.end(), match.group(1)))
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    out: List[Tuple[str, str]] = []
    occupied_until = -1
    for start, end, raw_name in matches:
        if start < occupied_until:
            continue
        variable_id = _canned_placeholder_id(raw_name)
        if variable_id:
            out.append((str(raw_name).strip(), variable_id))
        occupied_until = end
    return out


def _normalize_canned_response_placeholders(
    payload: Any,
    *,
    rel_path: str,
) -> tuple[Any, List[dict], List[str]]:
    """Canonicalize canned template arguments and synthesize their declarations."""
    if not isinstance(payload, dict) or not _is_canned_response_path(rel_path):
        return payload, [], []
    generated: Dict[str, dict] = {}
    notes: List[str] = []
    for item_index, item in enumerate(_iter_canned_response_items(payload)):
        original = str(item.get("content") or "")
        rewritten = original
        tokens = _canned_placeholder_tokens(original)
        for raw_name, variable_id in tokens:
            escaped = re.escape(raw_name)
            replacement = "{{" + variable_id + "}}"
            rewritten = re.sub(
                r"\{\{\s*" + escaped + r"\s*\}\}", replacement, rewritten
            )
            rewritten = re.sub(
                r"(?<!\{)\{\s*" + escaped + r"\s*\}(?!\})",
                replacement,
                rewritten,
            )
            generated.setdefault(
                variable_id,
                {
                    "id": variable_id,
                    "name": variable_id,
                    "title": variable_id,
                    "description": f"canned_response 话术模板参数：{raw_name}",
                    "values": [],
                    "scope": "global",
                    "used_by": ["canned_response"],
                },
            )
        if rewritten != original:
            item["content"] = rewritten
            notes.append(f"normalized_canned_placeholders:{rel_path}:content[{item_index}]")
    return payload, list(generated.values()), notes


def _semantic_usage_parts_for_path(rel_path: str, payload: Any) -> List[str]:
    path = str(rel_path or "").replace("\\", "/")
    if path.endswith("/agent_guidelines.json"):
        return _guideline_semantic_parts(payload)
    if _is_canned_response_path(path):
        return _canned_semantic_parts(payload)
    return []


def build_variable_semantic_usage_blob(
    *,
    file_map: Dict[str, Any] | None = None,
    texts: Iterable[str] | None = None,
) -> str:
    """仅聚合 Parlant 运行时语义字段（不含 description 等叙述性文本）。"""
    parts: List[str] = []
    for path, payload in (file_map or {}).items():
        if not _is_usage_scan_path(path):
            continue
        parts.extend(_semantic_usage_parts_for_path(path, payload))
    if texts:
        parts.extend(str(t) for t in texts if str(t or "").strip())
    return "\n".join(parts)


def _build_scope_blobs(*, file_map: Dict[str, Any] | None = None) -> Tuple[str, str]:
    global_guidelines_parts: List[str] = []
    main_sop_parts: List[str] = []
    for path, payload in (file_map or {}).items():
        rel = str(path or "").replace("\\", "/")
        if _is_global_guideline_path(rel):
            global_guidelines_parts.extend(_guideline_semantic_parts(payload))
        elif _is_main_sop_path(rel):
            main_sop_parts.extend(_sop_semantic_parts(payload))
    return "\n".join(global_guidelines_parts), "\n".join(main_sop_parts)


def _variable_scope(canonical_id: str, *, global_guidelines_blob: str, main_sop_blob: str) -> str:
    if _refs_in_blob([canonical_id], global_guidelines_blob):
        return "global"
    return "node"


def build_variable_usage_category_blobs(
    *,
    file_map: Dict[str, Any] | None = None,
) -> Dict[str, str]:
    """按用途类别聚合可扫描文本（用于内部引用分析）。"""
    blobs: Dict[str, List[str]] = {tag: [] for tag in _USED_BY_ORDER}
    for path, payload in (file_map or {}).items():
        rel = str(path or "").replace("\\", "/")
        if not _is_usage_scan_path(rel):
            continue
        if rel.endswith("/agent_guidelines.json") and isinstance(payload, dict):
            for item in payload.get("agent_guidelines") or []:
                if not isinstance(item, dict):
                    continue
                _append_text(blobs["guideline_condition"], item.get("condition"))
                _append_text(blobs["guideline_action"], item.get("action"))
        elif _is_canned_response_path(rel):
            blobs["canned_response"].extend(_canned_semantic_parts(payload))
    return {tag: "\n".join(parts) for tag, parts in blobs.items()}


def _refs_in_blob(refs: Sequence[str], blob: str) -> bool:
    if not blob.strip():
        return False
    referenced = set(_VARIABLE_PLACEHOLDER_RE.findall(blob))
    return any(normalize_variable_identifier(ref) in referenced for ref in refs)


def _replace_variable_aliases(text: Any, aliases: Sequence[str], canonical: str) -> tuple[str, bool]:
    value = str(text or "")
    if not value:
        return value, False
    replacement = "{{" + canonical + "}}"
    out = value
    for raw_alias in sorted({str(alias or "").strip() for alias in aliases if str(alias or "").strip()}, key=len, reverse=True):
        escaped = re.escape(raw_alias.strip().strip("#{}[]"))
        if not escaped:
            continue
        out = re.sub(r"\{\{\s*" + escaped + r"\s*\}\}", replacement, out)
        out = re.sub(r"(?<!\{)\{\s*" + escaped + r"\s*\}(?!\})", replacement, out)
        out = re.sub(r"#\s*" + escaped + r"\s*#", replacement, out)
        if raw_alias.isascii():
            out = re.sub(
                r"(?<![A-Za-z0-9_{])" + escaped + r"(?![A-Za-z0-9_}])",
                replacement,
                out,
            )
    return out, out != value


def _remove_injected_variable_usage_sentences(text: Any) -> str:
    """Remove generated `使用 {{var}} ...` narration without touching business instructions."""
    value = str(text or "")
    cleaned = _VARIABLE_USAGE_SENTENCE_RE.sub("", value)
    cleaned = _AUTO_BOUND_VARIABLE_SENTENCE_RE.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _variable_binding_specs(variables: Sequence[Any]) -> Dict[str, Dict[str, Any]]:
    specs: Dict[str, Dict[str, Any]] = {}
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        source = _canonical_variable_id(raw)
        canonical = normalize_variable_identifier(source)
        if not canonical:
            continue
        aliases = [canonical]
        for key in ("id", "variable_id", "name", "title"):
            value = str(raw.get(key) or "").strip()
            if value and value not in aliases:
                aliases.append(value)
        current = specs.setdefault(
            canonical,
            {
                "aliases": [],
                "source_node_id": "",
                "description": "",
                "used_by": [],
            },
        )
        for alias in aliases:
            if alias not in current["aliases"]:
                current["aliases"].append(alias)
        if not current["source_node_id"]:
            current["source_node_id"] = str(raw.get("source_node_id") or "").strip()
        description = str(raw.get("description") or "").strip()
        if len(description) > len(current["description"]):
            current["description"] = description
        for item in raw.get("used_by") or []:
            token = str(item or "").strip()
            if token and token not in current["used_by"]:
                current["used_by"].append(token)
    return specs


def _rewrite_allowed_variable_fields(payload: Any, *, rel_path: str, specs: Dict[str, Dict[str, Any]]) -> tuple[Any, List[str]]:
    if not isinstance(payload, dict):
        return payload, []
    notes: List[str] = []

    def rewrite(value: Any, location: str) -> str:
        text = str(value or "")
        for canonical, spec in specs.items():
            text, changed = _replace_variable_aliases(text, spec["aliases"], canonical)
            if changed:
                notes.append(f"normalized:{rel_path}:{location}:{canonical}")
        return text

    if rel_path.endswith("/agent_guidelines.json"):
        for index, item in enumerate(payload.get("agent_guidelines") or []):
            if not isinstance(item, dict):
                continue
            for field in ("condition", "action"):
                if field in item:
                    rewritten = rewrite(
                        item.get(field), f"agent_guidelines[{index}].{field}"
                    )
                    item[field] = _VARIABLE_PLACEHOLDER_RE.sub(
                        lambda match: match.group(0)
                        if match.group(1) in specs
                        else "该值",
                        rewritten,
                    )
    elif rel_path.endswith("/sop_guidelines.json"):
        for list_key in ("sop_scoped_guidelines", "guidelines"):
            for index, item in enumerate(payload.get(list_key) or []):
                if not isinstance(item, dict):
                    continue
                for field in ("condition", "action"):
                    if field in item:
                        normalized = rewrite(
                            item.get(field), f"{list_key}[{index}].{field}"
                        )
                        cleaned = _VARIABLE_PLACEHOLDER_RE.sub("该值", normalized)
                        if cleaned != str(item.get(field) or ""):
                            item[field] = cleaned
                            notes.append(f"removed_journey_variable:{rel_path}:{list_key}[{index}].{field}")
    elif rel_path.endswith("/sop.json"):
        states = [state for state in payload.get("sop_states") or [] if isinstance(state, dict)]
        for state_index, state in enumerate(states):
            if "instruction" in state:
                original = str(state.get("instruction") or "")
                without_usage = _remove_injected_variable_usage_sentences(original)
                normalized = rewrite(
                    without_usage, f"sop_states[{state_index}].instruction"
                )
                state["instruction"] = _VARIABLE_PLACEHOLDER_RE.sub("该值", normalized)
                if state["instruction"] != original:
                    notes.append(
                        f"removed_journey_variable:{rel_path}:sop_states[{state_index}].instruction"
                    )
            for transition_index, transition in enumerate(state.get("transitions") or []):
                if isinstance(transition, dict) and "condition" in transition:
                    original = str(transition.get("condition") or "")
                    normalized = rewrite(
                        original,
                        f"sop_states[{state_index}].transitions[{transition_index}].condition",
                    )
                    transition["condition"] = _VARIABLE_PLACEHOLDER_RE.sub("该值", normalized)
                    if transition["condition"] != original:
                        notes.append(
                            f"removed_journey_variable:{rel_path}:"
                            f"sop_states[{state_index}].transitions[{transition_index}].condition"
                        )
    return payload, notes


def _bind_node_scoped_variables(payload: Any, *, rel_path: str, specs: Dict[str, Dict[str, Any]]) -> tuple[Any, List[str]]:
    """Compatibility shim: node-scoped variable injection is intentionally disabled."""
    return payload, []


def _guideline_variable_eligible(spec: Dict[str, Any]) -> bool:
    allowed = {
        "agent_guideline",
        "agent_guideline_condition",
        "agent_guideline_action",
        "guideline_condition",
        "guideline_action",
    }
    return any(str(item or "").strip() in allowed for item in spec.get("used_by") or [])


_VARIABLE_SEMANTIC_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("identity", "identity_confirmation", "身份", "本人", "负责人", "身份核验"),
    ("retry", "attempt", "count", "重试", "次数", "无回应"),
    ("order", "order_status", "订单", "处理状态", "处理结果", "查询结果"),
    ("risk", "risk_level", "风险", "风控", "风险等级", "风险状态"),
    ("issue", "issue_type", "问题类型", "诉求类型", "问题分类"),
    ("device", "backend_access_type", "设备", "手机", "电脑", "后台版本"),
    ("fee", "price", "费用", "扣点", "价格", "金额", "充值"),
)


def _variable_guideline_relevance(
    canonical: str,
    spec: Dict[str, Any],
    guideline: Dict[str, Any],
) -> int:
    variable_text = f"{canonical} {spec.get('description') or ''}".lower()
    guideline_text = " ".join(
        str(guideline.get(key) or "")
        for key in ("condition", "action", "description", "guideline_id")
    ).lower()
    variable_groups = 0
    score = 0
    for group in _VARIABLE_SEMANTIC_GROUPS:
        variable_hit = any(token.lower() in variable_text for token in group)
        guideline_hit = any(token.lower() in guideline_text for token in group)
        if variable_hit:
            variable_groups += 1
        if variable_hit and guideline_hit:
            score += 1
    # Compound state such as identity_confirmation_retry_count must match all
    # of its semantic dimensions. A generic "two retries" rule is not an
    # identity-retry rule, and a generic "confirm" sentence is not identity.
    return score if variable_groups > 0 and score == variable_groups else 0


def canned_response_variable_ids(
    *,
    file_map: Dict[str, Any] | None = None,
) -> set[str]:
    """Return canonical variables actually referenced by canned response content."""
    parts: List[str] = []
    for path, payload in (file_map or {}).items():
        if _is_canned_response_path(path):
            parts.extend(_canned_semantic_parts(payload))
    return set(_VARIABLE_PLACEHOLDER_RE.findall("\n".join(parts)))


def _limit_variables_by_usage(
    variables: Sequence[dict],
    *,
    file_map: Dict[str, Any] | None = None,
) -> List[dict]:
    """Cap business variables while exempting referenced canned template arguments."""
    canned_ids = canned_response_variable_ids(file_map=file_map)
    limited_count = 0
    out: List[dict] = []
    for item in variables or []:
        variable_id = str(item.get("id") or "").strip()
        if variable_id not in canned_ids:
            if limited_count >= _max_runtime_variables():
                continue
            limited_count += 1
        out.append(dict(item))
    return out


def count_limited_runtime_variables(
    variables: Sequence[Any],
    agent_root: Path,
) -> int:
    """Count only variables subject to the business-variable maximum."""
    file_map = build_variable_file_map_from_agent_root(agent_root)
    canned_ids = canned_response_variable_ids(file_map=file_map)
    return sum(
        1
        for item in variables or []
        if isinstance(item, dict)
        and str(item.get("id") or "").strip() not in canned_ids
    )


def _bind_global_guideline_variables(
    payload: Any,
    *,
    rel_path: str,
    specs: Dict[str, Dict[str, Any]],
) -> tuple[Any, List[str]]:
    if not isinstance(payload, dict) or not rel_path.endswith("/agent_guidelines.json"):
        return payload, []
    guidelines = [item for item in payload.get("agent_guidelines") or [] if isinstance(item, dict)]
    if not guidelines or not specs:
        return payload, []

    notes: List[str] = []
    allowed_ids = set(specs)
    limit = _max_runtime_variables()
    existing_order: List[str] = []
    for guideline in guidelines:
        if str(guideline.get("source") or "").strip() == "sop_fixed_script":
            guideline["action"] = _remove_injected_variable_usage_sentences(
                guideline.get("action")
            )
            continue
        text = f"{guideline.get('condition') or ''}\n{guideline.get('action') or ''}"
        for variable_id in _VARIABLE_PLACEHOLDER_RE.findall(text):
            if variable_id in allowed_ids and variable_id not in existing_order:
                existing_order.append(variable_id)
    referenced: set[str] = set(existing_order[:limit])
    occupied_guidelines: set[int] = set()
    for index, guideline in enumerate(guidelines):
        for field in ("condition", "action"):
            original = str(guideline.get(field) or "")
            rewritten = _VARIABLE_PLACEHOLDER_RE.sub(
                lambda match: match.group(0)
                if match.group(1) in referenced
                else "该值",
                original,
            )
            guideline[field] = rewritten
            if rewritten != original:
                notes.append(
                    f"removed_excess_variable:{rel_path}:agent_guidelines[{index}].{field}"
                )
        text = f"{guideline.get('condition') or ''}\n{guideline.get('action') or ''}"
        refs = set(_VARIABLE_PLACEHOLDER_RE.findall(text)) & referenced
        if refs:
            occupied_guidelines.add(index)

    for canonical, spec in specs.items():
        if canonical in referenced or not _guideline_variable_eligible(spec):
            continue
        # A planner's used_by hint is not enough evidence to mutate an
        # unrelated runtime rule. Variables survive only when the generated
        # rule or canned template explicitly references their placeholder.
        notes.append(f"skipped_implicit_binding:{rel_path}:{canonical}")
    return payload, notes


def bind_and_filter_agent_variables(
    variables: Sequence[Any],
    agent_root: Path,
    *,
    binding_specs: Sequence[Any] | None = None,
) -> tuple[List[dict], List[str]]:
    """Canonicalize allowed references, bind node-scoped plans, and drop unused variables."""
    candidate_variables = [dict(item) for item in variables or [] if isinstance(item, dict)]
    specs = _variable_binding_specs(candidate_variables)
    detail_specs = _variable_binding_specs(binding_specs or [])
    for canonical, spec in specs.items():
        details = detail_specs.get(canonical) or {}
        if details.get("description"):
            spec["description"] = details["description"]
        spec["used_by"] = list(details.get("used_by") or spec.get("used_by") or [])
    notes: List[str] = []
    if not agent_root.exists():
        return [], notes

    for path in sorted(agent_root.rglob("*.json")):
        rel = path.relative_to(agent_root).as_posix()
        if not _is_variable_rewrite_path(rel):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        payload, canned_variables, canned_notes = _normalize_canned_response_placeholders(
            payload, rel_path=rel
        )
        for item in canned_variables:
            variable_id = str(item.get("id") or "").strip()
            if variable_id and variable_id not in {
                str(existing.get("id") or "").strip() for existing in candidate_variables
            }:
                candidate_variables.append(item)
        payload, rewrite_notes = _rewrite_allowed_variable_fields(
            payload, rel_path=rel, specs=specs
        )
        payload, binding_notes = _bind_global_guideline_variables(
            payload, rel_path=rel, specs=specs
        )
        if canned_notes or rewrite_notes or binding_notes:
            path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            notes.extend(canned_notes)
            notes.extend(rewrite_notes)
            notes.extend(binding_notes)

    file_map = build_variable_file_map_from_agent_root(agent_root)
    normalized = normalize_agent_variables_output(candidate_variables, file_map=file_map)
    usage_blob = build_variable_semantic_usage_blob(file_map=file_map)
    kept = filter_variables_referenced_in_agent_files(
        normalized,
        file_map=file_map,
        usage_blob=usage_blob,
    )
    kept_ids = {str(item.get("id") or "") for item in kept}
    for item in normalized:
        variable_id = str(item.get("id") or "")
        if variable_id and variable_id not in kept_ids:
            notes.append(f"pruned_unused:{variable_id}")
    return _limit_variables_by_usage(kept, file_map=file_map), list(dict.fromkeys(notes))


def validate_agent_variable_usage(
    variables: Sequence[Any],
    agent_root: Path,
) -> List[str]:
    """Validate declarations against global guideline and canned content usage."""
    file_map = build_variable_file_map_from_agent_root(agent_root)
    usage_blob = build_variable_semantic_usage_blob(file_map=file_map)
    referenced = set(_VARIABLE_PLACEHOLDER_RE.findall(usage_blob))
    declared = {
        str(item.get("id") or "").strip()
        for item in variables or []
        if isinstance(item, dict) and str(item.get("id") or "").strip()
    }
    issues = [
        f"variable `{variable_id}` is declared but not referenced as {{{{{variable_id}}}}} "
        "in agent_guideline.condition/action or canned_response.content"
        for variable_id in sorted(declared - referenced)
    ]
    issues.extend(
        f"variable reference {{{{{variable_id}}}}} has no declaration"
        for variable_id in sorted(referenced - declared)
    )
    return issues


def normalize_agent_variables_output(
    variables: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
) -> List[dict]:
    """规范化为 id/name/title 一致 + description + scope，并剔除溯源字段。"""
    global_guidelines_blob, main_sop_blob = _build_scope_blobs(file_map=file_map or {})
    merged: Dict[str, dict] = {}
    order: List[str] = []
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        source_canonical = _canonical_variable_id(raw)
        canonical = normalize_variable_identifier(source_canonical)
        if not source_canonical or not canonical:
            continue
        description = str(raw.get("description") or "").strip()
        scope = _variable_scope(
            source_canonical,
            global_guidelines_blob=global_guidelines_blob,
            main_sop_blob=main_sop_blob,
        )
        raw_values = raw.get("values")
        values = (
            [str(v).strip() for v in raw_values if str(v).strip()]
            if isinstance(raw_values, list)
            else []
        )
        record = {
            "id": canonical,
            "name": canonical,
            "title": canonical,
            "description": description,
            "values": values,
            "scope": scope,
        }
        if canonical not in merged:
            merged[canonical] = record
            order.append(canonical)
            continue
        existing = merged[canonical]
        if scope == "global":
            existing["scope"] = "global"
        if len(description) > len(str(existing.get("description") or "")):
            existing["description"] = description
        if values and not existing.get("values"):
            existing["values"] = values
    return [merged[key] for key in order]


def reconcile_variable_used_by(
    variables: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
) -> List[dict]:
    """根据 SOP/guideline/tool/canned 实际引用重写 variables.used_by（内部/测试用）。"""
    category_blobs = build_variable_usage_category_blobs(file_map=file_map or {})
    out: List[dict] = []
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        refs = _variable_reference_keys(item)
        if not refs:
            item.pop("used_by", None)
            out.append(item)
            continue
        used_by = [
            tag
            for tag in _USED_BY_ORDER
            if _refs_in_blob(refs, category_blobs.get(tag, ""))
        ]
        if used_by:
            item["used_by"] = used_by
        else:
            item.pop("used_by", None)
        out.append(item)
    return out


def build_variable_usage_blob(*, file_map: Dict[str, Any] | None = None, texts: Iterable[str] | None = None) -> str:
    parts: List[str] = []
    if file_map:
        for path, payload in file_map.items():
            if not _is_usage_scan_path(path):
                continue
            if isinstance(payload, (dict, list)):
                parts.append(json.dumps(payload, ensure_ascii=False))
            elif isinstance(payload, str):
                parts.append(payload)
    if texts:
        parts.extend(str(t) for t in texts if str(t or "").strip())
    return "\n".join(parts)


def filter_variables_referenced_in_agent_files(
    variables: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
) -> List[dict]:
    """仅保留在全局 guideline 或 canned response 中实际引用的变量。"""
    blob = (
        usage_blob
        if usage_blob is not None
        else build_variable_semantic_usage_blob(file_map=file_map or {})
    )
    if not blob.strip():
        return []

    kept: List[dict] = []
    for raw in variables or []:
        if not isinstance(raw, dict):
            continue
        refs = _variable_reference_keys(raw)
        if not refs:
            continue
        if _refs_in_blob(refs, blob):
            kept.append(dict(raw))
    return kept


def filter_and_normalize_agent_variables(
    variables: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
) -> List[dict]:
    """先按引用裁剪 variables，再规范化为 API schema。"""
    filtered = filter_variables_referenced_in_agent_files(
        variables,
        file_map=file_map,
        usage_blob=usage_blob,
    )
    normalized = normalize_agent_variables_output(filtered, file_map=file_map)
    return _limit_variables_by_usage(normalized, file_map=file_map)


def filter_and_reconcile_agent_variables(
    variables: Sequence[Any],
    *,
    file_map: Dict[str, Any] | None = None,
    usage_blob: str | None = None,
) -> List[dict]:
    """兼容旧调用名：等价于 filter_and_normalize_agent_variables。"""
    return filter_and_normalize_agent_variables(
        variables,
        file_map=file_map,
        usage_blob=usage_blob,
    )


def build_variable_usage_blob_from_agent_root(agent_root: Path) -> str:
    return build_variable_usage_blob(file_map=build_variable_file_map_from_agent_root(agent_root))


def build_variable_file_map_from_agent_root(agent_root: Path) -> Dict[str, Any]:
    file_map: Dict[str, Any] = {}
    if not agent_root.exists():
        return file_map
    for path in sorted(agent_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(agent_root).as_posix()
        if not _is_usage_scan_path(rel):
            continue
        try:
            raw = path.read_text(encoding="utf-8")
            if rel.endswith(".json"):
                try:
                    file_map[rel] = json.loads(raw)
                except json.JSONDecodeError:
                    file_map[rel] = raw
            else:
                file_map[rel] = raw
        except OSError:
            continue
    return file_map


def filter_and_normalize_agent_variables_from_root(
    variables: Sequence[Any],
    agent_root: Path,
) -> List[dict]:
    file_map = build_variable_file_map_from_agent_root(agent_root)
    usage_blob = build_variable_semantic_usage_blob(file_map=file_map)
    return filter_and_normalize_agent_variables(
        variables,
        file_map=file_map,
        usage_blob=usage_blob,
    )


def filter_and_reconcile_agent_variables_from_root(
    variables: Sequence[Any],
    agent_root: Path,
) -> List[dict]:
    """兼容旧调用名。"""
    return filter_and_normalize_agent_variables_from_root(variables, agent_root)
