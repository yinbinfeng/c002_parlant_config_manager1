#!/usr/bin/env python3
"""Main SOP transition ↔ target-state narrative coherence checks and repairs."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple


_CONTINUE_CONDITION_MARKERS = (
    "同意继续",
    "愿意继续",
    "继续通话",
    "继续沟通",
    "可以继续",
    "核验通过",
    "验证通过",
    "身份确认",
    "进入下一阶段",
    "进入下一主",
    "正常推进",
    "主线推进",
    "agree to continue",
    "willing to continue",
    "proceed to the next",
    "identity verified",
    "verification passed",
)

_RETENTION_STATE_MARKERS = (
    "挽留",
    "挂断倾向",
    "挂断意图",
    "拒接",
    "停止联系",
    "降温",
    "拒呼",
    "retention",
    "hang up",
    "do not call",
)

_RETENTION_PRIMARY_MARKERS = _RETENTION_STATE_MARKERS + (
    "拒绝或挂断",
    "拒绝倾向",
    "decline intent",
)

_REJECTION_ENTRY_MARKERS = (
    "拒绝",
    "没兴趣",
    "不需要",
    "挂断",
    "不愿继续",
    "不想听",
    "忙",
    "不便通话",
    "decline",
    "not interested",
    "hang up",
    "busy",
)


def _ensure_list(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value
    return []


def _ordered_states(states: List[dict]) -> List[dict]:
    return [s for s in states if isinstance(s, dict) and str(s.get("state_id") or "").strip()]


def _state_text_blob(state: Dict[str, Any]) -> str:
    parts = [
        str(state.get("state_name") or ""),
        str(state.get("instruction") or ""),
        str(state.get("description") or ""),
        str(state.get("exit_condition") or ""),
    ]
    return " ".join(parts)


def _contains_any(text: str, markers: Tuple[str, ...]) -> bool:
    low = str(text or "").lower()
    return any(m.lower() in low for m in markers)


def drop_misrouted_entry_conditions(
    main_sop: Dict[str, Any], sop_text: str
) -> Tuple[Dict[str, Any], List[str]]:
    """Remove an entry condition accidentally attached as a transfer exit."""
    out = dict(main_sop or {})
    states = [dict(state) for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {str(state.get("state_id") or ""): state for state in states}
    source = re.sub(r"[\s，,。；;]", "", str(sop_text or ""))
    patches: List[str] = []
    for state in states:
        state_id = str(state.get("state_id") or "")
        state_name = str(state.get("state_name") or "").removesuffix("节点").strip()
        edges = [edge for edge in _ensure_list(state.get("transitions")) if isinstance(edge, dict)]
        if not state_id or not state_name or len(edges) < 3:
            continue
        has_consent_exit = any(
            re.search(r"同意|愿意|确认", str(edge.get("condition") or ""))
            and not re.search(r"不同意|未同意|拒绝", str(edge.get("condition") or ""))
            for edge in edges
        )
        has_reject_exit = any(
            re.search(r"拒绝|不同意|不需要|不愿|结束通话", str(edge.get("condition") or ""))
            for edge in edges
        )
        if not (has_consent_exit and has_reject_exit):
            continue
        retained: List[dict] = []
        for edge in edges:
            condition = str(edge.get("condition") or "")
            target_id = str(edge.get("target_state_id") or "")
            target_name = str((by_id.get(target_id) or {}).get("state_name") or "")
            source_backed = bool(condition) and re.sub(r"[\s，,。；;]", "", condition) in source
            is_entry = bool(re.search(rf"(?:进入|转入|到达){re.escape(state_name)}(?:节点)?", condition))
            is_transfer = bool(re.search(r"人工承接|人工转接|转接确认|人工服务", target_name))
            if source_backed and is_entry and is_transfer and target_id != state_id:
                patches.append(f"drop_misrouted_entry:{state_id}->{target_id}")
                continue
            retained.append(edge)
        if len(retained) != len(edges):
            state["transitions"] = retained
    out["sop_states"] = states
    return out, patches


def materialize_source_backed_work_order_condition(
    main_sop: Dict[str, Any], evidence_text: str
) -> Tuple[Dict[str, Any], List[str]]:
    """Add an explicit work-order trigger to an existing unique handoff route."""
    out = dict(main_sop or {})
    states = [dict(state) for state in _ensure_list(out.get("sop_states")) if isinstance(state, dict)]
    by_id = {str(state.get("state_id") or ""): state for state in states}
    source = re.sub(r"[\s，,。；;]", "", str(evidence_text or ""))
    patches: List[str] = []
    for state in states:
        state_id = str(state.get("state_id") or "")
        if not state_id or state.get("is_end_state") is True:
            continue
        state_text = " ".join(str(state.get(key) or "") for key in ("instruction", "node_key_info"))
        matches = list(re.finditer(r"(?P<condition>符合[^，,。；;]{1,16}条件)时创建人工工单", state_text))
        if len({match.group("condition") for match in matches}) != 1:
            continue
        condition = matches[0].group("condition")
        if re.sub(r"[\s，,。；;]", "", matches[0].group(0)) not in source:
            continue
        edges = [edge for edge in _ensure_list(state.get("transitions")) if isinstance(edge, dict)]
        work_order_targets = {
            target_id for edge in edges
            if (target_id := str(edge.get("target_state_id") or ""))
            and re.search(r"人工.{0,8}工单|工单.{0,8}人工", str((by_id.get(target_id) or {}).get("state_name") or ""))
        }
        if len(work_order_targets) != 1:
            continue
        target_id = next(iter(work_order_targets))
        if any(condition in str(edge.get("condition") or "") for edge in edges):
            continue
        state["transitions"] = [*edges, {
            "target_state_id": target_id,
            "condition": condition,
            "source": "source_work_order_condition",
            "evidence": matches[0].group(0),
        }]
        patches.append(f"add_work_order_condition:{state_id}->{target_id}")
    out["sop_states"] = states
    return out, patches


_STRONG_CONTINUE_MARKERS = (
    "同意继续",
    "愿意继续",
    "可以继续通话",
    "可以继续沟通",
    "核验通过",
    "验证通过",
    "身份确认通过",
    "进入下一阶段",
    "进入下一主",
    "正常推进",
    "主线推进",
    "agree to continue",
    "willing to continue",
    "identity verified",
    "verification passed",
)


def is_continue_themed_condition(condition: str) -> bool:
    text = str(condition or "").strip()
    if not text:
        return False
    if _contains_any(text, _REJECTION_ENTRY_MARKERS) or _contains_any(text, _RETENTION_STATE_MARKERS):
        if not _contains_any(text, _STRONG_CONTINUE_MARKERS):
            return False
    return _contains_any(text, _CONTINUE_CONDITION_MARKERS) or _contains_any(
        text, _STRONG_CONTINUE_MARKERS
    )


def is_retention_themed_state(state: Dict[str, Any]) -> bool:
    """Classify retention-only nodes by state_name/instruction (description 常提及旁路回流，不参与判定)。"""
    primary = " ".join(
        [
            str(state.get("state_name") or ""),
            str(state.get("instruction") or ""),
        ]
    )
    return _contains_any(primary, _RETENTION_PRIMARY_MARKERS)


def _derive_rejection_entry_condition(source_state: Dict[str, Any], retention_state: Dict[str, Any]) -> str:
    exit_c = str(source_state.get("exit_condition") or "").strip()
    if exit_c:
        for part in re.split(r"[，,；;]|或", exit_c):
            chunk = part.strip()
            if not chunk:
                continue
            if _contains_any(chunk, _REJECTION_ENTRY_MARKERS) or _contains_any(chunk, _RETENTION_STATE_MARKERS):
                if not _contains_any(chunk, _CONTINUE_CONDITION_MARKERS):
                    return chunk
    retention_name = str(retention_state.get("state_name") or "").strip()
    if retention_name:
        return f"客户出现拒绝、挂断或不便继续沟通情形，需进入「{retention_name[:24]}」处理"
    return "客户表达拒绝、没兴趣、挂断或不便继续沟通"


def _find_next_progress_state_id(
    states: List[dict],
    *,
    from_state_id: str,
    skip_state_ids: set[str] | None = None,
) -> str:
    skip = set(skip_state_ids or set())
    ordered = _ordered_states(states)
    ids = [str(s.get("state_id") or "").strip() for s in ordered]
    try:
        start_idx = ids.index(from_state_id)
    except ValueError:
        return ""
    for sid in ids[start_idx + 1 :]:
        if sid in skip:
            continue
        st = next((s for s in ordered if str(s.get("state_id") or "").strip() == sid), None)
        if not isinstance(st, dict):
            continue
        if st.get("is_end_state") is True:
            continue
        if is_retention_themed_state(st):
            skip.add(sid)
            continue
        return sid
    return ""


def detect_main_transition_coherence_issues(main_sop: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Detect narrative gaps: continue-themed transition → retention-themed target state.

    附带连通性检查：除首节点外存在不可达状态时一并报告（改写丢失入边的典型劣化）。
    """
    if not isinstance(main_sop, dict):
        return True, []
    states = _ordered_states(_ensure_list(main_sop.get("sop_states")))
    by_id = {str(s.get("state_id") or "").strip(): s for s in states}
    issues: List[str] = []

    state_ids = [str(s.get("state_id") or "").strip() for s in states if str(s.get("state_id") or "").strip()]
    if state_ids:
        adj: Dict[str, List[str]] = {sid: [] for sid in state_ids}
        for state in states:
            sid = str(state.get("state_id") or "").strip()
            for tr in _ensure_list(state.get("transitions")):
                if isinstance(tr, dict):
                    tgt = str(tr.get("target_state_id") or "").strip()
                    if tgt in adj and sid in adj:
                        adj[sid].append(tgt)
        reachable: set = set()
        stack = [state_ids[0]]
        while stack:
            cur = stack.pop()
            if cur in reachable:
                continue
            reachable.add(cur)
            stack.extend(n for n in adj.get(cur, []) if n not in reachable)
        for sid in sorted(set(state_ids) - reachable):
            issues.append(f"unreachable_state:{sid}")

    for state in states:
        sid = str(state.get("state_id") or "").strip()
        for tr in _ensure_list(state.get("transitions")):
            if not isinstance(tr, dict):
                continue
            cond = str(tr.get("condition") or "").strip()
            if not is_continue_themed_condition(cond):
                continue
            tgt = str(tr.get("target_state_id") or "").strip()
            nxt = by_id.get(tgt)
            if not isinstance(nxt, dict) or nxt.get("is_end_state") is True:
                continue
            if is_retention_themed_state(nxt):
                issues.append(
                    f"continue_to_retention:{sid}->{tgt}:"
                    f"{cond[:40]}→{str(nxt.get('instruction') or '')[:40]}"
                )
    return len(issues) == 0, issues


