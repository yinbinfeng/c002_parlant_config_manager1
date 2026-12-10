"""Deterministic literal-fact grounding for generated global guidelines."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple

from .sop_requirement_manifest import extract_literal_facts, validate_candidate_grounding


_SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?|[^。！？!?；;\n]+$")


def _unsupported_facts(text: str, allowed: set[str]) -> List[Dict[str, str]]:
    return [fact for fact in extract_literal_facts(text) if fact.get("key") not in allowed]


def _unsupported_claims(text: str, grounded_text: str) -> List[str]:
    result = validate_candidate_grounding(
        [("guideline", str(text or ""))],
        source_text=grounded_text,
    )
    return [
        str(issue.get("actual") or "")
        for issue in (result.get("blockers") or [])
        if str(issue.get("code") or "") == "UNSUPPORTED_CLAIM"
    ]


def sanitize_guideline_literal_facts(
    guidelines: Sequence[Dict[str, Any]] | None,
    *,
    grounded_text: str,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Drop behavioral thresholds and explanation clauses absent from source evidence."""
    allowed = {fact["key"] for fact in extract_literal_facts(grounded_text)}
    output: List[Dict[str, Any]] = []
    patches: List[str] = []
    for index, raw in enumerate(guidelines or []):
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        authoritative = " ".join(
            str(item.get(field) or "") for field in ("condition", "action")
        )
        unsupported = _unsupported_facts(authoritative, allowed)
        unsupported_claims = _unsupported_claims(authoritative, grounded_text)
        if unsupported or unsupported_claims:
            values = ",".join(
                [str(fact.get("raw") or "") for fact in unsupported]
                + unsupported_claims
            )
            patches.append(f"drop_guideline:{index}:unsupported={values}")
            continue

        description = str(item.get("description") or "").strip()
        if description:
            kept: List[str] = []
            removed: List[str] = []
            for match in _SENTENCE_RE.finditer(description):
                sentence = match.group(0).strip()
                if not sentence:
                    continue
                facts = _unsupported_facts(sentence, allowed)
                claims = _unsupported_claims(sentence, grounded_text)
                if facts or claims:
                    removed.extend(str(fact.get("raw") or "") for fact in facts)
                    removed.extend(claims)
                else:
                    kept.append(sentence)
            if removed:
                item["description"] = "".join(kept).strip()
                patches.append(
                    f"trim_description:{index}:unsupported={','.join(removed)}"
                )
        output.append(item)
    return output, patches


__all__ = ["sanitize_guideline_literal_facts"]
