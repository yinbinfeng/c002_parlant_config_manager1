"""主 Journey 质量相关策略：从 system_config 读取，避免业务词/阈值硬编码。

配置块：
- sop_skeleton
- main_journey_p0
- independent_branch_anchors
- variable_extract
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, List, Pattern, Tuple


def _load_system_config() -> Dict[str, Any]:
    try:
        from .config_loader import get_config_loader

        cfg = get_config_loader().load_system_config() or {}
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _block(name: str) -> Dict[str, Any]:
    cfg = _load_system_config()
    raw = cfg.get(name)
    return raw if isinstance(raw, dict) else {}


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _as_str_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(x).strip() for x in value if str(x or "").strip()]


def _compile_union(patterns: List[str], *, flags: int = 0) -> Pattern[str] | None:
    parts = [p for p in patterns if p]
    if not parts:
        return None
    try:
        return re.compile("|".join(f"(?:{p})" for p in parts), flags)
    except re.error:
        return None


# ----- sop_skeleton -----


@lru_cache(maxsize=1)
def sop_skeleton_settings() -> Dict[str, Any]:
    b = _block("sop_skeleton")
    return {
        "min_procedure_chars": _as_int(b.get("min_procedure_chars"), 80),
        "min_stages": _as_int(b.get("min_stages"), 3),
        "max_stages": _as_int(b.get("max_stages"), 16),
        "skip_source_formats": _as_str_list(b.get("skip_source_formats"))
        or ["step1_markdown", "at_separated", "empty"],
    }


def graph_completion_settings() -> Dict[str, Any]:
    """Step3 G1/G2/G3 图补全开关；全部来自配置，不含业务专名。"""
    b = _block("step3_graph_completion")
    return {
        "enabled": bool(b.get("enabled", True)),
        "critic_pass": bool(b.get("critic_pass", True)),
        "whole_graph_batch": bool(b.get("whole_graph_batch", True)),
        "critic_only_on_structural_issues": bool(
            b.get("critic_only_on_structural_issues", True)
        ),
        "max_parent_chunks": _as_int(b.get("max_parent_chunks"), 8),
        "skip_inline_flow": bool(b.get("skip_inline_flow", True)),
        "require_evidence": bool(b.get("require_evidence", True)),
        "negative_exit_pattern": str(
            b.get("negative_exit_pattern")
            or r"(失败|未通过|不匹配|不完整|拒绝|婉拒|升级|未收到|报错|核验失败|多次|未登录)"
        ),
        "blackbox_condition_pattern": str(
            b.get("blackbox_condition_pattern") or r"^(进入下一阶段|安全收尾|礼貌收尾|已完成处理)$"
        ),
        "post_assembly_review": bool(b.get("post_assembly_review", True)),
        "post_assembly_polish": bool(b.get("post_assembly_polish", True)),
        "post_assembly_review_only_on_defects": bool(
            b.get("post_assembly_review_only_on_defects", True)
        ),
        "max_source_restores": _as_int(b.get("max_source_restores"), 6),
        "post_polish_second_repair": bool(b.get("post_polish_second_repair", True)),
        "max_second_repairs": _as_int(b.get("max_second_repairs"), 8),
    }


@lru_cache(maxsize=1)
def journey_exit_polarity_settings() -> Dict[str, Any]:
    """Speech-act polarity for exclusive-exit repair. Patterns come from config."""
    b = _block("journey_exit_polarity")
    return {
        "enabled": bool(b.get("enabled", True)),
        "agree_pattern": str(
            b.get("agree_pattern")
            or r"(同意|愿意|(?<![未不])通过|确认本人|核验通过|明确确认)"
        ),
        "reject_stop_pattern": str(
            b.get("reject_stop_pattern")
            or r"(硬拒绝|停呼|不要再|别打|挂断|未通过|核验失败|明确拒绝|拒绝接听|终止联系)"
        ),
        "defer_pattern": str(b.get("defer_pattern") or r"(忙碌|留言|稍后再|不方便)"),
        "clause_split_pattern": str(
            b.get("clause_split_pattern") or r"(?:或者|或)|[、,，；;]"
        ),
        "continue_condition": str(
            b.get("continue_condition") or "未命中本节点负向出口时继续"
        ),
        "decline_condition": str(
            b.get("decline_condition") or "客户不同意后续跟进或转接"
        ),
        "success_name_pattern": str(
            b.get("success_name_pattern") or r"((?<![未不])通过|成功|已解决|已完成)"
        ),
        "failure_name_pattern": str(
            b.get("failure_name_pattern") or r"(失败|未通过|报错|未收到)"
        ),
        "agree_handoff_pattern": str(
            b.get("agree_handoff_pattern")
            or r"(转人工|转接|回呼|负责人联系|专员回呼|承接)"
        ),
        "continue_agree_pattern": str(
            b.get("continue_agree_pattern")
            or r"(仍愿意继续|愿意继续|继续选|继续了解|继续沟通)"
        ),
        "default_close_sources": _as_str_list(b.get("default_close_sources"))
        or ["p0_close"],
        "default_close_condition_pattern": str(
            b.get("default_close_condition_pattern")
            or r"(完成当前节点目标|进入礼貌收尾|本节点业务目标已完成)"
        ),
    }


# ----- main_journey_p0 -----


@lru_cache(maxsize=1)
def main_journey_p0_settings() -> Dict[str, Any]:
    b = _block("main_journey_p0")
    return {
        "close_name_patterns": _as_str_list(b.get("close_name_patterns")),
        "continue_hint_patterns": _as_str_list(b.get("continue_hint_patterns")),
        "terminal_hint_patterns": _as_str_list(b.get("terminal_hint_patterns")),
    }


def p0_close_name_re() -> Pattern[str] | None:
    return _compile_union(main_journey_p0_settings()["close_name_patterns"])


def p0_continue_hint_re() -> Pattern[str] | None:
    return _compile_union(main_journey_p0_settings()["continue_hint_patterns"])


def p0_terminal_hint_re() -> Pattern[str] | None:
    return _compile_union(main_journey_p0_settings()["terminal_hint_patterns"])


# ----- main_journey_hierarchy_graph -----


@lru_cache(maxsize=1)
def main_journey_hierarchy_graph_settings() -> Dict[str, Any]:
    b = _block("main_journey_hierarchy_graph")
    return {
        "enabled": bool(b.get("enabled", True)),
        "min_nodes": _as_int(b.get("min_nodes"), 4),
        "min_parent_links": _as_int(b.get("min_parent_links"), 2),
        # 拓扑锁定后，LLM 仅填充 trigger/instruction/话术/condition 文案
        "enrich_semantics": bool(b.get("enrich_semantics", True)),
    }


def hierarchy_semantic_pattern(key: str, default: str) -> str:
    """读取有格式 SOP 语义分类模式；配置缺失时保留兼容默认值。"""
    block = _block("main_journey_hierarchy_semantics")
    raw = block.get(key)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, list):
        parts = [str(item).strip() for item in raw if str(item).strip()]
        if parts:
            return "|".join(f"(?:{part})" for part in parts)
    return default


# ----- independent_branch_anchors -----


@lru_cache(maxsize=1)
def independent_branch_anchor_specs() -> List[Dict[str, Any]]:
    """[{pattern, label, tokens, applies_to}]，全部来自配置。"""
    cfg = _load_system_config()
    raw = cfg.get("independent_branch_anchors")
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern") or "").strip()
        label = str(item.get("label") or "").strip()
        tokens = _as_str_list(item.get("tokens"))
        applies_to = _as_str_list(item.get("applies_to"))
        if pattern and label:
            out.append(
                {
                    "pattern": pattern,
                    "label": label,
                    "tokens": tokens,
                    "applies_to": applies_to,
                }
            )
    return out


def independent_branch_anchor_patterns(
    context_text: str = "",
) -> List[Tuple[Pattern[str], str]]:
    """返回适用于当前业务上下文的兼容锚点。

    ``applies_to`` 为空的锚点是跨行业通用规则；非空锚点只有在行业、
    场景或用例文本命中时才启用，避免某个样例的专项保护全局生效。
    """
    out: List[Tuple[Pattern[str], str]] = []
    context = str(context_text or "")
    for spec in independent_branch_anchor_specs():
        scopes = spec.get("applies_to") or []
        if scopes and not any(token and token.lower() in context.lower() for token in scopes):
            continue
        try:
            out.append((re.compile(spec["pattern"]), spec["label"]))
        except re.error:
            continue
    return out


def independent_branch_core_tokens() -> Dict[str, Tuple[str, ...]]:
    mapping: Dict[str, Tuple[str, ...]] = {}
    for spec in independent_branch_anchor_specs():
        label = spec["label"]
        tokens = tuple(spec.get("tokens") or ())
        if label and tokens:
            mapping[label] = tokens
    return mapping


# ----- variable_extract -----


@lru_cache(maxsize=1)
def variable_extract_settings() -> Dict[str, Any]:
    b = _block("variable_extract")
    packs_raw = b.get("domain_packs")
    packs: List[Dict[str, Any]] = []
    if isinstance(packs_raw, list):
        for item in packs_raw:
            if not isinstance(item, dict):
                continue
            detect = _as_str_list(item.get("detect"))
            variables = item.get("variables")
            var_items: List[Tuple[str, str]] = []
            if isinstance(variables, list):
                for v in variables:
                    if not isinstance(v, dict):
                        continue
                    vid = str(v.get("id") or v.get("name") or "").strip()
                    desc = str(v.get("description") or "").strip()
                    if vid:
                        var_items.append((vid, desc))
            if detect and var_items:
                packs.append({"detect": detect, "variables": var_items})
    generic: List[Tuple[str, str]] = []
    for v in b.get("generic_min_variables") or []:
        if isinstance(v, dict):
            vid = str(v.get("id") or v.get("name") or "").strip()
            desc = str(v.get("description") or "").strip()
            if vid:
                generic.append((vid, desc))
    return {
        "max_variables": _as_int(b.get("max_variables"), 20),
        "domain_packs": packs,
        "generic_min_variables": generic,
        "hash_slot_regex": str(b.get("hash_slot_regex") or r"#([^#\n]{1,40})#").strip(),
        "brace_slot_regex": str(b.get("brace_slot_regex") or r"\{([^{}\n]{1,40})\}").strip(),
    }


def clear_journey_quality_config_cache() -> None:
    """测试或热加载后清理缓存。"""
    sop_skeleton_settings.cache_clear()
    main_journey_p0_settings.cache_clear()
    independent_branch_anchor_specs.cache_clear()
    variable_extract_settings.cache_clear()
    journey_exit_polarity_settings.cache_clear()
