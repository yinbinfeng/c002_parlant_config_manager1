"""Response-only cleanup for generated Journey chat states."""

from __future__ import annotations

import re
from typing import Any


_SECTION_LABEL = re.compile(r"(?:执行动作|固定话[术述])[：:]?")


def strip_chat_state_labels_for_response(definition: dict[str, Any]) -> dict[str, Any]:
    """Remove generated action/script labels wherever they occur in chat_state."""
    for journey in (definition.get("journeys") or {}).get("journeys") or []:
        if not isinstance(journey, dict):
            continue
        for state in journey.get("states") or []:
            if not isinstance(state, dict) or not isinstance(state.get("chat_state"), str):
                continue
            state["chat_state"] = _SECTION_LABEL.sub("", state["chat_state"])
    return definition
