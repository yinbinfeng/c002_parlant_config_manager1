"""规范 agent_canned_responses API 输出字段。"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence

_AGENT_CANNED_STRIPPED_FIELDS: tuple[str, ...] = (
    "language",
    "source_sop_id",
    "source_node_id",
    "source_node_name",
)


def normalize_agent_canned_response_item(item: dict) -> dict:
    if not isinstance(item, dict):
        return {}
    return {k: v for k, v in item.items() if k not in _AGENT_CANNED_STRIPPED_FIELDS}


def normalize_agent_canned_responses_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    items = out.get("agent_canned_responses")
    if isinstance(items, list):
        out["agent_canned_responses"] = [
            normalize_agent_canned_response_item(x) for x in items if isinstance(x, dict)
        ]
    return out


def normalize_agent_canned_responses_list(items: Sequence[Any]) -> List[dict]:
    return [normalize_agent_canned_response_item(x) for x in (items or []) if isinstance(x, dict)]
