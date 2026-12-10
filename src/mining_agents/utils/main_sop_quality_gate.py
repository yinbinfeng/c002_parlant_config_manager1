#!/usr/bin/env python3
"""Main SOP quality gate checks."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

from .main_sop_transition_coherence import detect_main_transition_coherence_issues


_MAIN_STATE_ALLOWED_KEYS = frozenset(
    {
        "state_id",
        "state_name",
        "state_type",
        "instruction",
        "chat_state",
        "tool_instruction",
        "tool_state",
        "exit_condition",
        "node_key_info",
        "description",
        "exit_condition_examples",
        "transitions",
        "child_journeys",
        "is_end_state",
        "tools",
        "tool_ids",
        "guidelines",
        "bind_guideline_ids",
        "canned_responses",
        "variables",
        "retrievers",
        "composition_mode",
        "labels",
        "priority",
        "variable_updates_on_enter",
        "variable_updates_on_exit",
        "metadata",
        # Inline-flow execution graphs also carry a display-tree projection.
        # These fields are validated by the source contract after assembly.
        "parent_node_id",
        "level",
        "section_path",
        "hierarchy_kind",
    }
)

# LLM 偶发错键：含 exit 且非标准字段名
_EXIT_FIELD_TYPOS = re.compile(r"^exit", re.IGNORECASE)
_SEMANTIC_END_STATE_RE = re.compile(
    r"(结束|终止|挂机|收尾|closing|wrap[\s_-]?up|(?:^|[_-])(?:end|terminal)(?:$|[_-]))",
    re.IGNORECASE,
)
_GENERIC_EXIT_CONDITION_RE = re.compile(
    r"(?:用户已明确确认本步处理完成.*(?:满足|进入).*下一|"
    r"完成当前节点目标并满足进入下一节点的条件|"
    r"complete\s+(?:the\s+)?current\s+(?:state|step).*(?:next|proceed))",
    re.IGNORECASE,
)


def _is_semantic_end_state(state: Dict[str, Any]) -> bool:
    if not isinstance(state, dict):
        return False
    if state.get("is_end_state") is True:
        return True
    if state.get("transitions") or []:
        return False
    marker = f"{state.get('state_id') or ''} {state.get('state_name') or ''}"
    return bool(_SEMANTIC_END_STATE_RE.search(marker))


def _is_exit_condition_typo_key(key: str) -> bool:
    k = str(key or "").strip()
    return bool(k) and k != "exit_condition" and bool(_EXIT_FIELD_TYPOS.match(k))


def _remove_unmatched_curly_quotes(text: Any) -> str:
    """Remove only orphan quote marks while preserving every paired source quote."""
    value = str(text or "")
    for left, right in (("‘", "’"), ("“", "”"), ("「", "」"), ("『", "』")):
        opens: List[int] = []
        drops: set[int] = set()
        for index, char in enumerate(value):
            if char == left:
                opens.append(index)
            elif char == right:
                if opens:
                    opens.pop()
                else:
                    drops.add(index)
        drops.update(opens)
        if drops:
            value = "".join(char for index, char in enumerate(value) if index not in drops)
    return value


def sanitize_main_sop_state_fields(
    main_sop: Dict[str, Any],
    *,
    primary_language: str = "",
) -> Tuple[Dict[str, Any], List[str]]:
    """Normalize main sop_states keys (e.g. exit_condition typos) before quality gate."""
    from .business_text_utils import (
        NODE_DISPLAY_NAME_MAX_LEN,
        ScopedDisplayNameUniquifier,
        apply_short_node_names_preserving_semantics,
    )

    if not isinstance(main_sop, dict):
        return main_sop, []
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    patches: List[str] = []
    for st in out.get("sop_states") or []:
        if not isinstance(st, dict):
            continue
        sid = str(st.get("state_id") or "").strip()
        for key in list(st.keys()):
            if key in _MAIN_STATE_ALLOWED_KEYS:
                continue
            if _is_exit_condition_typo_key(key):
                val = str(st.pop(key) or "").strip()
                if val and not str(st.get("exit_condition") or "").strip():
                    st["exit_condition"] = val
                    patches.append(f"fix_exit_typo_key:{sid}:{key}->exit_condition")
                else:
                    patches.append(f"drop_exit_typo_key:{sid}:{key}")
            else:
                patches.append(f"drop_unknown_state_key:{sid}:{key}")
                st.pop(key, None)
        for field in (
            "instruction",
            "chat_state",
            "tool_instruction",
            "node_key_info",
            "description",
            "exit_condition",
        ):
            raw = st.get(field)
            if not isinstance(raw, str) or not raw:
                continue
            cleaned = _remove_unmatched_curly_quotes(raw)
            if cleaned != raw:
                st[field] = cleaned
                patches.append(f"remove_orphan_quote:{sid}:{field}")
        for transition in st.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            raw_condition = transition.get("condition")
            if not isinstance(raw_condition, str) or not raw_condition:
                continue
            clean_condition = _remove_unmatched_curly_quotes(raw_condition)
            if clean_condition != raw_condition:
                transition["condition"] = clean_condition
                patches.append(f"remove_orphan_quote:{sid}:transition_condition")

    states = [s for s in (out.get("sop_states") or []) if isinstance(s, dict)]
    name_by_id = {
        str(item.get("state_id") or "").strip(): str(item.get("state_name") or "").strip()
        for item in states
        if str(item.get("state_id") or "").strip()
    }
    for st in states:
        sid = str(st.get("state_id") or "").strip()
        for transition in st.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            raw_cond = str(transition.get("condition") or "").strip()
            if raw_cond and not re.match(
                r'^[\s「」『』“”"\'`.,，。;:：；、\-—()（）【】\[\]]*$',
                raw_cond,
            ):
                continue
            tid = str(transition.get("target_state_id") or "").strip()
            tname = name_by_id.get(tid) or tid or "下一节点"
            lang = str(primary_language or "").strip().lower()
            if lang.startswith("en"):
                label = tname if tname != "下一节点" else "the next state"
                transition["condition"] = f"The routing signal to enter {label} is satisfied."
            else:
                transition["condition"] = f"进入「{tname}」"
            patches.append(f"fill_empty_transition:{sid}->{tid}")

    states = [s for s in (out.get("sop_states") or []) if isinstance(s, dict)]
    before = {str(s.get("state_id") or ""): str(s.get("state_name") or "") for s in states}
    shortened = apply_short_node_names_preserving_semantics(
        states, max_len=NODE_DISPLAY_NAME_MAX_LEN, name_key="state_name"
    )
    uniquifier = ScopedDisplayNameUniquifier(
        max_len=NODE_DISPLAY_NAME_MAX_LEN,
        name_key="state_name",
        id_key="state_id",
    )
    shortened, unique_patches = uniquifier.uniquify(shortened)
    out["sop_states"] = shortened
    for st in shortened:
        sid = str(st.get("state_id") or "").strip()
        old = before.get(sid, "")
        new = str(st.get("state_name") or "")
        if old and new and old != new:
            patches.append(f"shorten_state_name:{sid}:{len(old)}->{len(new)}")
    patches.extend(unique_patches)
    return out, patches


_MACHINE_TOKEN_PATTERNS = [
    r"\bAND\b",
    r"\bOR\b",
    r"\bIN\s*\(",
    r"\bIS\s+NOT\s+NULL\b",
    r"=\s*(true|false)\b",
]


def _contains_machine_tokens(text: str) -> bool:
    s = str(text or "")
    # Only flag uppercase AND/OR (SQL-style); natural English "and"/"or" must not fail en-US SOP text.
    if re.search(r"\bAND\b", s) or re.search(r"\bOR\b", s):
        return True
    for pattern in _MACHINE_TOKEN_PATTERNS[2:]:
        if re.search(pattern, s, flags=re.IGNORECASE):
            return True
    return False


NODE003_ESCALATION_CONDITION = (
    "出现异常、争议或需转人工处理，可跳过常规后续主节点直达确认与升级节点"
)
NODE003_ESCALATION_CONDITION_EN = (
    "An exception, dispute, or handoff is required; skip remaining main nodes and route to closure."
)


def escalation_condition_for_language(primary_language: str) -> str:
    from .language_utils import is_english_language

    if is_english_language(primary_language):
        return NODE003_ESCALATION_CONDITION_EN
    return NODE003_ESCALATION_CONDITION


def ensure_pre_terminal_safety_transition(
    main_sop: Dict[str, Any],
    *,
    primary_language: str = "zh-CN",
) -> Tuple[Dict[str, Any], bool]:
    """Legacy linear-flow fallback; never inject position-based edges into branched endings."""
    if not isinstance(main_sop, dict):
        return main_sop, False
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [s for s in (out.get("sop_states") or []) if isinstance(s, dict)]
    state_ids = [str(s.get("state_id") or "").strip() for s in states if str(s.get("state_id") or "").strip()]
    if len(state_ids) < 3:
        return out, False
    state_by_id = {str(s.get("state_id") or "").strip(): s for s in states}
    semantic_end_ids = {
        str(s.get("state_id") or "").strip() for s in states if _is_semantic_end_state(s)
    }
    if len(semantic_end_ids) > 1:
        return out, False
    terminal_id = state_ids[-1]
    pre_terminal_id = state_ids[-3]
    st = state_by_id.get(pre_terminal_id)
    if not st or _is_semantic_end_state(st):
        return out, False
    transitions = [dict(t) for t in (st.get("transitions") or []) if isinstance(t, dict)]
    targets = {str(t.get("target_state_id") or "").strip() for t in transitions}
    if terminal_id in targets:
        return out, False
    skipped_id = state_ids[-2]
    skipped = state_by_id.get(skipped_id) or {}
    skipped_name = str(skipped.get("state_name") or skipped.get("node_name") or "")
    if skipped_id in targets:
        return out, False
    if re.search(r"(转接|确认|核验|核实|承接|人工|升级)", skipped_name):
        return out, False
    transitions.append(
        {
            "target_state_id": terminal_id,
            "condition": escalation_condition_for_language(primary_language),
        }
    )
    st["transitions"] = transitions
    for idx, s in enumerate(out.get("sop_states") or []):
        if isinstance(s, dict) and str(s.get("state_id") or "").strip() == pre_terminal_id:
            out["sop_states"][idx] = st
            break
    return out, True


# 向后兼容别名（旧测试 / 调用方可平滑迁移）
ensure_node003_to_node005_transition = ensure_pre_terminal_safety_transition


def validate_main_sop_quality(main_sop: Dict[str, Any], threshold: int = 85) -> Dict[str, Any]:
    """Deterministic quality validation for main sop readability + structure."""
    issues: List[Dict[str, Any]] = []
    score = 100

    states = [x for x in (main_sop.get("sop_states") or []) if isinstance(x, dict)]
    state_map = {str(x.get("state_id") or ""): x for x in states}
    state_ids = [str(x.get("state_id") or "") for x in states if str(x.get("state_id") or "")]
    first_state_id = state_ids[0] if state_ids else ""
    semantic_terminal_ids = {
        str(state.get("state_id") or "")
        for state in states
        if str(state.get("state_id") or "") and _is_semantic_end_state(state)
    }

    def add_issue(rule_id: str, severity: str, message: str, state_id: str = "", deduct: int = 0) -> None:
        nonlocal score
        issues.append(
            {
                "rule_id": rule_id,
                "severity": severity,
                "state_id": state_id,
                "message": message,
            }
        )
        score -= max(0, int(deduct))

    # R1: 首节点必须存在（动态推导，不再硬编码 node_001~005）
    if not first_state_id:
        add_issue("S001_required_nodes", "error", "sop_states 为空，缺少主节点", "", deduct=15)

    # R2: 首尾节点禁止 edge child journey
    for sid in ({first_state_id} | semantic_terminal_ids):
        if not sid:
            continue
        st = state_map.get(sid, {})
        for j in st.get("child_journeys") or []:
            if str(j.get("journey_type") or "").lower() == "edge":
                add_issue("S002_no_edge_on_first_last", "error", f"{sid} 首尾主节点禁止 edge child journey", sid, deduct=12)
                break

    # R3: 兼容旧线性包，但按终态语义/可达性判断，禁止按数组位置强制直连。
    if len(state_ids) >= 3:
        second_to_last_id = state_ids[-2]
        st_second_last = state_map.get(second_to_last_id, {})
        explicit_terminal_ids = {
            str(st.get("state_id") or "") for st in states if st.get("is_end_state") is True
        }
        if not _is_semantic_end_state(st_second_last):
            adjacency = {
                str(st.get("state_id") or ""): {
                    str(t.get("target_state_id") or "")
                    for t in (st.get("transitions") or [])
                    if isinstance(t, dict) and str(t.get("target_state_id") or "")
                }
                for st in states
            }
            seen: set[str] = set()
            stack = [second_to_last_id]
            while stack:
                current = stack.pop()
                if current in seen:
                    continue
                seen.add(current)
                stack.extend(adjacency.get(current, set()) - seen)
            if not (seen & explicit_terminal_ids):
                add_issue(
                    "S003_pre_terminal_transition",
                    "error",
                    f"{second_to_last_id} 必须可流转到任一终止节点",
                    second_to_last_id,
                    deduct=18,
                )

    # R4: validate actual terminal states. State array order is not execution order;
    # graph completion may append a retry state after one or more terminal states.
    for state in states:
        state_id = str(state.get("state_id") or "")
        semantic_terminal = bool(_SEMANTIC_END_STATE_RE.search(
            f"{state_id} {state.get('state_name') or ''}"
        ))
        explicit_terminal = state.get("is_end_state") is True
        has_transitions = bool(state.get("transitions") or [])
        if semantic_terminal and not explicit_terminal and not has_transitions:
            add_issue(
                "S004_terminal_end_state",
                "error",
                f"{state_id} 必须为 is_end_state=true",
                state_id,
                deduct=8,
            )
        if explicit_terminal and (state.get("transitions") or []) != []:
            add_issue(
                "S005_terminal_no_transitions",
                "error",
                f"{state_id} transitions 必须为空",
                state_id,
                deduct=8,
            )

    # R5: readability token checks
    for st in states:
        sid = str(st.get("state_id") or "")
        for field in ("instruction", "exit_condition"):
            if _contains_machine_tokens(str(st.get(field) or "")):
                add_issue("S006_machine_tokens_forbidden", "error", f"{field} 含机器条件表达式", sid, deduct=7)
        for tr in st.get("transitions") or []:
            if isinstance(tr, dict) and _contains_machine_tokens(str(tr.get("condition") or "")):
                add_issue("S006_machine_tokens_forbidden", "error", "transition condition 含机器条件表达式", sid, deduct=7)

    # R6: unknown state keys (post-sanitize should be empty)
    for st in states:
        sid = str(st.get("state_id") or "")
        unknown = [k for k in st if k not in _MAIN_STATE_ALLOWED_KEYS]
        if unknown:
            add_issue(
                "S007_unknown_state_keys",
                "error",
                f"主节点含非法字段: {', '.join(unknown)}",
                sid,
                deduct=10,
            )

    # R9: duplicate display names make runtime routing and human review ambiguous.
    names: Dict[str, List[str]] = {}
    for st in states:
        raw_name = str(st.get("state_name") or "").strip()
        normalized = re.sub(r"[\s，,。；;：:（）()\[\]{}]+", "", raw_name).lower()
        if normalized:
            names.setdefault(normalized, []).append(str(st.get("state_id") or ""))
    for duplicate_ids in names.values():
        if len(duplicate_ids) < 2:
            continue
        add_issue(
            "S011_duplicate_state_name",
            "error",
            f"存在归一化后同名 state: {', '.join(duplicate_ids)}",
            duplicate_ids[0],
            deduct=10,
        )

    # R10: an exit condition must be observable, not a generic completion template.
    for st in states:
        sid = str(st.get("state_id") or "")
        exit_condition = str(st.get("exit_condition") or "").strip()
        if exit_condition and _GENERIC_EXIT_CONDITION_RE.search(exit_condition):
            add_issue(
                "S012_generic_exit_condition",
                "error",
                "exit_condition 是不可观测的通用完成模板",
                sid,
                deduct=8,
            )

    # R7: non-terminal states must have exit_condition
    for st in states:
        sid = str(st.get("state_id") or "")
        if st.get("is_end_state") is True:
            continue
        if not str(st.get("exit_condition") or "").strip():
            add_issue("S008_missing_exit_condition", "error", "非结束态缺少 exit_condition", sid, deduct=12)

    # R8: 所有 target_state_id 必须指向真实存在的 state_id
    state_set = set(state_ids)
    for st in states:
        sid = str(st.get("state_id") or "")
        for tr in st.get("transitions") or []:
            if isinstance(tr, dict):
                tid = str(tr.get("target_state_id") or "").strip()
                if tid and tid not in state_set:
                    add_issue(
                        "S009_dangling_transition",
                        "error",
                        f"{sid} 的 transition 指向不存在的 state: {tid}",
                        sid,
                        deduct=20,
                    )

    coherent_ok, coherence_issues = detect_main_transition_coherence_issues(main_sop)
    if not coherent_ok:
        for gap in coherence_issues[:8]:
            add_issue(
                "S010_transition_instruction_coherence",
                "warning",
                f"流转条件与目标态职责不衔接: {gap}",
                deduct=4,
            )

    score = max(0, score)
    passed = (score >= int(threshold)) and all(i["severity"] != "error" for i in issues)
    return {"passed": passed, "score": score, "threshold": int(threshold), "issues": issues}
