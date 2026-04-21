# -*- coding: utf-8 -*-
"""流水线预取检索结果：截断与提示词约束（避免 ReAct 重复调用工具与占位话术）"""


def truncate_research_text(text: str, max_chars: int = 14000) -> str:
    """限制注入提示词的检索长度，降低上下文爆炸与模型异常输出概率。"""
    s = (text or "").strip()
    if not s:
        return ""
    if len(s) <= max_chars:
        return s
    return (
        s[:max_chars]
        + f"\n\n[TRUNCATED] 检索正文过长，已保留前 {max_chars} 字符供模型使用。"
    )


# 抑制部分模型在 ReAct/长上下文中输出的英语占位句（与 Tavily 无关）
ANTI_REACT_PLACEHOLDER_GUARD = (
    "\n\n【输出禁令】禁止输出任何英语占位或对话套话，例如包含 "
    "\"interrupted\"、\"What can I do for you\"、\"I noticed that you\" 的句子；"
    "必须直接产出任务要求的结构化内容（中文或 JSON）。\n"
)
