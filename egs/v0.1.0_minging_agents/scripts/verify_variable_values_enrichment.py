#!/usr/bin/env python3
"""验证动态 SOP 描述不补成枚举，显式枚举保持原逻辑。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from mining_agents.utils.variable_values_enrichment import (  # noqa: E402
    enrich_variable_values_via_llm,
    enrich_variable_values_with_rules,
    parse_variable_values_from_description,
)


def verify_placeholder_enums() -> None:
    """覆盖生成器标记的动态描述，并保留显式枚举和普通描述。"""
    placeholders = [
        "每月流量【XX】G",
        "【XX套餐】",
        "每月增加【XX】G流量",
        "【XX】分钟通话",
        "月费仅增加【XX】元",
        "【X月X日】",
        "【XX视频会员/云存储】",
        "{{plan_name}}",
        "{plan_name}",
        "#套餐名称#",
    ]
    for placeholder in placeholders:
        for prefix in ("SOP 待确认动态字段", "SOP 显式动态plan_name", "SOP 动态字段", "SOP 槽位", "SOP 占位"):
            description = f"{prefix}：{placeholder}"
            assert parse_variable_values_from_description(description) == [], description
            result = enrich_variable_values_with_rules([{"description": description, "values": []}])
            assert result[0]["values"] == [], result
        result = enrich_variable_values_with_rules([{"description": description, "values": [placeholder]}])
        assert result[0]["values"] == [placeholder], result

    assert parse_variable_values_from_description("意向：高/中/低") == ["高", "中", "低"]
    assert parse_variable_values_from_description("选项: true,false") == ["true", "false"]
    assert parse_variable_values_from_description("等级：A级，B级") == ["A级", "B级"]
    assert parse_variable_values_from_description("优先级：【高】，【中】，【低】") == ["【高】", "【中】", "【低】"]
    result = enrich_variable_values_with_rules([{"description": "优先级", "values": ["【高】", "【低】"]}])
    assert result[0]["values"] == ["【高】", "【低】"], result


async def verify_llm_enum_compatibility() -> None:
    """保留模型已给出的枚举，修复只作用于描述兜底。"""
    llm = SimpleNamespace(call_llm=AsyncMock(return_value=json.dumps({
        "variables": [{"id": "priority", "values": ["【高】", "【低】"]}],
    })))
    result, _ = await enrich_variable_values_via_llm(
        [{"id": "priority", "description": "优先级"}], llm_agent=llm, context={},
    )
    assert result[0]["values"] == ["【高】", "【低】"], result


if __name__ == "__main__":
    verify_placeholder_enums()
    asyncio.run(verify_llm_enum_compatibility())
    print("变量枚举回归验证通过")
