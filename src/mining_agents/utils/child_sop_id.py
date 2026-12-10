"""Stable ASCII branch/edge SOP identifiers (no Chinese in sop_id)."""

from __future__ import annotations

import re


def ascii_slug(text: str, *, max_len: int = 48) -> str:
    """Lowercase ASCII slug; strips CJK and other non-alphanumeric characters."""
    t = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    if max_len > 0 and len(t) > max_len:
        t = t[:max_len].rstrip("_")
    return t or "id"


def normalize_branch_node_id(node_id: str) -> str:
    """Keep canonical backbone ids (node_001); otherwise slug."""
    nid = str(node_id or "").strip()
    if re.fullmatch(r"node_\d{3}", nid, re.IGNORECASE):
        return nid.lower()
    return ascii_slug(nid, max_len=16)


def build_branch_sop_id(main_journey_name: str, node_id: str) -> str:
    """e.g. main_journey__branch_node_002_sop_001"""
    main = ascii_slug(main_journey_name, max_len=32)
    node = normalize_branch_node_id(node_id)
    return f"{main}__branch_{node}_sop_001"


def build_branch_sop_id_skipped(main_journey_name: str, node_id: str) -> str:
    main = ascii_slug(main_journey_name, max_len=32)
    node = normalize_branch_node_id(node_id)
    return f"{main}__branch_{node}_skipped"
