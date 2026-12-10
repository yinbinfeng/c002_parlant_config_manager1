"""主 journey 不可达状态修复。

背景（2026-08-06）：SOP 的顺序子步（如 4.1「完成地址信息收集」）若未被
分流物化/ P0 收口边覆盖，会成为孤儿节点（无入边），gate 报 unreachable。

策略：从入口 BFS 求可达集；对每个不可达状态，在已可达且非终态的候选中
用语义重合度（char n-gram containment）选最优前驱，补一条带具体语义的
衔接边；迭代到收敛。
"""

from __future__ import annotations

import re
from collections import deque
from typing import Any, Dict, List, Set, Tuple

from .text_ngram import containment, text_ngrams

_NODE_NUM_PREFIX_RE = re.compile(r"^\s*[\d][\d\.\s]*")


def _short_label(state: Dict[str, Any]) -> str:
    name = str(state.get("state_name") or state.get("state_id") or "").strip()
    return _NODE_NUM_PREFIX_RE.sub("", name).strip() or str(state.get("state_id") or "")


def _state_blob(state: Dict[str, Any]) -> str:
    return " ".join(
        str(state.get(k) or "")
        for k in ("state_id", "state_name", "instruction", "description")
    )


def _edges_of(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [t for t in (state.get("transitions") or []) if isinstance(t, dict)]


def _targets(state: Dict[str, Any]) -> List[str]:
    return [
        str(t.get("target") or t.get("target_state_id") or "").strip()
        for t in _edges_of(state)
        if str(t.get("target") or t.get("target_state_id") or "").strip()
    ]


def _reachable_from(states: List[Dict[str, Any]], entry_id: str) -> set:
    by_id = {str(s.get("state_id") or ""): s for s in states}
    seen = {entry_id}
    dq = deque([entry_id])
    while dq:
        x = dq.popleft()
        for t in _targets(by_id.get(x) or {}):
            if t and t not in seen:
                seen.add(t)
                dq.append(t)
    return seen


def repair_unreachable_states(
    states: List[Dict[str, Any]],
    *,
    entry_state_id: str = "",
    max_repairs: int = 8,
    mode: str = "legacy",
    evidence_edges: Set[Tuple[str, str]] | None = None,
    audit_records: List[Dict[str, Any]] | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """补衔接边使状态可达；evidence_only 下无证据建议只记审计。"""
    if not states:
        return states, []
    repairs: List[str] = []
    entry = entry_state_id or str(states[0].get("state_id") or "")
    if not entry:
        return states, []

    for _ in range(max_repairs):
        reached = _reachable_from(states, entry)
        unreachable = [s for s in states if str(s.get("state_id") or "") not in reached]
        if not unreachable:
            break
        u = unreachable[0]
        uid = str(u.get("state_id") or "")
        u_idx = next(
            (i for i, s in enumerate(states) if str(s.get("state_id") or "") == uid),
            len(states),
        )
        u_outs = set(_targets(u))
        u_ngrams = text_ngrams(_state_blob(u))
        best_src = None
        best_score = -1.0
        for i, s in enumerate(states):
            sid = str(s.get("state_id") or "")
            if sid == uid or sid not in reached:
                continue
            outs = _targets(s)
            if not outs:
                # 空出边的是终态，不做前驱（避免抢终态语义）
                continue
            if uid in outs:
                continue
            # 禁止把「不可达节点自身的出边目标」再当作前驱（防 022→023 父→子回环）
            if sid in u_outs:
                continue
            semantic = containment(u_ngrams, text_ngrams(_state_blob(s)))
            proximity = 1.0 / (1.0 + abs(u_idx - i))
            if i >= u_idx:
                proximity *= 0.15
            # 共享出边目标（兄弟叶子汇入同一枢纽）优先，贴合 SOP 顺序子步语义
            sibling = 0.35 if (u_outs & set(outs)) else 0.0
            score = 0.40 * semantic + 0.25 * proximity + sibling
            # 「完成/确认」类目标避开「拒绝/未」前驱，避免语义对冲
            u_label = _short_label(u)
            s_label = _short_label(s)
            if any(k in u_label for k in ("完成", "确认", "登记")) and any(
                k in s_label for k in ("拒绝", "未完成", "未明确", "无回应")
            ):
                score -= 0.30
            if score > best_score:
                best_score = score
                best_src = s
        if best_src is None:
            break
        label = _short_label(u)
        condition = f"前置步骤处理完成，进入「{label}」环节"
        src_id = str(best_src.get("state_id") or "")
        edge = (src_id, uid)
        normalized_mode = str(mode or "legacy").strip().lower()
        supported = edge in (evidence_edges or set())
        should_apply = normalized_mode == "legacy" or (
            normalized_mode == "evidence_only" and supported
        )
        audit = {
            "from_state_id": src_id,
            "target_state_id": uid,
            "condition": condition,
            "score": round(best_score, 4),
            "mode": normalized_mode,
            "evidence": "source_contract" if supported else "source_contract_blocked",
            "applied": should_apply,
        }
        if audit_records is not None:
            audit_records.append(audit)
        if not should_apply:
            break
        ts = best_src.setdefault("transitions", [])
        if not isinstance(ts, list):
            ts = []
            best_src["transitions"] = ts
        # 必须写 target_state_id：step8 / dangling 清理只认此键
        ts.append({"target_state_id": uid, "condition": condition, "source": "reachability_repair"})
        repairs.append(
            f"{src_id} -> {uid}（{condition}，score={best_score:.2f}）"
        )
    return states, repairs


_CORE_SPLIT_RE = re.compile(r"[。；;\n]+")
_WS_RE = re.compile(r"[\s，,。；;：:、（）()“”\"'‘’]+")


def _payload_field(payload: Dict[str, Any]) -> str:
    if isinstance(payload.get("sop_states"), list):
        return "sop_states"
    return "main_sop_nodes"


def _any_id(state: Dict[str, Any]) -> str:
    return str(state.get("state_id") or state.get("node_id") or "").strip()


def _any_name(state: Dict[str, Any]) -> str:
    return str(state.get("state_name") or state.get("node_name") or "").strip()


def _name_core(state: Dict[str, Any]) -> str:
    raw = _NODE_NUM_PREFIX_RE.sub("", _any_name(state))
    core = _WS_RE.sub("", raw)
    return core if len(core) >= 4 else ""


def _clause_windows(sop_text: str) -> List[str]:
    clauses = [part.strip() for part in _CORE_SPLIT_RE.split(str(sop_text or "")) if part.strip()]
    windows: List[str] = []
    for idx, clause in enumerate(clauses):
        windows.append(clause)
        if idx + 1 < len(clauses):
            windows.append(f"{clause}{clauses[idx + 1]}")
    return windows


def collect_sop_pair_evidence(
    states: List[Dict[str, Any]],
    sop_text: str,
) -> Tuple[Set[Tuple[str, str]], Dict[Tuple[str, str], str]]:
    """同一 SOP 句（或相邻两句）里先后出现的节点名核，记为有出处的边。"""
    cores: Dict[str, str] = {}
    seen_core: Dict[str, List[str]] = {}
    for state in states:
        sid = _any_id(state)
        core = _name_core(state)
        if not sid or not core:
            continue
        cores[sid] = core
        seen_core.setdefault(core, []).append(sid)
    unique = {sid: core for sid, core in cores.items() if len(seen_core.get(core) or []) == 1}
    pairs: Set[Tuple[str, str]] = set()
    quotes: Dict[Tuple[str, str], str] = {}
    for window in _clause_windows(sop_text):
        compact = _WS_RE.sub("", window)
        if len(compact) < 8:
            continue
        hits: List[Tuple[int, str]] = []
        for sid, core in unique.items():
            pos = compact.find(core)
            if pos >= 0:
                hits.append((pos, sid))
        hits.sort()
        for i, (_, src) in enumerate(hits):
            for _, tgt in hits[i + 1 :]:
                if src == tgt:
                    continue
                edge = (src, tgt)
                pairs.add(edge)
                quotes.setdefault(edge, window[:80])
    return pairs, quotes


def _parent_child_edges(states: List[Dict[str, Any]]) -> Set[Tuple[str, str]]:
    ids = {_any_id(state) for state in states if _any_id(state)}
    out: Set[Tuple[str, str]] = set()
    for state in states:
        pid = str(state.get("parent_node_id") or "").strip()
        cid = _any_id(state)
        if pid and cid and pid in ids:
            out.add((pid, cid))
    return out


def repair_unreachable_after_polish(
    payload: Dict[str, Any],
    *,
    sop_text: str = "",
    evidence_edges: Set[Tuple[str, str]] | None = None,
    max_repairs: int = 8,
) -> Tuple[Dict[str, Any], List[str]]:
    """总修+L0 之后的第二轮：只 add_edge / unmark_end，不发明节点。

    前驱必须有出处：源合约、编号父子，或 SOP 同一句里先后出现的节点名。
    已被标终态的收口关卡，只有存在后续出处时才降终态再出边。
    """
    out = dict(payload or {})
    field = _payload_field(out)
    states = [dict(state) for state in (out.get(field) or []) if isinstance(state, dict)]
    if len(states) < 2:
        return out, []

    by_id = {_any_id(state): state for state in states if _any_id(state)}
    sop_pairs, quotes = collect_sop_pair_evidence(states, sop_text)
    allowed = set(evidence_edges or set()) | _parent_child_edges(states) | sop_pairs
    notes: List[str] = []
    budget = max(0, int(max_repairs or 0))

    def _as_states() -> List[Dict[str, Any]]:
        return [
            {
                "state_id": _any_id(state),
                "state_name": _any_name(state),
                "instruction": str(state.get("instruction") or ""),
                "description": str(state.get("description") or ""),
                "transitions": state.get("transitions") or [],
                "is_end_state": state.get("is_end_state"),
            }
            for state in states
        ]

    for _ in range(budget):
        entry = _any_id(states[0])
        reached = _reachable_from(_as_states(), entry)
        orphans = [state for state in states if _any_id(state) not in reached]
        if not orphans:
            break
        target = None
        tid = ""
        best_src = ""
        best_score = -1.0
        for cand in orphans:
            cid = _any_id(cand)
            for state in states:
                sid = _any_id(state)
                if not sid or sid == cid or sid not in reached:
                    continue
                edge = (sid, cid)
                if edge not in allowed:
                    continue
                if cid in _targets(state):
                    continue
                score = 1.0
                if edge in sop_pairs:
                    score += 0.4
                if edge in (evidence_edges or set()):
                    score += 0.3
                if score > best_score:
                    best_score = score
                    best_src = sid
                    target = cand
                    tid = cid
        if not target or not best_src:
            break
        source = by_id[best_src]
        if source.get("is_end_state") is True:
            source["is_end_state"] = False
            notes.append(f"unmark_end:{best_src}")
        condition = quotes.get((best_src, tid)) or f"进入「{_short_label(target)}」"
        ts = source.setdefault("transitions", [])
        if not isinstance(ts, list):
            ts = []
            source["transitions"] = ts
        ts.append(
            {
                "target_state_id": tid,
                "condition": str(condition)[:80],
                "source": "post_polish_second_repair",
            }
        )
        notes.append(f"add_edge:{best_src}->{tid}")

    out[field] = states
    return out, notes
