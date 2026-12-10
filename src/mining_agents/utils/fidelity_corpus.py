"""保真校验对照语料组装（SOP 正文 + 澄清答案）。

方向约定（两层语料，职责不同）：
- grounding 层（反虚构）：C4 品牌词、C5 数字参数、B1a 培育语义、B4 节点语义着落等
  「journey 内容必须在输入中有出处」类检查，使用扩展语料——questions 的答案是
  人工确认过的合法输入，其中的参数/术语/承诺允许落地到 journey；
- coverage 层（覆盖检查）：C1/C1b/C2/C3「SOP 内容必须被 journey 体现」类检查仍只用
  SOP 正文。Q&A 的覆盖通过 semantic_routing_map 种子消费链路保证（step3/7），
  不对 Q&A 原文做逐句覆盖强约束（答案是解释性长文，逐句覆盖会误伤）。
"""

from typing import Any

from .clarification_answers_parser import clarification_payload_to_flat_map


def clarification_answers_text(clarification_answers: Any) -> str:
    """把澄清答案 payload 拍平为「问题：答案」按行拼接的纯文本。"""
    if not isinstance(clarification_answers, dict):
        return ""
    flat = clarification_payload_to_flat_map(clarification_answers)
    if not flat:
        return ""
    lines = []
    for q, a in flat.items():
        q_s = str(q or "").strip()
        a_s = str(a or "").strip()
        if not a_s:
            continue
        lines.append(f"{q_s}：{a_s}" if q_s else a_s)
    return "\n".join(lines)


def extend_grounding_corpus(sop_text: str, clarification_answers: Any) -> str:
    """SOP 正文 + 澄清答案文本，供反虚构类保真检查的对照语料使用。"""
    answers_text = clarification_answers_text(clarification_answers)
    base = str(sop_text or "")
    if not answers_text:
        return base
    return f"{base}\n{answers_text}"
