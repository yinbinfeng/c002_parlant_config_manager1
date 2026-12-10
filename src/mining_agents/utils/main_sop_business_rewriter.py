#!/usr/bin/env python3
"""Main SOP business-readable rewriter with optional LLM pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Tuple
import json
import re

from json_repair import repair_json

from .business_text_utils import (
    GENERIC_PLACEHOLDER_INSTRUCTION_EN,
    derive_close_transition_condition,
    is_placeholder_instruction,
    resolve_main_sop_safety_state_id,
    terminal_main_state_id,
)
from .language_utils import is_english_language
from .logger import logger
from .main_child_journey_trigger_sync import preserve_child_journey_triggers_from_baseline
from .main_sop_transition_coherence import (
    detect_main_transition_coherence_issues,
    repair_main_transition_coherence,
)


_MACHINE_TOKEN_PATTERNS = [
    r"\bAND\b",
    r"\bOR\b",
    r"\bIN\s*\(",
    r"\bIS\s+NOT\s+NULL\b",
    r"=\s*(true|false)\b",
]


def _contains_machine_tokens(text: str) -> bool:
    s = str(text or "")
    return any(re.search(p, s, flags=re.IGNORECASE) for p in _MACHINE_TOKEN_PATTERNS)


def _cjk_ratio(text: str) -> float:
    s = str(text or "")
    if not s:
        return 1.0
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", s))
    letter_count = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", s))
    if letter_count <= 0:
        return 1.0
    return float(cjk_count) / float(letter_count)


def _rewriter_output_language_label(primary_language: str) -> str:
    lang = (primary_language or "zh-CN").strip()
    if is_english_language(lang):
        return (
            "English (en-US): rewrite sop_title, sop_description, every state_name, "
            "instruction, exit_condition, and transition conditions in English; no CJK"
        )
    if lang.lower().startswith("ja"):
        return "日本語"
    return "简体中文"


def _is_language_compliant(
    main_sop: Dict[str, Any],
    min_cjk_ratio: float,
    *,
    primary_language: str = "zh-CN",
) -> bool:
    texts = [
        str(main_sop.get("sop_title") or ""),
        str(main_sop.get("sop_description") or ""),
    ]
    for st in main_sop.get("sop_states", []) or []:
        if not isinstance(st, dict):
            continue
        texts.append(str(st.get("state_name") or ""))
        texts.append(str(st.get("instruction") or ""))
        texts.append(str(st.get("exit_condition") or ""))
        for tr in st.get("transitions") or []:
            if isinstance(tr, dict):
                texts.append(str(tr.get("condition") or ""))
    merged = "\n".join(t for t in texts if t.strip())
    if is_english_language(primary_language):
        return _cjk_ratio(merged) <= 0.12
    if min_cjk_ratio <= 0:
        return True
    return _cjk_ratio(merged) >= float(min_cjk_ratio)


def _ordered_main_state_ids(states: list[dict]) -> list[str]:
    return [
        str(s.get("state_id") or "").strip()
        for s in states
        if isinstance(s, dict) and str(s.get("state_id") or "").strip()
    ]


def _upsert_transition(transitions: list, target: str, condition: str) -> list:
    """Append missing transition edges only; never overwrite existing conditions."""
    if not target or not condition:
        return transitions
    for item in transitions:
        if isinstance(item, dict) and str(item.get("target_state_id") or "").strip() == target:
            return transitions
    transitions.append({"target_state_id": target, "condition": condition})
    return transitions


def _load_prompt(name: str) -> str:
    prompt_path = Path(__file__).resolve().parents[1] / "prompts" / name
    if not prompt_path.exists():
        return ""
    try:
        return prompt_path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _placeholder_instruction_text(anchor: str, *, primary_language: str) -> str:
    if is_english_language(primary_language):
        if anchor:
            return (
                f"Execute the business goals for «{anchor}» and treat explicit customer "
                "feedback as the completion signal."
            )
        return GENERIC_PLACEHOLDER_INSTRUCTION_EN
    if anchor:
        return f"按本节点「{anchor}」业务目标执行，并以用户明确反馈作为完成判定。"
    from .business_text_utils import GENERIC_PLACEHOLDER_INSTRUCTION

    return GENERIC_PLACEHOLDER_INSTRUCTION


def _generic_transition_condition(*, primary_language: str) -> str:
    if is_english_language(primary_language):
        return "When the business trigger for this transition is satisfied, proceed to the next state."
    return "当满足该流转对应的业务触发信号时进入下一节点。"


def _minimal_machine_token_fix(
    main_sop: Dict[str, Any],
    *,
    primary_language: str = "zh-CN",
) -> Dict[str, Any]:
    """G6: only fix fields that truly contain machine tokens; keep baseline text otherwise."""
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    for st in out.get("sop_states", []) or []:
        if not isinstance(st, dict):
            continue
        anchor = str(st.get("state_name") or st.get("instruction") or "")[:40].strip()
        for f in ("instruction", "exit_condition"):
            t = str(st.get(f) or "").strip()
            if _contains_machine_tokens(t):
                if anchor:
                    st[f] = _placeholder_instruction_text(anchor, primary_language=primary_language)
                elif not is_placeholder_instruction(t):
                    st[f] = t
        for tr in st.get("transitions") or []:
            if not isinstance(tr, dict):
                continue
            cond = str(tr.get("condition") or "")
            if _contains_machine_tokens(cond):
                tr["condition"] = _generic_transition_condition(primary_language=primary_language)
    return out


def _validate_shape(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    b_states = [x for x in (before.get("sop_states") or []) if isinstance(x, dict)]
    a_states = [x for x in (after.get("sop_states") or []) if isinstance(x, dict)]
    if len(b_states) != len(a_states):
        return False
    for bs, as_ in zip(b_states, a_states):
        if str(bs.get("state_id") or "") != str(as_.get("state_id") or ""):
            return False
    return True


def lock_flat_transition_targets(
    baseline_sop: Dict[str, Any],
    rewritten_sop: Dict[str, Any],
    *,
    evidence_edges: set[Tuple[str, str]] | None = None,
) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    """Flat-only: keep baseline ``target_state_id``; allow retarget only with evidence.

    Copy/condition polish from rewriter is retained. Hierarchy mode must not call this
    (hierarchy already skips rewriter + locks topology elsewhere).
    """
    if not isinstance(baseline_sop, dict) or not isinstance(rewritten_sop, dict):
        return rewritten_sop, []
    out = json.loads(json.dumps(rewritten_sop, ensure_ascii=False))
    baseline_states = {
        str(state.get("state_id") or "").strip(): state
        for state in (baseline_sop.get("sop_states") or [])
        if isinstance(state, dict) and str(state.get("state_id") or "").strip()
    }
    evidence = evidence_edges or set()
    patches: List[Dict[str, str]] = []
    for state in out.get("sop_states") or []:
        if not isinstance(state, dict):
            continue
        sid = str(state.get("state_id") or "").strip()
        base = baseline_states.get(sid)
        if not isinstance(base, dict):
            continue
        base_transitions = [
            t for t in (base.get("transitions") or []) if isinstance(t, dict)
        ]
        new_transitions = [
            t for t in (state.get("transitions") or []) if isinstance(t, dict)
        ]
        if not base_transitions:
            continue
        # Align by index when lengths match; otherwise restore baseline targets wholesale.
        restored: List[Dict[str, Any]] = []
        for idx, base_tr in enumerate(base_transitions):
            base_target = str(base_tr.get("target_state_id") or "").strip()
            if idx < len(new_transitions):
                new_tr = dict(new_transitions[idx])
                new_target = str(new_tr.get("target_state_id") or "").strip()
                allowed = (
                    bool(base_target)
                    and bool(new_target)
                    and (sid, new_target) in evidence
                    and new_target != base_target
                )
                if new_target != base_target and not allowed:
                    if base_target:
                        new_tr["target_state_id"] = base_target
                        patches.append(
                            {
                                "state_id": sid,
                                "from": new_target,
                                "to": base_target,
                                "reason": "flat_no_evidence_retarget",
                            }
                        )
                # Keep rewriter condition / other fields when index-aligned.
                if "condition" not in new_tr and base_tr.get("condition"):
                    new_tr["condition"] = base_tr.get("condition")
                restored.append(new_tr)
            else:
                restored.append(dict(base_tr))
        # Drop extra rewriter edges that invent new targets without evidence.
        if len(new_transitions) > len(base_transitions):
            for extra in new_transitions[len(base_transitions) :]:
                extra_target = str(extra.get("target_state_id") or "").strip()
                if (sid, extra_target) in evidence:
                    restored.append(dict(extra))
                else:
                    patches.append(
                        {
                            "state_id": sid,
                            "from": extra_target,
                            "to": "",
                            "reason": "flat_drop_unevidenced_edge",
                        }
                    )
        state["transitions"] = restored
    return out, patches


def _enforce_main_sop_policies(
    main_sop: Dict[str, Any],
    baseline_sop: Dict[str, Any] | None = None,
    preserve_state_name: bool = True,
    *,
    primary_language: str = "zh-CN",
) -> Dict[str, Any]:
    """Apply non-negotiable structural policies for main sop (no generic instruction replacement)."""
    out = json.loads(json.dumps(main_sop, ensure_ascii=False))
    states = [x for x in (out.get("sop_states") or []) if isinstance(x, dict)]
    state_ids = _ordered_main_state_ids(states)
    terminal_state_id = terminal_main_state_id(states)
    safety_state_id = resolve_main_sop_safety_state_id(states)
    state_map = {str(s.get("state_id") or ""): s for s in states}
    baseline_map = {}
    if isinstance(baseline_sop, dict):
        baseline_states = [x for x in (baseline_sop.get("sop_states") or []) if isinstance(x, dict)]
        baseline_map = {str(s.get("state_id") or ""): s for s in baseline_states}

    if preserve_state_name and baseline_map:
        for sid, st in state_map.items():
            base = baseline_map.get(sid)
            if not isinstance(base, dict):
                continue
            base_name = str(base.get("state_name") or "").strip()
            if base_name:
                st["state_name"] = base_name

    first_state_id = state_ids[0] if state_ids else ""
    for sid in {first_state_id, terminal_state_id}:
        if not sid:
            continue
        st = state_map.get(sid)
        if not st:
            continue
        st["child_journeys"] = [
            j
            for j in (st.get("child_journeys") or [])
            if str(j.get("journey_type") or "").lower() != "edge"
        ]

    terminal = state_map.get(terminal_state_id)
    if terminal:
        terminal["is_end_state"] = True
        terminal["transitions"] = []
        terminal["child_journeys"] = []
    for sid, st in state_map.items():
        if sid != terminal_state_id and st.get("is_end_state") is True:
            st.pop("is_end_state", None)

    if not state_ids:
        return out

    safety_state_id = safety_state_id or terminal_state_id
    for idx, sid in enumerate(state_ids):
        if sid == terminal_state_id:
            continue
        st = state_map.get(sid)
        if not st:
            continue
        transitions = [t for t in (st.get("transitions") or []) if isinstance(t, dict)]
        # P0：已有规划出边时不改拓扑；无出边时收口终态/安全，禁止顺序下一节点/跳边。
        has_planned = bool(transitions)
        existing_targets = {str(t.get("target_state_id") or "").strip() for t in transitions}

        if not has_planned and safety_state_id and safety_state_id != sid:
            close_cond = derive_close_transition_condition(
                st, primary_language=primary_language
            )
            transitions = _upsert_transition(transitions, safety_state_id, close_cond)
            existing_targets.add(safety_state_id)

        # §29：已有规划出边时不再叠加「安全收尾」模板边（避免冲淡业务 condition）

        st["transitions"] = transitions
        st.pop("is_end_state", None)

    return out


def _rewriter_sop_fidelity_issues(
    sop: Dict[str, Any],
    sop_text: str,
    grounding_text: str = "",
    semantic_map: "Dict[str, Any] | None" = None,
) -> List[str]:
    """复用 step8 保真检查，只取图结构类问题（B5/B6/B7/B8/C3）作为重写器重试反馈。

    Rewriter 是当前唯一实际规划业务出边的 LLM 环节（会改 condition 也会改 target），
    因此把 SOP 声明分支完整性校验放进重试循环，让 LLM 带缺陷反馈修正出边。
    grounding_text：澄清答案扩展对照语料（反虚构方向，§24 A1）。
    """
    if not str(sop_text or "").strip():
        return []
    try:
        from ..steps.step8_validation import (
            _check_sop_fidelity,
            _extract_procedure_text_for_fidelity,
        )
    except Exception:
        return []
    proc = _extract_procedure_text_for_fidelity(str(sop_text))
    if not proc:
        proc = str(sop_text)
    issues = _check_sop_fidelity(sop, proc, grounding_text)
    structural_tokens = (
        "exit-condition branch",
        "doubt-condition",
        "reject-condition",
        "skips SOP-declared mandatory stage",
        "SOP-declared branch",
        "nurture semantics invented",
        "instruction too short",
        "instruction truncated",
        "instruction empty",
        "meta/source annotation",
        "mid-sentence fragment",
    )
    out = [i for i in issues if any(tok in i for tok in structural_tokens)]
    # 僵尸节点（节点自述取消）是规划层结构问题（应删节点改接），重写器只改文本修不了，
    # 不进本环避免不可赢死锁；由 step3 P3 守卫重试 + step8 gate 红灯拦截
    out = [i for i in out if "meta/zombie" not in i]
    # key_info 不归重写器改写职责（生成侧 step3/backfill 产物），纳入反馈环会形成不可赢重试死锁；
    # 该项仍保留为 step8 gate 校验（正确红灯），由 step8 终审拦截。
    out = [i for i in out if "in state key_info" not in i]
    try:
        from ..steps.step8_validation import _check_sop_coverage

        cov = _check_sop_coverage(sop, proc, grounding_text)
        # 纳入 LLM 可修文本收敛的类别：编造数字参数（删/改 description/instruction 中编造值）、
        # 品牌词丢失、SOP 信息项未体现（多为同义换写近失——把 SOP 原词纳入 instruction/key_info 即可收敛；
        # 重写环已复活（§24.9 行序修复），修不动时 keep_input 回退，最多多耗 2 次重试，不致不可赢死锁）
        out.extend(i for i in cov if i.startswith(("coverage-brand", "coverage-param", "coverage-item")))
    except Exception:
        pass
    # §24 B3：instruction_points 完备性——重写器可修（补写 instruction），纳入反馈环
    if semantic_map:
        try:
            from ..steps.step8_validation import _check_instruction_points_coverage

            out.extend(_check_instruction_points_coverage(sop, semantic_map))
        except Exception:
            pass
    # §24 H：状态机结构类问题纳入反馈环——重写器可改节点名/改接 target
    # （"结束类节点有指向业务态出边"多由命名歧义（如"预约确认与结束"实为确认节点）
    #   或顺序链误接导致，LLM 带反馈可重命名或改接终态）
    try:
        from ..steps.step8_validation import _check_journey_state_machine

        sm_tokens = (
            "end-like state has outgoing edge",
            "unreachable states",
            "dead-end state",
            "generic fallback transition condition",
        )
        out.extend(
            i for i in _check_journey_state_machine(sop) if any(tok in i for tok in sm_tokens)
        )
    except Exception:
        pass
    return out


async def rewrite_main_sop_business_readable(
    *,
    main_sop: Dict[str, Any],
    orchestrator: Any,
    business_desc: str,
    business_scenario: str,
    primary_language: str = "zh-CN",
    max_retry: int = 2,
    preserve_state_name: bool = True,
    min_cjk_ratio: float = 0.6,
    min_cjk_ratio_enforce: str = "observe",
    on_failure: str = "keep_input",
    sop_text: str = "",
    grounding_text: str = "",
    semantic_map: "Dict[str, Any] | None" = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Rewrite main sop text fields; on failure keep input semantics (G4)."""
    if not isinstance(main_sop, dict):
        return main_sop, {"rewrite_mode": "none", "retries": 0, "errors": ["invalid_main_sop"]}

    baseline = json.loads(json.dumps(main_sop, ensure_ascii=False))

    def _finalize_sop(sop: Dict[str, Any]) -> Dict[str, Any]:
        repaired, _ = repair_main_transition_coherence(sop)
        return _enforce_main_sop_policies(
            _minimal_machine_token_fix(repaired, primary_language=primary_language),
            baseline_sop=baseline,
            preserve_state_name=preserve_state_name,
            primary_language=primary_language,
        )

    def _keep_input_meta(errors: list[str], retries: int) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        fixed = _finalize_sop(baseline)
        return fixed, {
            "rewrite_mode": "keep_input",
            "retries": retries,
            "errors": errors,
        }

    system_prompt = _load_prompt("main_sop_rewriter_system_prompt.txt")
    user_prompt_tpl = _load_prompt("main_sop_rewriter_user_prompt.txt")

    if not system_prompt or not user_prompt_tpl:
        logger.warning("Main SOP rewriter prompts missing; keeping input unchanged")
        return _keep_input_meta(["prompt_missing"], 0)

    errors: list[str] = []
    candidate = json.loads(json.dumps(baseline, ensure_ascii=False))
    last_err = ""
    for attempt in range(max_retry + 1):
        try:
            await orchestrator.initialize_agent(agent_type="CoordinatorAgent", agent_name="MainSOPBusinessRewriter")
            agent = orchestrator.agents.get("MainSOPBusinessRewriter")
            if agent is None:
                raise RuntimeError("failed to init MainSOPBusinessRewriter agent")

            error_block = ""
            if errors:
                error_block = "\n\n校验错误（请仅修复这些问题，不改其他结构）:\n- " + "\n- ".join(errors)

            user_prompt = (
                user_prompt_tpl.replace("{business_desc}", str(business_desc or ""))
                .replace("{business_scenario}", str(business_scenario or ""))
                .replace("{output_language}", _rewriter_output_language_label(primary_language))
                .replace("{main_sop_json}", json.dumps(candidate, ensure_ascii=False, indent=2))
                + error_block
            )

            response = await agent.call_llm(
                f"{system_prompt}\n\n{user_prompt}",
                context={"task": "rewrite_main_sop_business_readable"},
            )
            parsed = repair_json(str(response or ""), return_objects=True)
            if not isinstance(parsed, dict):
                raise ValueError("rewriter output is not json object")
            if not _validate_shape(candidate, parsed):
                raise ValueError("rewriter changed protected structure")

            coherent_ok, coherence_issues = detect_main_transition_coherence_issues(parsed)
            if not coherent_ok:
                raise ValueError(
                    "narrative_coherence_failed: " + "; ".join(coherence_issues[:5])
                )

            sop_fidelity_issues = _rewriter_sop_fidelity_issues(
                parsed, sop_text, grounding_text, semantic_map
            )
            if sop_fidelity_issues:
                raise ValueError(
                    "sop_fidelity_failed: " + "; ".join(sop_fidelity_issues[:5])
                )

            parsed = _enforce_main_sop_policies(
                parsed,
                baseline_sop=candidate,
                preserve_state_name=preserve_state_name,
                primary_language=primary_language,
            )
            parsed = preserve_child_journey_triggers_from_baseline(
                baseline=baseline,
                candidate=parsed,
            )
            meta: Dict[str, Any] = {"rewrite_mode": "llm", "retries": attempt, "errors": []}
            if not _is_language_compliant(
                parsed,
                min_cjk_ratio=min_cjk_ratio,
                primary_language=primary_language,
            ):
                msg = (
                    "language_guard_failed: english_required"
                    if is_english_language(primary_language)
                    else f"language_guard_failed: cjk_ratio<{min_cjk_ratio}"
                )
                if str(min_cjk_ratio_enforce).lower() == "observe":
                    meta["language_warning"] = msg
                    return _finalize_sop(parsed), meta
                raise ValueError(msg)
            return _finalize_sop(parsed), meta
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            logger.warning(f"Main SOP rewriter attempt {attempt + 1} failed: {last_err}")
            errors = [last_err]

    if str(on_failure).lower() in {"keep_input", "keep", "preserve"}:
        return _keep_input_meta(errors or [last_err], max_retry + 1)

    return _keep_input_meta(errors or [last_err], max_retry + 1)
