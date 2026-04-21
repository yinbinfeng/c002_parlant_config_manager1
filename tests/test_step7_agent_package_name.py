#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step7 agent 包目录名：显式参数与规范化。"""

import pytest

from mining_agents.steps.step7_config_assembly import (
    _derive_agent_id,
    _normalize_agent_package_slug,
    _resolve_agent_directory_name,
)


def test_normalize_agent_package_slug_basic():
    assert _normalize_agent_package_slug("Lantu-Auto") == "lantu_auto"
    assert _normalize_agent_package_slug("  my_agent  ") == "my_agent"


def test_normalize_agent_package_slug_empty_raises():
    with pytest.raises(ValueError):
        _normalize_agent_package_slug("")
    with pytest.raises(ValueError):
        _normalize_agent_package_slug("   ")


def test_normalize_agent_package_slug_chinese_uses_pinyin():
    assert _normalize_agent_package_slug("中文") == "zhong_wen"
    assert _normalize_agent_package_slug("岚途汽车") == "lan_tu_qi_che"


def test_resolve_explicit_overrides_derive():
    ctx = {
        "agent_package_name": "lant_u_outbound",
        "business_desc": "与保险无关的描述用于触发哈希",
    }
    name, explicit = _resolve_agent_directory_name(ctx)
    assert explicit is True
    assert name == "lant_u_outbound"
    assert name != _derive_agent_id(ctx["business_desc"])


def test_resolve_omitted_uses_derive():
    ctx = {"business_desc": "日本共荣保险外呼挽留"}
    name, explicit = _resolve_agent_directory_name(ctx)
    assert explicit is False
    assert name == "kyoroei_insurance_retention"
