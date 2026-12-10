#!/usr/bin/env python3
"""Legacy: sync main SOP child_journeys[].trigger FROM child packages (deprecated).

主侧权威请使用 main_child_trigger_authority.apply_main_child_triggers_from_blueprint。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple


def activation_trigger_from_child_sop(sop: Dict[str, Any]) -> str:
    """Read authoritative activation text from a branch/edge sop.json."""
    if not isinstance(sop, dict):
        return ""
    pj = sop.get("parlant_journey") or {}
    if isinstance(pj, dict):
        conditions = pj.get("conditions") or []
        if conditions and str(conditions[0] or "").strip():
            return str(conditions[0]).strip()
    triggers = sop.get("trigger_conditions") or []
    if triggers and isinstance(triggers[0], dict):
        return str(triggers[0].get("trigger") or "").strip()
    return ""


def _load_child_sop(journeys_root: Path, journey_name: str) -> Dict[str, Any] | None:
    path = journeys_root / journey_name / "sop.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def sync_main_child_journey_triggers_from_packages(
    main_sop: Dict[str, Any],
    *,
    journeys_root: Path | str,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Overwrite main sop child_journeys[].trigger from each child package's activation condition.

    Returns (updated_main_sop, meta) where meta lists synced / missing / empty entries.
    """
    root = Path(journeys_root)
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    synced: List[Dict[str, str]] = []
    missing: List[Dict[str, str]] = []
    empty: List[Dict[str, str]] = []

    for st in out.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        for cj in st.get("child_journeys") or []:
            if not isinstance(cj, dict):
                continue
            jname = str(cj.get("journey_name") or "").strip()
            jtype = str(cj.get("journey_type") or "branch").strip().lower()
            if not jname:
                continue
            child_sop = _load_child_sop(root, jname)
            if child_sop is None:
                missing.append(
                    {"state_id": sid, "journey_type": jtype, "journey_name": jname}
                )
                continue
            trigger = activation_trigger_from_child_sop(child_sop)
            if not trigger:
                empty.append(
                    {"state_id": sid, "journey_type": jtype, "journey_name": jname}
                )
                continue
            cj["trigger"] = trigger
            synced.append(
                {
                    "state_id": sid,
                    "journey_type": jtype,
                    "journey_name": jname,
                    "trigger_len": str(len(trigger)),
                }
            )

    meta = {
        "journeys_root": str(root.resolve()),
        "synced_count": len(synced),
        "missing_count": len(missing),
        "empty_count": len(empty),
        "synced": synced,
        "missing": missing,
        "empty": empty,
    }
    return out, meta


def preserve_child_journey_triggers_from_baseline(
    *,
    baseline: Dict[str, Any],
    candidate: Dict[str, Any],
) -> Dict[str, Any]:
    """Restore child_journeys[].trigger from baseline after LLM rewrite (shape unchanged)."""
    out = json.loads(json.dumps(candidate, ensure_ascii=False))
    base_by_state: Dict[str, Dict[tuple[str, str], str]] = {}
    for st in baseline.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        mapping: Dict[tuple[str, str], str] = {}
        for cj in st.get("child_journeys") or []:
            if not isinstance(cj, dict):
                continue
            key = (
                str(cj.get("journey_type") or "branch").strip().lower(),
                str(cj.get("journey_name") or "").strip(),
            )
            if key[1]:
                mapping[key] = str(cj.get("trigger") or "").strip()
        if sid:
            base_by_state[sid] = mapping

    for st in out.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        mapping = base_by_state.get(sid) or {}
        for cj in st.get("child_journeys") or []:
            if not isinstance(cj, dict):
                continue
            key = (
                str(cj.get("journey_type") or "branch").strip().lower(),
                str(cj.get("journey_name") or "").strip(),
            )
            prev = mapping.get(key, "")
            if prev:
                cj["trigger"] = prev
    return out
