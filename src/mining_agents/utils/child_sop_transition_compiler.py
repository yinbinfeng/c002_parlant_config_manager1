"""Compile branch journey sop_states: flat condition → transitions[], normalize names."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_DEFAULT_BRANCH_STATE_NAMES: List[str] = [
    "分支接管",
    "必要信息澄清",
    "方案或说明提供",
    "结果确认与风险边界",
    "回归主干",
]

_GENERIC_LEAVE_CONDITION = "已满足离开本状态、可进入下一处理步骤的条件"


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def _state_index(state_id: str) -> Optional[int]:
    m = re.fullmatch(r"branch_state_(\d+)", str(state_id or "").strip())
    if not m:
        return None
    return int(m.group(1))


def looks_misaligned_branch_state_name(name: str, state_id: str = "") -> bool:
    n = str(name or "").strip()
    if not n:
        return True
    if re.fullmatch(r"\d+", n):
        return True
    if re.fullmatch(r"branch_state_\d+", n, re.IGNORECASE):
        return True
    sid = str(state_id or "").strip()
    if sid and re.fullmatch(r"branch_state_(\d+)", sid, re.IGNORECASE):
        idx = int(re.fullmatch(r"branch_state_(\d+)", sid, re.IGNORECASE).group(1))
        if n == f"{idx:03d}" or n == str(idx):
            return True
    return False


def suggest_branch_state_name(index: int, instruction: str = "") -> str:
    if 0 <= index < len(_DEFAULT_BRANCH_STATE_NAMES):
        default = _DEFAULT_BRANCH_STATE_NAMES[index]
    else:
        default = f"分支步骤{index + 1}"
    instr = re.sub(r"\s+", " ", str(instruction or "").strip())
    if len(instr) >= 4:
        short = instr[:14].rstrip("，。；、 ")
        if short and not looks_misaligned_branch_state_name(short):
            return short
    return default


def normalize_branch_state_names(states: List[dict]) -> List[dict]:
    out: List[dict] = []
    for i, state in enumerate(states):
        if not isinstance(state, dict):
            continue
        st = dict(state)
        sid = str(st.get("state_id") or f"branch_state_{i:03d}").strip()
        idx = _state_index(sid)
        if idx is None:
            idx = i
        name = str(st.get("state_name") or "").strip()
        if looks_misaligned_branch_state_name(name, sid):
            st["state_name"] = suggest_branch_state_name(idx, str(st.get("instruction") or ""))
        out.append(st)
    return out


def _normalize_transition_record(
    trans: dict,
    *,
    default_target: str,
    legacy_condition: str,
    legacy_examples: List[str],
) -> Optional[dict]:
    if not isinstance(trans, dict):
        return None
    target = str(trans.get("target_state_id") or default_target).strip()
    if not target:
        return None
    condition = str(trans.get("condition") or legacy_condition or _GENERIC_LEAVE_CONDITION).strip()
    out: Dict[str, Any] = {
        "target_state_id": target,
        "condition": condition,
    }
    examples = _ensure_list(trans.get("condition_examples"))
    if not examples:
        examples = [str(x).strip() for x in legacy_examples if str(x).strip()]
    if examples:
        out["condition_examples"] = examples[:4]
    edge_kind = str(trans.get("edge_kind") or "").strip()
    if edge_kind:
        out["edge_kind"] = edge_kind
    return out


def compile_branch_sop_states(
    states: List[dict],
    *,
    cfg: Optional[Dict[str, Any]] = None,
) -> List[dict]:
    """Materialize transitions[] from flat condition and normalize state names."""
    cfg = cfg or {}
    if not states:
        return []

    working = normalize_branch_state_names([dict(s) for s in states if isinstance(s, dict)])
    state_ids = [str(s.get("state_id") or "").strip() for s in working]
    id_set = {sid for sid in state_ids if sid}

    compiled: List[dict] = []
    for i, state in enumerate(working):
        st = dict(state)
        sid = str(st.get("state_id") or f"branch_state_{i:03d}").strip()
        st["state_id"] = sid
        st.setdefault("state_type", "chat")

        legacy_condition = str(st.pop("condition", "") or "").strip()
        legacy_examples = [str(x).strip() for x in _ensure_list(st.pop("condition_examples", [])) if str(x).strip()]
        if legacy_condition and cfg.get("keep_legacy_condition", True):
            st["transition_compiler_legacy_condition"] = legacy_condition

        is_last = i >= len(working) - 1
        if st.get("is_end_state") is True or is_last:
            st["is_end_state"] = True
            st["return_to_parent"] = st.get("return_to_parent", True)
            st["transitions"] = []
            compiled.append(st)
            continue

        default_target = str(working[i + 1].get("state_id") or f"branch_state_{i + 1:03d}").strip()
        raw_transitions = [t for t in _ensure_list(st.get("transitions")) if isinstance(t, dict)]

        normalized: List[dict] = []
        for t in raw_transitions:
            rec = _normalize_transition_record(
                t,
                default_target=default_target,
                legacy_condition=legacy_condition,
                legacy_examples=legacy_examples,
            )
            if rec and rec["target_state_id"] in id_set:
                normalized.append(rec)

        if not normalized:
            if legacy_condition:
                normalized.append(
                    {
                        "target_state_id": default_target,
                        "condition": legacy_condition,
                        **({"condition_examples": legacy_examples[:4]} if legacy_examples else {}),
                    }
                )
            else:
                normalized.append(
                    {
                        "target_state_id": default_target,
                        "condition": _GENERIC_LEAVE_CONDITION,
                    }
                )

        st["transitions"] = normalized
        compiled.append(st)

    return compiled