def repair_main_transition_coherence(main_sop: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """
    Reroute happy-path transitions away from retention-themed states;
    add rejection-themed branch into retention node when missing.
    """
    if not isinstance(main_sop, dict):
        return main_sop, []
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = _ordered_states(_ensure_list(out.get("sop_states")))
    if len(states) < 2:
        return out, []

    by_id = {str(s.get("state_id") or "").strip(): s for s in states}
    patches: List[str] = []

    for state in states:
        sid = str(state.get("state_id") or "").strip()
        transitions = [dict(t) for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        changed = False

        rerouted_retention_ids: set[str] = set()
        for tr in transitions:
            cond = str(tr.get("condition") or "").strip()
            tgt = str(tr.get("target_state_id") or "").strip()
            if not cond or not tgt:
                continue
            if not is_continue_themed_condition(cond):
                continue
            target = by_id.get(tgt)
            if not isinstance(target, dict) or not is_retention_themed_state(target):
                continue

            progress_id = _find_next_progress_state_id(states, from_state_id=tgt, skip_state_ids={tgt})
            if not progress_id or progress_id == tgt:
                progress_id = _find_next_progress_state_id(states, from_state_id=sid, skip_state_ids={tgt})
            if progress_id and progress_id != tgt:
                tr["target_state_id"] = progress_id
                rerouted_retention_ids.add(tgt)
                patches.append(f"reroute_happy_path:{sid}:{tgt}->{progress_id}")
                changed = True

        retention_targets = set(rerouted_retention_ids)
        retention_targets.update(
            str(t.get("target_state_id") or "").strip()
            for t in transitions
            if isinstance(t, dict)
            and is_retention_themed_state(by_id.get(str(t.get("target_state_id") or "").strip(), {}))
        )
        for retention_id in sorted(retention_targets):
            if not retention_id:
                continue
            retention_state = by_id.get(retention_id, {})
            rejection_cond = _derive_rejection_entry_condition(state, retention_state)
            has_branch = any(
                str(t.get("target_state_id") or "").strip() == retention_id
                and not is_continue_themed_condition(str(t.get("condition") or ""))
                for t in transitions
                if isinstance(t, dict)
            )
            if not has_branch:
                transitions.append(
                    {
                        "target_state_id": retention_id,
                        "condition": rejection_cond,
                    }
                )
                patches.append(f"add_retention_branch:{sid}->{retention_id}")
                changed = True

        if changed:
            state["transitions"] = transitions
            by_id[sid] = state

    out["sop_states"] = states
    return out, patches


def _patch_branch_condition(trigger: str) -> str:
    """声明触发语 → 出边 condition。取自 SOP/exit 声明原句（可溯源，非发明）。"""
    t = str(trigger or "").strip().strip(" ，,、：:；;。")
    if not t:
        return ""
    segs = [s.strip() for s in re.split(r"[，,：:；;。]", t) if s.strip()]
    if segs:
        t = segs[-1]  # 触发核心语义通常在"若/当"引导的末个分句
    t = re.sub(r"^(之后|随后|然后|若|如果|当|如|在)+", "", t).strip(" ，,、：:；;。")
    if not t:
        return ""
    if t.startswith(("客户", "用户", "系统", "坐席", "双方", "客户方")):
        return f"若{t}"
    return f"若客户{t}"


def patch_main_sop_declared_branch_edges(main_sop: Dict[str, Any], sop_text: str) -> Tuple[Dict[str, Any], List[str]]:
    """§24 D：声明分支确定性补边兜底（重写器 LLM 未修复时的最后结构防线）。

    只补"SOP 原文（C3）/exit_condition（B5）明确声明"的分支出边，condition 取自
    声明触发原句，属可溯源结构补全而非内容发明；已有等价出边时不重复补。
    返回 (patched_sop, patch_descriptions)。
    """
    if not isinstance(main_sop, dict):
        return main_sop, []
    try:
        from ..steps.step8_validation import (
            _anchor_state_map,
            _BRANCH_COND_PREFIX_RE,
            _content_bigrams,
            _EXIT_BRANCH_RE,
            _EXIT_COND_GENERIC_RE,
            _extract_procedure_text_for_fidelity,
            _extract_sop_anchor_order,
            _norm_cond_text,
            _SOP_BRANCH_TARGET_RE,
            _SOP_STAGE_ANCHOR_RE,
        )
    except Exception:
        return main_sop, []

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = _ordered_states(_ensure_list(out.get("sop_states")))
    if len(states) < 2:
        return out, []
    by_id = {str(s.get("state_id") or "").strip(): s for s in states}
    name_by_id = {
        sid: str(s.get("state_name") or "").strip() for sid, s in by_id.items()
    }
    patches: List[str] = []

    def _ensure_edge(state: Dict[str, Any], target_sid: str, trigger: str, *, require_cond_overlap: bool) -> bool:
        sid = str(state.get("state_id") or "").strip()
        if not target_sid or target_sid == sid or target_sid not in by_id:
            return False
        cond = _patch_branch_condition(trigger)
        if not cond:
            return False
        transitions = [t for t in _ensure_list(state.get("transitions")) if isinstance(t, dict)]
        to_target = [t for t in transitions if str(t.get("target_state_id") or "").strip() == target_sid]
        if to_target and not require_cond_overlap:
            return False  # B5 口径：目标已有任一出边即视为已建边
        if to_target and require_cond_overlap:
            trig_bgs = _content_bigrams(str(trigger or ""))
            if any(_content_bigrams(str(t.get("condition") or "")) & trig_bgs for t in to_target):
                return False  # C3 口径：已有 condition 语义重合的出边
        transitions.append({"target_state_id": target_sid, "condition": cond})
        state["transitions"] = transitions
        patches.append(f"add_declared_branch:{sid}->{target_sid}(`{cond[:24]}`)")
        return True

    # B5 补丁：exit_condition 声明的"X则进入Y节点"分支建边
    sid_order = {str(s.get("state_id") or "").strip(): i for i, s in enumerate(states)}

    def _resolve_target(part: str, src_sid: str) -> str:
        """目标名 → 唯一 state_id。多候选（如"人工转接"对"人工转接确认/人工转接"）时
        取状态序上最近的下游节点（不跳确认/承接类前置阶段，与 B7 口径一致）。"""
        cands = [
            osid
            for osid, oname in name_by_id.items()
            if oname and (part in oname or oname in part) and osid != src_sid
        ]
        if not cands:
            return ""
        if len(cands) == 1:
            return cands[0]
        src_i = sid_order.get(src_sid, 0)
        downstream = [c for c in cands if sid_order.get(c, 0) > src_i]
        pool = downstream or cands
        return min(pool, key=lambda c: abs(sid_order.get(c, 0) - src_i))

    for state in states:
        sid_cur = str(state.get("state_id") or "").strip()
        exit_cond = str(state.get("exit_condition") or "")
        if not exit_cond:
            continue
        for m in _EXIT_BRANCH_RE.finditer(exit_cond):
            cond_part = _norm_cond_text(_EXIT_COND_GENERIC_RE.sub("", m.group(1))).strip()
            target_key = m.group(2).replace("节点", "").strip(" ，,、：:（）()")
            if len(cond_part) < 2 or len(target_key) < 2:
                continue
            for part in re.split(r"或(?:者)?", target_key):
                part = part.strip(" ，,、：:（）()")
                if len(part) < 2:
                    continue
                resolved_sid = _resolve_target(part, sid_cur)
                if not resolved_sid:
                    continue  # 目标无法解析时不臆造（与 gate 判定口径一致）
                _ensure_edge(state, resolved_sid, m.group(1), require_cond_overlap=False)

    # C3 补丁：SOP 原文声明的"X则进入Y节点"分支建边
    proc = _extract_procedure_text_for_fidelity(str(sop_text or "")) or str(sop_text or "")
    anchors = _extract_sop_anchor_order(proc)
    a2sid = _anchor_state_map(anchors, states) if anchors else {}
    if a2sid:
        for m in _SOP_BRANCH_TARGET_RE.finditer(proc):
            tgt_name = m.group(2).replace("节点", "")
            if tgt_name not in a2sid:
                continue
            src_mention = None
            for am in _SOP_STAGE_ANCHOR_RE.finditer(proc[: m.start()]):
                src_mention = am.group(1)
            if not src_mention or src_mention not in a2sid or src_mention == tgt_name:
                continue
            cond_raw = m.group(1).split("；")[-1].split("。")[-1]
            cond_raw = _BRANCH_COND_PREFIX_RE.sub("", cond_raw.strip())
            if not _content_bigrams(cond_raw):
                continue  # 无显式触发语义（如"随后进入"），不臆造条件
            src_state = by_id.get(a2sid[src_mention])
            if not isinstance(src_state, dict):
                continue
            _ensure_edge(src_state, a2sid[tgt_name], cond_raw, require_cond_overlap=True)

    out["sop_states"] = states
    return out, patches


def reconcile_invented_numeric_params(
    main_sop: Dict[str, Any],
    sop_text: str,
    grounding_text: str = "",
) -> Tuple[Dict[str, Any], List[str]]:
    """§24 E：journey 文本中无出处的数字参数（C5 类）确定性对账。

    LLM 常把 SOP 声明参数换写成无出处的"近义杜撰"（如"1个工作日"→"24小时"）。
    对每个无出处参数：在落地语料（SOP+澄清答案）的含参句中找内容 bigram 重合最高的句子，
    重合数 ≥4 且该句恰含 1 个参数时，用该参数替换杜撰值（替换文本可溯源，非发明）；
    无可靠对应句时保留原样（交由 step8 gate 判红，不错误替换）。
    """
    if not isinstance(main_sop, dict):
        return main_sop, []
    try:
        from ..steps.step8_validation import (
            _content_bigrams,
            _extract_procedure_text_for_fidelity,
            _NUM_UNIT_RE,
        )
    except Exception:
        return main_sop, []

    proc = _extract_procedure_text_for_fidelity(str(sop_text or "")) or str(sop_text or "")
    grounded = f"{proc}\n{str(grounding_text or '')}".strip()
    if not grounded:
        return main_sop, []
    grounded_params = {(n, u) for n, u in _NUM_UNIT_RE.findall(grounded)}
    param_sents = [
        s
        for s in re.split(r"[。；;！!？?\n]+", grounded)
        if _NUM_UNIT_RE.search(s) and len(s.strip()) >= 6
    ]
    if not param_sents:
        return main_sop, []

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [s for s in (out.get("sop_states") or []) if isinstance(s, dict)]
    patches: List[str] = []

    def _substitute(text: str) -> Tuple[str, List[str]]:
        changed: List[str] = []
        local_sents = [x for x in re.split(r"[。；;！!？?\n]+", text) if x]
        for m in list(_NUM_UNIT_RE.finditer(text)):
            tup = (m.group(1), m.group(2))
            if tup in grounded_params:
                continue  # 有出处，合法
            token = m.group(0)
            local = next((s for s in local_sents if token in s), text)
            local_bgs = _content_bigrams(local)
            best_sent, best_shared = "", 0
            for sent in param_sents:
                shared = len(local_bgs & _content_bigrams(sent))
                if shared > best_shared:
                    best_sent, best_shared = sent, shared
            cand = list(_NUM_UNIT_RE.finditer(best_sent)) if best_sent else []
            if best_shared < 4 or len(cand) != 1:
                continue  # 无可靠对应句/对应句多参数，不臆换
            repl = cand[0].group(0)  # 保留语料原文形态（含"个工作日"等量词）
            if repl == token:
                continue
            text = text.replace(token, repl, 1)
            changed.append(f"{token}->{repl}")
        return text, changed

    for st in states:
        sid = str(st.get("state_id") or "")
        for field in ("instruction", "description", "exit_condition"):
            val = st.get(field)
            if isinstance(val, str) and _NUM_UNIT_RE.search(val):
                new_val, ch = _substitute(val)
                if ch:
                    st[field] = new_val
                    patches.append(f"param-reconcile:{sid}.{field}:{','.join(ch)}")
        kinfo = st.get("node_key_info")
        if isinstance(kinfo, str) and _NUM_UNIT_RE.search(kinfo):
            new_val, ch = _substitute(kinfo)
            if ch:
                st["node_key_info"] = new_val
                patches.append(f"param-reconcile:{sid}.node_key_info:{','.join(ch)}")
        elif isinstance(kinfo, list):
            new_items = []
            k_changed: List[str] = []
            for item in kinfo:
                if isinstance(item, str) and _NUM_UNIT_RE.search(item):
                    new_item, ch = _substitute(item)
                    k_changed.extend(ch)
                    new_items.append(new_item)
                else:
                    new_items.append(item)
            if k_changed:
                st["node_key_info"] = new_items
                patches.append(f"param-reconcile:{sid}.node_key_info:{','.join(k_changed)}")
        for tr in [t for t in (st.get("transitions") or []) if isinstance(t, dict)]:
            cond = tr.get("condition")
            if isinstance(cond, str) and _NUM_UNIT_RE.search(cond):
                new_cond, ch = _substitute(cond)
                if ch:
                    tr["condition"] = new_cond
                    patches.append(f"param-reconcile:{sid}.condition:{','.join(ch)}")

    out["sop_states"] = states
    return out, patches


# §24 F：删除杜撰参数时的前置词守卫——这些词后接成分缺失即成残句，禁止删
_PARAM_SCRUB_PREFIX_GUARD_RE = re.compile(r"(不少于|不超过|不超过|约|近|超过|不到|不足|至多|至少|最低|最高|满|达|仅|限额|上限|下限)$")
# 参数后可一并删除的单位后缀（"30天内"删"30天"后"内"悬空，需连后缀一起删）
_PARAM_SCRUB_SUFFIX_RE = re.compile(r"(以内|之内|内|前后|左右|以上|以下|前|后)?")


def scrub_unsourced_numeric_params(
    main_sop: Dict[str, Any],
    sop_text: str,
    grounding_text: str = "",
) -> Tuple[Dict[str, Any], List[str]]:
    """§24 F：对账失败（语料无对应参数）的杜撰数字参数，语法安全时删除。

    SOP 常用无期限禁令（"拒绝客户不再二次外呼"），LLM 易补一个杜撰期限（"30天内"）。
    删除策略：整 token（含可选单位后缀）移除后，所在句必须通过完整句/残句守卫；
    前置词为"不少于/约/超过"等需接成分词时跳过（删必残）。守卫不过则保留，
    交由 step8 gate 判红（宁红不错改）。在 §24 E（对账替换）之后运行。
    """
    if not isinstance(main_sop, dict):
        return main_sop, []
    try:
        from ..steps.step8_validation import (
            _extract_procedure_text_for_fidelity,
            _MID_FRAGMENT_RE,
            _NUM_UNIT_RE,
        )
        from .sentence_shape import looks_truncated_sentence, has_dangling_quote
    except Exception:
        return main_sop, []

    proc = _extract_procedure_text_for_fidelity(str(sop_text or "")) or str(sop_text or "")
    grounded = f"{proc}\n{str(grounding_text or '')}".strip()
    grounded_params = {(n, u) for n, u in _NUM_UNIT_RE.findall(grounded)} if grounded else set()

    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [s for s in (out.get("sop_states") or []) if isinstance(s, dict)]
    patches: List[str] = []

    def _scrub(text: str) -> Tuple[str, List[str]]:
        changed: List[str] = []
        for m in list(_NUM_UNIT_RE.finditer(text)):
            tup = (m.group(1), m.group(2))
            if tup in grounded_params:
                continue  # 有出处，合法
            prefix = text[: m.start()].rstrip()
            if _PARAM_SCRUB_PREFIX_GUARD_RE.search(prefix):
                continue  # 删除会使前置量词悬空成残句
            suffix_m = _PARAM_SCRUB_SUFFIX_RE.match(text, m.end())
            span_end = suffix_m.end() if suffix_m else m.end()
            removed = text[m.start() : span_end]
            candidate = (text[: m.start()] + text[span_end:]).strip()
            candidate = re.sub(r"[ \t]{2,}", " ", candidate)
            candidate = re.sub(r"([，,、；;。！？!?])\s*([，,、；;。！？!?])", r"\1", candidate)
            sent = ""
            for s in re.split(r"[。；;！!？?\n]+", candidate):
                if prefix[-4:] and prefix[-4:] in s:
                    sent = s
                    break
            probe = sent or candidate
            if len(probe.strip()) < 6:
                continue
            if looks_truncated_sentence(probe) or _MID_FRAGMENT_RE.search(probe) or has_dangling_quote(probe):
                continue  # 删除引入残句/碎片/悬空引号，放弃
            text = candidate
            changed.append(f"-{removed}")
        return text, changed

    for st in states:
        sid = str(st.get("state_id") or "")
        for field in ("instruction", "description"):
            val = st.get(field)
            if isinstance(val, str) and _NUM_UNIT_RE.search(val):
                new_val, ch = _scrub(val)
                if ch:
                    st[field] = new_val
                    patches.append(f"param-scrub:{sid}.{field}:{','.join(ch)}")
        kinfo = st.get("node_key_info")
        if isinstance(kinfo, str) and _NUM_UNIT_RE.search(kinfo):
            new_val, ch = _scrub(kinfo)
            if ch:
                st["node_key_info"] = new_val
                patches.append(f"param-scrub:{sid}.node_key_info:{','.join(ch)}")
        elif isinstance(kinfo, list):
            new_items = []
            k_changed: List[str] = []
            for item in kinfo:
                if isinstance(item, str) and _NUM_UNIT_RE.search(item):
                    new_item, ch = _scrub(item)
                    k_changed.extend(ch)
                    new_items.append(new_item)
                else:
                    new_items.append(item)
            if k_changed:
                st["node_key_info"] = new_items
                patches.append(f"param-scrub:{sid}.node_key_info:{','.join(k_changed)}")

    out["sop_states"] = states
    return out, patches


def validate_adjacent_backbone_semantics(nodes: List[dict]) -> Tuple[bool, List[str]]:
    """Step3 backbone: prev exit success path should not imply next node is retention-only."""
    ordered = [n for n in nodes if isinstance(n, dict)]
    issues: List[str] = []
    for idx in range(len(ordered) - 1):
        cur = ordered[idx]
        nxt = ordered[idx + 1]
        cur_id = str(cur.get("node_id") or f"node_{idx+1:03d}")
        nxt_id = str(nxt.get("node_id") or f"node_{idx+2:03d}")
        exit_c = str(cur.get("exit_condition") or "")
        if not is_continue_themed_condition(exit_c):
            continue
        nxt_blob = " ".join(
            [
                str(nxt.get("node_name") or ""),
                str(nxt.get("node_key_info") or ""),
                str(nxt.get("instruction") or ""),
            ]
        )
        if _contains_any(nxt_blob, _RETENTION_STATE_MARKERS):
            issues.append(f"backbone_continue_to_retention:{cur_id}->{nxt_id}")
    return len(issues) == 0, issues
