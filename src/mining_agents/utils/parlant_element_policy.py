"""Parlant 产物开关：控制 journey 级 sop_observations 等可选元素是否生成。

接口 3 产物契约：
- Tools / Glossary / Observation / Retrievers：继续下线
- Variables：可单独恢复（见 ``generate_variables_enabled``）
最终产物：agent 元数据 + 主 journey + guidelines + canned_responses +（可选）variables。
"""

from __future__ import annotations

from typing import Any, Dict, Optional


def generate_tools_glossary_variables_enabled(system_config: Optional[Dict[str, Any]] = None) -> bool:
    """Tools/Glossary 内容元素是否生成（接口3 固定关闭；Variables 请用 generate_variables_enabled）。"""
    return False


def generate_variables_enabled(system_config: Optional[Dict[str, Any]] = None) -> bool:
    """是否生成 Variables 并写入技能包 / 接口返回。

    默认开启。可通过 ``system_config.parlant_output.generate_variables=false`` 关闭。
    """
    cfg = system_config if isinstance(system_config, dict) else {}
    out = cfg.get("parlant_output")
    if isinstance(out, dict) and "generate_variables" in out:
        return bool(out.get("generate_variables"))
    return True


def generate_sop_observations_enabled(system_config: Optional[Dict[str, Any]] = None) -> bool:
    """是否生成主/子 journey 的 sop_observations（observation 元素已整体下线，固定关闭）。"""
    return False


def generate_agent_observations_enabled(system_config: Optional[Dict[str, Any]] = None) -> bool:
    """是否生成全局 agent_observations（observation 元素已整体下线，固定关闭）。"""
    return False


def generate_agent_observability_enabled(system_config: Optional[Dict[str, Any]] = None) -> bool:
    """是否在技能包中生成 agent_observability.json（默认关闭）。"""
    cfg = system_config if isinstance(system_config, dict) else {}
    out = cfg.get("parlant_output")
    if isinstance(out, dict) and "generate_agent_observability" in out:
        return bool(out.get("generate_agent_observability"))
    return False


def generate_user_profiles_in_package_enabled(system_config: Optional[Dict[str, Any]] = None) -> bool:
    """是否在技能包中生成 agent_user_profiles.json（默认关闭；与 Step4 是否启用独立）。"""
    cfg = system_config if isinstance(system_config, dict) else {}
    out = cfg.get("parlant_output")
    if isinstance(out, dict) and "generate_user_profiles" in out:
        return bool(out.get("generate_user_profiles"))
    return False


def strip_observation_links_from_guidelines(guidelines: Any) -> None:
    """从 guideline 列表移除 observation 依赖字段。"""
    if not isinstance(guidelines, list):
        return
    for g in guidelines:
        if isinstance(g, dict):
            g.pop("dependencies", None)
            g.pop("bind_observation_ids", None)


def strip_sop_observations_from_journey(journey: Optional[Dict[str, Any]]) -> None:
    """就地移除 journey 内嵌的 sop_observations。"""
    if isinstance(journey, dict):
        journey.pop("sop_observations", None)


def strip_sop_observations_from_package(package: Optional[Dict[str, Any]]) -> None:
    """就地移除 branch/edge LLM 包中的 sop_observations 及 observation 关联字段。"""
    if not isinstance(package, dict):
        return
    package.pop("sop_observations", None)
    for item in package.get("relationship_map") or []:
        if isinstance(item, dict):
            item.pop("observation_ids", None)
