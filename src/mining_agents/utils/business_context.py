"""业务描述与「具体业务场景」占位符（CLI --business-scenario）。"""

from __future__ import annotations


def normalize_business_scenario(raw: str | None) -> str:
    return (raw or "").strip()


def placeholder_business_scenario(business_scenario: str | None) -> str:
    """模板中 {business_scenario} 的短替换：未指定时给出可读占位。"""
    s = normalize_business_scenario(business_scenario)
    return s if s else "（未额外指定具体业务场景）"


def apply_business_placeholders(
    template: str,
    *,
    business_desc: str,
    business_scenario: str | None = None,
) -> str:
    """替换 {business_desc} 与 {business_scenario}（与其它占位符可组合使用）。"""
    t = str(template or "")
    return t.replace("{business_desc}", str(business_desc or "")).replace(
        "{business_scenario}",
        placeholder_business_scenario(business_scenario),
    )


def scenario_block_markdown(business_scenario: str | None) -> str:
    """嵌入提示词的多行「具体业务场景」小节。"""
    s = normalize_business_scenario(business_scenario)
    if not s:
        return "## 具体业务场景（可选）\n（未额外指定；请仅依据上方业务描述推断。）"
    return (
        "## 具体业务场景（请优先贴合）\n"
        f"{s}\n"
        "（主干 journey、二级分支、术语与话术应优先服务该场景。）"
    )
