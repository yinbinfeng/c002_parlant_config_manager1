"""通用句型完整性检测（与行业无关，零硬编码业务词）。

用于识别 LLM 输出中的半句截断残留：
- 悬空枚举/并列收尾（"、。" "，" "：" 等）；
- 连接/能愿/介词类收尾（"必须" "以及" "把" 等要求后接成分，不可能结束一个完整句）。

另含三类 instruction 文本元问题共享正则（step3 守卫 / step7 补全 / step8 gate 同源使用）：
- META_ZOMBIE_INSTRUCTION_RE：僵尸节点自述；
- META_SOURCE_ANNOTATION_RE：来源注释泄漏；
- MID_FRAGMENT_RE：句中残句（剥离/合并产物）。
"""

from __future__ import annotations

import re

# 词级收尾即判截断：能愿动词/连词/介词/禁令词，后接成分缺失
_TRUNC_END_WORDS = (
    "必须",
    "需要",
    "应当",
    "应该",
    "将要",
    "将会",
    "可以",
    "可能",
    "包括",
    "包含",
    "以及",
    "或者",
    "并且",
    "而且",
    "如果",
    "按照",
    "根据",
    "针对",
    "不得",
    "禁止",
    "严禁",
)

_SENT_END_PUNCT = "。！？!?.；;"

# 僵尸/元注释式 instruction：节点在自述"本节点已取消/由系统自动跳过"，
# 而非描述坐席动作——应删除节点并改接上下游，禁止保留幽灵节点
META_ZOMBIE_INSTRUCTION_RE = re.compile(
    r"(节点已[被经]?取消|节点已[被经]?移除|已取消本节点|系统自动跳过本节点|无需再次确认.{0,6}直接进入)"
)
# 来源注释泄漏：instruction 里写"（澄清要点：…）/根据多Agent辩论结论"类元信息——
# 澄清答案应自然吸收为动作或路由为 guideline 种子，禁止以来源标签形式留在坐席动作文本里
META_SOURCE_ANNOTATION_RE = re.compile(
    r"(（澄清要点|（澄清答案|\(Clarification note|根据多Agent辩论|根据辩论结论|澄清答案Q\d|根据澄清答案)"
)
# 句中残句：连接/能愿词后紧跟标点（"必须，""随后，""或，"）、句号后紧跟逗号（"。，"）
MID_FRAGMENT_RE = re.compile(
    r"(?:(?<!不)需要[，,、](?!之后)|(?:必须|应当|应该|随后|同时|并且|而且|否则|或|与|及|和)[，,、]|。[，,])"
)


def has_dangling_quote(text: str) -> bool:
    """引号配对检查（中文弯引号/书名号式引号）。"""
    t = str(text or "")
    for lq, rq in (("‘", "’"), ("“", "”"), ("「", "」"), ("『", "』")):
        if t.count(lq) != t.count(rq):
            return True
    return False


def looks_truncated_sentence(text: str) -> bool:
    """判断文本是否疑似半句截断。空串返回 False（空值由专门检查处理）。"""
    t = str(text or "").strip()
    if not t:
        return False
    core = t.rstrip(_SENT_END_PUNCT)
    if not core:
        # 只有标点没有内容（如 "。"）——按截断处理
        return True
    last = core[-1]
    if last in "、，,：:（(「『\"“":
        # 悬空枚举/冒号引出未给内容
        return True
    for w in _TRUNC_END_WORDS:
        if core.endswith(w):
            return True
    # The original detector only covered Chinese dangling words.  English
    # labels/instructions such as "If the customer indicates an intent not"
    # were therefore accepted as complete text.
    if re.search(
        r"\b(?:and|or|if|when|because|not|to|of|under|with|for|an|a|the)$",
        core,
        re.IGNORECASE,
    ):
        return True
    return False
