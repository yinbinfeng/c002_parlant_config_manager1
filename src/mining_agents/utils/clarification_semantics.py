#!/usr/bin/env python3
"""Clarification Q&A signal detection and hints for main SOP enrichment."""

from __future__ import annotations

from typing import Any, Dict, List

from .business_text_utils import is_low_signal_clarification_answer


def detect_clarification_low_signal(questions: List[Dict[str, str]] | None) -> bool:
    items = questions or []
    if not items:
        return True
    for item in items:
        if not isinstance(item, dict):
            continue
        if not is_low_signal_clarification_answer(str(item.get("answer", ""))):
            return False
    return True


def build_clarification_node_hints(
    questions: List[Dict[str, str]] | None,
    *,
    max_hints: int = 8,
) -> List[Dict[str, str]]:
    """High-signal answers only; for enricher / prompts."""
    hints: List[Dict[str, str]] = []
    for item in questions or []:
        if not isinstance(item, dict):
            continue
        q = str(item.get("question", "")).strip()
        a = str(item.get("answer", "")).strip()
        if not q or is_low_signal_clarification_answer(a):
            continue
        hints.append({"question": q, "answer": a})
        if len(hints) >= max_hints:
            break
    return hints


def clarification_document_low_signal(doc: Dict[str, Any] | None) -> bool:
    if not isinstance(doc, dict):
        return True
    qs = doc.get("questions")
    if not isinstance(qs, list):
        return True
    items = [
        {"question": str(x.get("question", "")), "answer": str(x.get("answer", ""))}
        for x in qs
        if isinstance(x, dict)
    ]
    return detect_clarification_low_signal(items)
