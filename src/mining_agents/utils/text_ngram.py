"""轻量文本 n-gram 相似工具。

用途：SOP 忠实度校验（source_evidence 审计、子句覆盖度、节点语义接地检测）。
CJK 主导文本使用字符 bigram，拉丁主导文本使用词 unigram，均为确定性计算。
"""

from __future__ import annotations

import re
from typing import Set

_CJK_RE = re.compile(r"[一-鿿぀-ヿ]")
_LATIN_WORD_RE = re.compile(r"[a-zA-Z0-9]{2,}")
_NORM_KEEP_RE = re.compile(r"[^一-鿿぀-ヿ0-9a-zA-Z]+")


def text_ngrams(text: str) -> Set[str]:
    """返回规范化 n-gram 集合：CJK 主导→字符 bigram；拉丁主导→词 unigram。"""
    if not text:
        return set()
    cjk_count = len(_CJK_RE.findall(text))
    latin_word_count = len(_LATIN_WORD_RE.findall(text))
    if cjk_count >= 4 and cjk_count >= latin_word_count:
        norm = _NORM_KEEP_RE.sub("", text).lower()
        if len(norm) <= 1:
            return {norm} if norm else set()
        return {norm[i : i + 2] for i in range(len(norm) - 1)}
    return {w.lower() for w in _LATIN_WORD_RE.findall(text)}


def containment(a_ngrams: Set[str], b_ngrams: Set[str]) -> float:
    """a 的 n-gram 被 b 覆盖的比例：|a∩b| / |a|。"""
    if not a_ngrams:
        return 0.0
    return len(a_ngrams & b_ngrams) / len(a_ngrams)
