#!/usr/bin/env python3
"""Guideline 语义去重：同层去重 + 跨层（journey vs global）重合过滤。

判定方式：condition / condition+action 文本归一化后做字符 bigram Jaccard，
任一维度超过阈值即视为语义重合。跨层冲突时全局优先（删 journey 侧）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

_PUNCT_RE = re.compile(r"[\s,，.。;；:：、!！?？'\"'\"()（）\[\]【】<>《》/\\|_\-—~`*]+")

# 全局规则不得绑定具体节点：LLM 偶发在 condition/action 中夹带 node_xxx 指代，按从长到短剥离
_NODE_REF_PATTERNS = (
    re.compile(r"\s*在\s*node_\d+\s*中"),
    re.compile(r"\s*在\s*node_\d+"),
    re.compile(r"\s*node_\d+\s*中"),
    re.compile(r"\s*node_\d+"),
)


def strip_node_refs_from_global_guidelines(guidelines: List[Dict[str, Any]]) -> List[str]:
    """剥离全局 guideline condition/action 中的 node_xxx 指代（节点级约束属 journey guideline 职责）。

    原地修改，返回清理记录。仅用于全局规则文件（agent_guidelines.json）。"""
    notes: List[str] = []
    for g in guidelines or []:
        if not isinstance(g, dict):
            continue
        for field in ("condition", "action"):
            raw = str(g.get(field) or "")
            if "node_" not in raw:
                continue
            cleaned = raw
            for pat in _NODE_REF_PATTERNS:
                cleaned = pat.sub("", cleaned)
            cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
            # 剥离后 CJK 之间的孤立空格一并去掉（"当家长 表达" → "当家长表达"）
            cleaned = re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", cleaned)
            if cleaned != raw:
                g[field] = cleaned
                notes.append(f"strip_node_ref:{g.get('guideline_id')}:{field}")
    return notes


def _norm_text(text: str) -> str:
    return _PUNCT_RE.sub("", str(text or "").lower())


def _char_ngrams(text: str, n: int = 2) -> set:
    t = _norm_text(text)
    if not t:
        return set()
    if len(t) <= n:
        return {t}
    return {t[i : i + n] for i in range(len(t) - n + 1)}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter <= 0:
        return 0.0
    return inter / float(len(a | b))


def _containment(a: set, b: set) -> float:
    """包含度：|A∩B| / min(|A|,|B|)。短规则是长规则的子集时捕获 Jaccard 漏判。"""
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter <= 0:
        return 0.0
    return inter / float(min(len(a), len(b)))


def guideline_similarity(a: Dict[str, Any], b: Dict[str, Any]) -> float:
    """两条 guideline 的语义相似度。

    动作明显不同时不判重；否则取 condition Jaccard、condition+action Jaccard
    与 condition 包含度的最大值（包含度要求较短 condition 至少 6 个 bigram）。
    """
    ca = _char_ngrams(str(a.get("condition") or ""))
    cb = _char_ngrams(str(b.get("condition") or ""))
    aa = _char_ngrams(str(a.get("action") or ""))
    ab = _char_ngrams(str(b.get("action") or ""))
    if aa and ab and _jaccard(aa, ab) < 0.1 and _containment(aa, ab) < 0.2:
        return 0.0
    fa = _char_ngrams(str(a.get("condition") or "") + "|" + str(a.get("action") or ""))
    fb = _char_ngrams(str(b.get("condition") or "") + "|" + str(b.get("action") or ""))
    sim = max(_jaccard(ca, cb), _jaccard(fa, fb))
    if min(len(ca), len(cb)) >= 6:
        sim = max(sim, _containment(ca, cb))
    return sim


def _gid(g: Dict[str, Any], idx: int) -> str:
    return str(g.get("guideline_id") or f"guideline_{idx}")


def dedupe_guidelines_intra(
    guidelines: List[Dict[str, Any]], *, threshold: float = 0.6
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """同层去重：保留先出现的条目，删除与已保留条目语义重合的后来者。"""
    kept: List[Dict[str, Any]] = []
    notes: List[str] = []
    for idx, g in enumerate(guidelines or []):
        if not isinstance(g, dict):
            continue
        best = 0.0
        dup_of = None
        for k in kept:
            sim = guideline_similarity(g, k)
            if sim > best:
                best = sim
                dup_of = k
        if dup_of is not None and best >= threshold:
            notes.append(f"intra_dup:{_gid(g, idx)}~={_gid(dup_of, -1)}({best:.2f})")
            continue
        kept.append(g)
    return kept, notes


def filter_journey_overlap_with_global(
    journey_guidelines: List[Dict[str, Any]],
    global_guidelines: List[Dict[str, Any]],
    *,
    threshold: float = 0.55,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """跨层去重：journey 规则与任一全局规则语义重合时删 journey 侧（全局优先）。"""
    kept: List[Dict[str, Any]] = []
    notes: List[str] = []
    globals_only = [g for g in (global_guidelines or []) if isinstance(g, dict)]
    for idx, g in enumerate(journey_guidelines or []):
        if not isinstance(g, dict):
            continue
        best = 0.0
        hit = None
        for gl in globals_only:
            sim = guideline_similarity(g, gl)
            if sim > best:
                best = sim
                hit = gl
        if hit is not None and best >= threshold:
            notes.append(f"cross_layer_dup:{_gid(g, idx)}~={_gid(hit, -1)}({best:.2f})")
            continue
        kept.append(g)
    return kept, notes
