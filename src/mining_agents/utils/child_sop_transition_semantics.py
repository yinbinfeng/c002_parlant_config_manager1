"""Branch sop_states: transition direction and condition/state alignment checks."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

_ESCALATE_KINDS = frozenset({"escalate", "abort", "objection", "cond", "conditional"})
_HAPPY_KINDS = frozenset({"happy", "conditional", "cond", ""})

# 条件里引用「某状态名」但边指向别处 —— 典型 LLM 串行粘连，不依赖业务词表
_NAMED_STATE_IN_COND = re.compile(r"[「『]([^」』]{2,32})[」』]")
_HANDOFF_CUES = ("进入", "完成后", "转入", "跳到", "上一处理", "继续进入")


def _ensure_list(x: Any) -> List[Any]:
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def _ordered_ids(states: List[dict]) -> List[str]:
    return [
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    ]


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", str(s or "").lower())


def _state_map(states: List[dict]) -> Dict[str, dict]:
    return {
        str(s.get("state_id") or "").strip(): s
        for s in states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    }


def _tokenize_label(text: str) -> Set[str]:
    s = str(text or "").strip()
    return {p for p in re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9]{2,}", s) if len(p) >= 2}


def _state_match_profile(state: dict) -> str:
    """用于对齐的短文本：仅 state_name + description，避免 instruction 多意图污染。"""
    parts = [str(state.get("state_name") or "").strip()]
    desc = str(state.get("description") or "").strip()
    if desc:
        parts.append(desc[:160])
    return " ".join(p for p in parts if p)


def _condition_target_score(condition: str, profile: str) -> float:
    cond = str(condition or "")
    profile = str(profile or "").strip()
    if not cond or not profile:
        return 0.0
    score = 0.0
    for name in _tokenize_label(profile):
        if name in cond:
            score += float(len(name))
    # 状态名整段出现在条件里（常见于「进入咨询应答」类表述）
    for chunk in _tokenize_label(profile.split()[0] if profile else ""):
        if len(chunk) >= 4 and chunk in cond:
            score += float(len(chunk)) + 4.0
    return score


def _is_happy_transition(tr: dict) -> bool:
    kind = str(tr.get("edge_kind") or "happy").strip().lower()
    return kind in _HAPPY_KINDS or kind.startswith("cond")


def _collect_process_lane_ids(states: List[dict], end_ids: Set[str]) -> Set[str]:
    """并行处理态集合：由「多出口」边的非结束靶态导出，并包含指向它们的源态。"""
    smap = _state_map(states)
    lanes: Set[str] = set()
    for st in states:
        if not isinstance(st, dict) or st.get("is_end_state") is True:
            continue
        sid = str(st.get("state_id") or "").strip()
        targets = {
            str(t.get("target_state_id") or "").strip()
            for t in _ensure_list(st.get("transitions"))
            if isinstance(t, dict) and _is_happy_transition(t)
        }
        targets.discard("")
        non_end_targets = targets - end_ids
        if len(targets) >= 2 and non_end_targets:
            lanes |= non_end_targets
    if not lanes:
        return set()
    expanded = set(lanes)
    for st in states:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        for tr in _ensure_list(st.get("transitions")):
            if not isinstance(tr, dict):
                continue
            tgt = str(tr.get("target_state_id") or "").strip()
            if tgt in lanes:
                expanded.add(sid)
    return expanded


def _fork_candidate_targets(
    states: List[dict],
    fork_index: int,
    end_ids: Set[str],
) -> List[str]:
    """分叉点之后、结束态之前的下游处理态（按图顺序）。"""
    ids = _ordered_ids(states)
    smap = _state_map(states)
    out: List[str] = []
    for j in range(fork_index + 1, len(ids)):
        sid = ids[j]
        if sid in end_ids:
            continue
        st = smap.get(sid, {})
        name = str(st.get("state_name") or "")
        if any(m in name for m in ("分叉", "路由")):
            continue
        out.append(sid)
    return out


def _greedy_assign_fork_targets(
    happy: List[dict],
    candidates: List[str],
    profiles: Dict[str, str],
) -> Dict[int, str]:
    """按 condition↔state 文本得分贪心分配互异目标（无领域词表）。"""
    if len(candidates) < 2:
        return {}

    scored_rows: List[Tuple[int, List[Tuple[str, float]]]] = []
    for ti, tr in enumerate(happy):
        cond = str(tr.get("condition") or "")
        row = [(cid, _condition_target_score(cond, profiles.get(cid, ""))) for cid in candidates]
        row.sort(key=lambda x: (-x[1], x[0]))
        scored_rows.append((ti, row))

    scored_rows.sort(key=lambda x: (-(x[1][0][1] if x[1] else 0.0), x[0]))
    used: Set[str] = set()
    assignments: Dict[int, str] = {}

    for ti, row in scored_rows:
        picked = ""
        for cid, sc in row:
            if sc <= 0:
                break
            if cid not in used:
                picked = cid
                used.add(cid)
                break
        if not picked and row and row[0][1] > 0:
            picked = row[0][0]
        if picked:
            assignments[ti] = picked

    # 若文本完全无法区分，按候选顺序依次拆开（仅作结构修复，不打业务标签）
    if len(assignments) < len(happy) and len(candidates) >= len(happy):
        free = [c for c in candidates if c not in used]
        for ti, tr in enumerate(happy):
            if ti in assignments:
                continue
            if free:
                assignments[ti] = free.pop(0)
    return assignments


def _is_misbound_named_handoff(
    condition: str,
    *,
    from_sid: str,
    to_sid: str,
    name_by_id: Dict[str, str],
    idx: Dict[str, int],
) -> bool:
    """条件显式指向某下游态名称，但边未连到该态（结构串线）。"""
    cond = str(condition or "").strip()
    if not cond:
        return False

    quoted = _NAMED_STATE_IN_COND.search(cond)
    if quoted:
        inner = quoted.group(1).strip()
        for sid, name in name_by_id.items():
            if not name or inner not in name:
                continue
            if sid != to_sid and idx.get(sid, 0) > idx.get(from_sid, 0):
                return True

    if not any(cue in cond for cue in _HANDOFF_CUES):
        return False

    for sid, name in name_by_id.items():
        if len(name) < 4 or sid == from_sid or sid == to_sid:
            continue
        if name not in cond:
            continue
        if idx.get(sid, 0) > idx.get(from_sid, 0):
            return True
    return False


def _skeleton_allowed_happy_pairs(skeleton: Optional[Dict[str, Any]]) -> Set[Tuple[str, str]]:
    """F+B 骨架显式 from→to（happy），用于保留 gate 双出口等合法分叉边。"""
    if not isinstance(skeleton, dict):
        return set()
    out: Set[Tuple[str, str]] = set()
    for edge in _ensure_list(skeleton.get("edges")):
        if not isinstance(edge, dict):
            continue
        if not _is_happy_transition(edge):
            continue
        fr = str(edge.get("from") or "").strip()
        to = str(edge.get("to") or "").strip()
        if fr and to:
            out.add((fr, to))
    return out


def patch_branch_intent_fork_targets(
    states: List[dict],
    *,
    skeleton: Optional[Dict[str, Any]] = None,
) -> Tuple[List[dict], List[str]]:
    """修复分叉态多条件同靶：用条件与下游 state 文本对齐分配 target（可选 skeleton 边白名单）。"""
    skeleton_pairs = _skeleton_allowed_happy_pairs(skeleton)
    patches: List[str] = []
    ids = _ordered_ids(states)
    if not ids:
        return states, patches

    idx = {sid: i for i, sid in enumerate(ids)}
    smap = _state_map(states)
    end_ids = {sid for sid, st in smap.items() if st.get("is_end_state") is True}
    name_by_id = {sid: str(st.get("state_name") or "").strip() for sid, st in smap.items()}
    profiles = {sid: _state_match_profile(st) for sid, st in smap.items()}
    process_lanes = _collect_process_lane_ids(states, end_ids)

    out: List[dict] = []
    for state in states:
        if not isinstance(state, dict):
            continue
        st = dict(state)
        sid = str(st.get("state_id") or "").strip()
        if st.get("is_end_state") is True:
            out.append(st)
            continue

        transitions = [t for t in _ensure_list(st.get("transitions")) if isinstance(t, dict)]
        happy = [t for t in transitions if _is_happy_transition(t)]
        other = [t for t in transitions if t not in happy]

        fork_i = idx.get(sid, -1)
        if len(happy) >= 2 and fork_i >= 0:
            norms = {_norm(str(t.get("condition") or "")) for t in happy}
            distinct_conds = len({n for n in norms if n}) >= 2
            targets = {str(t.get("target_state_id") or "").strip() for t in happy}
            if len(targets) == 1:
                candidates = _fork_candidate_targets(states, fork_i, end_ids)
                if len(candidates) >= 2:
                    if distinct_conds:
                        assignments = _greedy_assign_fork_targets(happy, candidates, profiles)
                    else:
                        assignments = {
                            ti: candidates[ti % len(candidates)]
                            for ti in range(len(happy))
                        }
                    fixed_happy: List[dict] = []
                    for ti, tr in enumerate(happy):
                        rec = dict(tr)
                        want = assignments.get(ti, "")
                        cur = str(rec.get("target_state_id") or "").strip()
                        if want and cur != want:
                            patches.append(f"fix_fork_align:{sid}:{cur}->{want}")
                            rec["target_state_id"] = want
                        fixed_happy.append(rec)
                    st["transitions"] = fixed_happy + other
                else:
                    st["transitions"] = transitions
            else:
                st["transitions"] = transitions
        else:
            st["transitions"] = transitions

        role = str(st.get("state_role") or "").strip()
        cleaned: List[dict] = []
        for tr in _ensure_list(st.get("transitions")):
            if not isinstance(tr, dict):
                continue
            cond = str(tr.get("condition") or "")
            tgt = str(tr.get("target_state_id") or "").strip()
            # 并行处理态之间禁止 happy 横跳（应各自归集到 end/merge）
            if (
                _is_happy_transition(tr)
                and role not in ("gate_intent", "path_fork")
                and (sid, tgt) not in skeleton_pairs
                and sid in process_lanes
                and tgt in process_lanes
                and sid != tgt
            ):
                patches.append(f"drop_cross_lane:{sid}->{tgt}")
                continue
            if _is_misbound_named_handoff(
                cond,
                from_sid=sid,
                to_sid=tgt,
                name_by_id=name_by_id,
                idx=idx,
            ):
                patches.append(f"drop_misbound_handoff:{sid}->{tgt}")
                continue
            cleaned.append(tr)
        st["transitions"] = cleaned
        out.append(st)
    return out, patches


_CLEAR_EXIT_MARKERS = ("已明确", "已清晰", "清晰", "可识别", "单一意图", "明确表达")
_VAGUE_NEXT_MARKERS = ("模糊", "选择式澄清", "选择式提问", "无法归类", "仍未明确")


def validate_branch_narrative_coherence(states: List[dict]) -> Tuple[bool, List[str]]:
    """相邻态剧本衔接：禁止「已明确」出口后接「针对模糊」类 instruction。"""
    issues: List[str] = []
    ordered = [s for s in states if isinstance(s, dict)]
    if len(ordered) < 2:
        return True, issues

    by_id = {str(s.get("state_id") or "").strip(): s for s in ordered}

    for state in ordered:
        sid = str(state.get("state_id") or "").strip()
        role = str(state.get("state_role") or "").strip()
        instr = str(state.get("instruction") or "")
        if role == "gate_intent" and instr:
            if ("确认" in instr or "已完成" in instr) and "模糊" not in instr and "判" not in instr:
                issues.append(f"gate_should_judge_not_confirm:{sid}")

    for state in ordered:
        if state.get("is_end_state") is True:
            continue
        sid = str(state.get("state_id") or "").strip()
        transitions = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        for tr in transitions:
            cond = str(tr.get("condition") or "")
            if not any(m in cond for m in _CLEAR_EXIT_MARKERS):
                continue
            tgt = str(tr.get("target_state_id") or "").strip()
            nxt = by_id.get(tgt)
            if not nxt or nxt.get("is_end_state") is True:
                continue
            nxt_role = str(nxt.get("state_role") or "").strip()
            nxt_instr = str(nxt.get("instruction") or "")
            if nxt_role == "clarify_intent" or any(m in nxt_instr for m in _VAGUE_NEXT_MARKERS):
                issues.append(f"narrative_gap_clear_to_clarify:{sid}->{tgt}")

    for i in range(len(ordered) - 1):
        cur = ordered[i]
        nxt = ordered[i + 1]
        if cur.get("is_end_state") or nxt.get("is_end_state"):
            continue
        cur_id = str(cur.get("state_id") or "")
        nxt_id = str(nxt.get("state_id") or "")
        if str(cur.get("state_role") or "") == "clarify_intent" and str(nxt.get("state_role") or "") == "clarify_intent":
            issues.append(f"duplicate_clarify_role:{cur_id}->{nxt_id}")

    return len(issues) == 0, issues


def validate_branch_intent_fork_targets(states: List[dict]) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    ids = _ordered_ids(states)
    idx = {sid: i for i, sid in enumerate(ids)}
    end_ids = {str(s.get("state_id") or "").strip() for s in states if s.get("is_end_state") is True}

    for state in states:
        if not isinstance(state, dict) or state.get("is_end_state") is True:
            continue
        sid = str(state.get("state_id") or "").strip()
        happy = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict) and _is_happy_transition(t)]
        if len(happy) < 2:
            continue
        norms = {_norm(str(t.get("condition") or "")) for t in happy}
        if len({n for n in norms if n}) < 2:
            continue
        targets = {str(t.get("target_state_id") or "").strip() for t in happy}
        if len(targets) == 1:
            issues.append(f"fork_same_target: {sid} -> {next(iter(targets))}")

        fork_i = idx.get(sid, -1)
        if fork_i < 0:
            continue
        candidates = _fork_candidate_targets(states, fork_i, end_ids)
        if len(candidates) >= 2 and len(targets) == 1:
            profiles = {str(s.get("state_id") or "").strip(): _state_match_profile(s) for s in states if isinstance(s, dict)}
            for tr in happy:
                cond = str(tr.get("condition") or "")
                best = max(
                    ((c, _condition_target_score(cond, profiles.get(c, ""))) for c in candidates),
                    key=lambda x: x[1],
                    default=("", 0.0),
                )
                if best[1] <= 0:
                    issues.append(f"fork_unalignable_condition: {sid}")

    return len(issues) == 0, issues


def validate_branch_transition_logic(states: List[dict]) -> Tuple[bool, List[str]]:
    """Structural semantics beyond graph connectivity."""
    issues: List[str] = []
    if not states:
        return False, ["no states"]
    ids = _ordered_ids(states)
    if not ids:
        return False, ["no state ids"]
    idx = {sid: i for i, sid in enumerate(ids)}
    end_ids = {
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and s.get("is_end_state") is True
    }
    name_by_id = {
        str(s.get("state_id") or "").strip(): str(s.get("state_name") or "").strip()
        for s in states
        if isinstance(s, dict)
    }

    for state in states:
        if not isinstance(state, dict) or state.get("is_end_state") is True:
            continue
        sid = str(state.get("state_id") or "").strip()
        i = idx.get(sid, -1)
        if i < 0:
            continue
        instr_n = _norm(state.get("instruction") or "")
        transitions = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        for tr in transitions:
            tgt = str(tr.get("target_state_id") or "").strip()
            if not tgt or tgt not in idx:
                continue
            j = idx[tgt]
            kind = str(tr.get("edge_kind") or "happy").strip().lower()
            cond = str(tr.get("condition") or "").strip()
            cond_n = _norm(cond)

            if tgt == sid:
                issues.append(f"self_loop: {sid}")

            if kind == "happy" or kind.startswith("cond"):
                if j < i and tgt not in end_ids:
                    issues.append(f"backward_happy: {sid} -> {tgt}")

            if any(kind.startswith(k) for k in _ESCALATE_KINDS) or kind in _ESCALATE_KINDS:
                if tgt not in end_ids and j != len(ids) - 1:
                    issues.append(f"escalate_not_to_end: {sid} -> {tgt}")

            if cond_n and cond_n == instr_n:
                issues.append(f"condition_duplicates_instruction: {sid}")

            for later_id in ids[i + 2 :]:
                later_name = name_by_id.get(later_id, "")
                if len(later_name) >= 4 and later_name in cond and j < idx.get(later_id, 999):
                    issues.append(
                        f"condition_leaks_future_state: {sid} mentions「{later_name}」但目标为 {tgt}"
                    )
                    break

    ok = len(issues) == 0
    return ok, issues


def patch_self_loops_and_escalate_edges(states: List[dict]) -> Tuple[List[dict], List[str]]:
    """Remove self-loops; retarget escalate edges to exit state or demote to happy."""
    patches: List[str] = []
    ids = _ordered_ids(states)
    if not ids:
        return states, patches
    idx = {sid: i for i, sid in enumerate(ids)}
    end_ids = {
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and s.get("is_end_state") is True
    }
    primary_end = next(iter(end_ids), ids[-1])

    out: List[dict] = []
    for state in states:
        if not isinstance(state, dict):
            continue
        st = dict(state)
        if st.get("is_end_state") is True:
            out.append(st)
            continue
        sid = str(st.get("state_id") or "").strip()
        i = idx.get(sid, -1)
        new_trans: List[dict] = []
        for tr in _ensure_list(st.get("transitions")):
            if not isinstance(tr, dict):
                continue
            rec = dict(tr)
            tgt = str(rec.get("target_state_id") or "").strip()
            kind = str(rec.get("edge_kind") or "happy").strip().lower()
            if tgt == sid:
                fix_tgt = ids[min(i + 1, len(ids) - 1)] if i >= 0 else primary_end
                if fix_tgt and fix_tgt != sid:
                    patches.append(f"fix_self_loop:{sid}->{fix_tgt}")
                    rec["target_state_id"] = fix_tgt
                    tgt = fix_tgt
                else:
                    patches.append(f"drop_self_loop:{sid}")
                    continue
            is_escalate = any(kind.startswith(k) for k in _ESCALATE_KINDS) or kind in _ESCALATE_KINDS
            if is_escalate and tgt and tgt not in end_ids:
                if primary_end and tgt != primary_end:
                    patches.append(f"fix_escalate_target:{sid}->{primary_end}")
                    rec["target_state_id"] = primary_end
                else:
                    patches.append(f"demote_escalate:{sid}")
                    rec["edge_kind"] = "happy"
            new_trans.append(rec)
        st["transitions"] = new_trans
        out.append(st)
    return out, patches


def patch_branch_transition_logic(states: List[dict]) -> Tuple[List[dict], List[str]]:
    """Fix common LLM mistakes: backward happy edges, skip-ahead happy edges."""
    patches: List[str] = []
    out: List[dict] = []
    ids = _ordered_ids(states)
    if not ids:
        return states, patches
    idx = {sid: i for i, sid in enumerate(ids)}
    end_id = ids[-1]

    for state in states:
        if not isinstance(state, dict):
            continue
        st = dict(state)
        if st.get("is_end_state") is True:
            out.append(st)
            continue
        sid = str(st.get("state_id") or "").strip()
        i = idx.get(sid, -1)
        new_trans: List[dict] = []
        for tr in _ensure_list(st.get("transitions")):
            if not isinstance(tr, dict):
                continue
            rec = dict(tr)
            tgt = str(rec.get("target_state_id") or "").strip()
            kind = str(rec.get("edge_kind") or "happy").strip().lower()
            if tgt not in idx:
                new_trans.append(rec)
                continue
            j = idx[tgt]
            if (kind == "happy" or kind.startswith("cond")) and tgt not in {end_id}:
                if j < i:
                    fix_tgt = ids[min(i + 1, len(ids) - 1)]
                    if fix_tgt != tgt:
                        patches.append(f"fix_backward:{sid}:{tgt}->{fix_tgt}")
                        rec["target_state_id"] = fix_tgt
            new_trans.append(rec)
        st["transitions"] = new_trans
        out.append(st)
    return out, patches
