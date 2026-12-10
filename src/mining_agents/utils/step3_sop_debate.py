"""Step3 主 SOP 辩论：只在能被后续生成消费时才调用 LLM。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Sequence

from .context_signal_catalog import render_mining_prompt

_ALLOWED_PATCH_OPS = {
    "ensure_edge",
    "rewrite_instruction",
    "rewrite_condition",
    "mark_terminal",
}
_OFF_ALIASES = {"off", "disabled", "none", "skip", "false", "0"}
_SINGLE_ALIASES = {"single_pass", "single", "one", "on", "true", "1"}
_LEGACY_ALIASES = {"legacy_four", "legacy", "four"}


def empty_debate_payload(*, mode: str = "off", reason: str = "") -> Dict[str, Any]:
    return {
        "mode": mode,
        "reason": reason,
        "expert_view": {},
        "user_advocate_view": {},
        "compliance_view": {},
        "consensus": {},
        "input_conflicts": [],
        "must_keep": [],
        "patches": [],
        "global_constraints": [],
        "forbidden": [],
        "node_level_requirements": [],
        "llm_calls": 0,
    }


def resolve_step3_debate_run_mode(
    sys_cfg: Dict[str, Any] | None,
    *,
    inline_flow: bool,
    hierarchy: bool,
    named_flat: bool = False,
) -> str:
    cfg = (sys_cfg or {}).get("step3_sop_debate")
    if not isinstance(cfg, dict):
        cfg = {}
    if not bool(cfg.get("enabled", True)):
        return "off"
    top = _normalize_mode_token(cfg.get("mode") or "by_sop_type")
    if top in _OFF_ALIASES:
        return "off"
    if top in _LEGACY_ALIASES:
        return "legacy_four"
    if top in _SINGLE_ALIASES:
        return "single_pass"
    if inline_flow:
        return _normalize_mode_token(cfg.get("inline_flow") or "off")
    if hierarchy:
        return _normalize_mode_token(cfg.get("hierarchy") or "off")
    if named_flat:
        return _normalize_mode_token(cfg.get("named_flat") or "off")
    return _normalize_mode_token(cfg.get("flat") or "single_pass")


def should_merge_flat_debate_into_plan(
    sys_cfg: Dict[str, Any] | None,
    *,
    run_mode: str,
) -> bool:
    """Whether a single-pass flat debate should be consumed by the plan call."""

    cfg = (sys_cfg or {}).get("step3_sop_debate")
    if not isinstance(cfg, dict):
        return False
    return (
        _normalize_mode_token(run_mode) == "single_pass"
        and bool(cfg.get("merge_into_flat_plan", False))
    )


def _normalize_mode_token(raw: Any) -> str:
    if raw is False:
        return "off"
    if raw is True:
        return "single_pass"
    token = str(raw or "").strip().lower()
    if token in _OFF_ALIASES:
        return "off"
    if token in _SINGLE_ALIASES:
        return "single_pass"
    if token in _LEGACY_ALIASES:
        return "legacy_four"
    return token or "off"


def extract_rework_graph_issues(context: Dict[str, Any] | None) -> List[str]:
    ctx = context if isinstance(context, dict) else {}
    meta = ctx.get("metadata") if isinstance(ctx.get("metadata"), dict) else {}
    samples = meta.get("issue_samples") if isinstance(meta.get("issue_samples"), dict) else {}
    out: List[str] = []

    def _extend(raw: Any) -> None:
        if isinstance(raw, dict):
            for key in ("issues", "unreachable", "state_machine_issues", "connectivity"):
                _extend(raw.get(key))
            return
        if isinstance(raw, list):
            for item in raw:
                _extend(item)
            return
        text = str(raw or "").strip()
        if text:
            out.append(text)

    _extend(ctx.get("journey_rework_defects"))
    _extend(meta.get("journey_rework_defects"))
    _extend(samples.get("state_machine_issues"))
    _extend(samples.get("connectivity_issues"))
    reason = str(meta.get("rework_reason") or ctx.get("rework_reason") or "").strip()
    if reason:
        out.append(reason)
    for item in ctx.get("integration_issues") or []:
        text = str(item or "").strip()
        if text.startswith("connectivity:") or "unreachable" in text.lower() or "dead-end" in text.lower():
            out.append(text)
    seen: set[str] = set()
    uniq: List[str] = []
    for item in out:
        if item in seen:
            continue
        seen.add(item)
        uniq.append(item)
        if len(uniq) >= 24:
            break
    return uniq


def build_flat_debate_single_pass_prompt(
    *,
    business_desc: str,
    scenario_block: str,
    main_sop_markdown: str,
    planned_skeleton: str = "",
    clarification_json: str = "",
    rework_issues: Sequence[str] | None = None,
) -> str:
    planned_block = ""
    planned = str(planned_skeleton or "").strip()
    raw = str(main_sop_markdown or "").strip()
    if planned and planned != raw:
        planned_block = (
            "【Flat 规划骨架草稿（非权威；与原文冲突时按原文修正）】\n"
            f"{planned[:4000]}\n\n"
        )
    issues = [str(x).strip() for x in (rework_issues or []) if str(x).strip()]
    rework_block = ""
    if issues:
        rework_block = (
            "【上一轮校验缺陷（必须优先用 patches 修图，禁止只写进 notes）】\n"
            + json.dumps(issues, ensure_ascii=False)
            + "\n\n"
        )
    return render_mining_prompt(
        "journey/flat_debate_single_pass_prompt.txt",
        business_desc=str(business_desc or "")[:800],
        scenario_block=str(scenario_block or ""),
        rework_block=rework_block,
        main_sop_markdown=raw[:8000],
        planned_block=planned_block,
        clarification_json=str(clarification_json or "")[:3000],
    )


def normalize_flat_debate_payload(obj: Any, *, mode: str = "single_pass") -> Dict[str, Any]:
    payload = empty_debate_payload(mode=mode, reason="ok")
    src = obj if isinstance(obj, dict) else {}
    if isinstance(src.get("consensus"), dict) and not any(
        src.get(k) for k in ("patches", "must_keep", "global_constraints")
    ):
        src = {**src, **(src.get("consensus") or {})}
    payload["input_conflicts"] = _str_list(src.get("input_conflicts"))
    payload["must_keep"] = _str_list(src.get("must_keep"))
    payload["global_constraints"] = _str_list(src.get("global_constraints"))
    payload["forbidden"] = _str_list(src.get("forbidden"))
    payload["node_level_requirements"] = _str_list(src.get("node_level_requirements"))
    payload["notes"] = str(src.get("notes") or "").strip()
    patches: List[Dict[str, str]] = []
    for item in src.get("patches") or []:
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or "").strip().lower()
        if op not in _ALLOWED_PATCH_OPS:
            continue
        patch = {"op": op}
        for key in ("from", "to", "node_id", "condition", "instruction"):
            val = str(item.get(key) or "").strip()
            if val:
                patch[key] = val[:400]
        if op == "ensure_edge" and not (patch.get("from") and patch.get("to")):
            continue
        if op == "rewrite_instruction" and not (patch.get("node_id") and patch.get("instruction")):
            continue
        if op == "rewrite_condition" and not (patch.get("from") and patch.get("to") and patch.get("condition")):
            continue
        if op == "mark_terminal" and not patch.get("node_id"):
            continue
        patches.append(patch)
        if len(patches) >= 40:
            break
    payload["patches"] = patches
    payload["consensus"] = {
        "must_keep": payload["must_keep"],
        "must_change": [json.dumps(p, ensure_ascii=False) for p in patches[:20]],
        "input_conflicts": payload["input_conflicts"],
        "node_level_requirements": payload["node_level_requirements"],
        "global_constraints": payload["global_constraints"],
        "forbidden": payload["forbidden"],
    }
    payload["llm_calls"] = 1
    return payload


def build_consumed_debate_block(payload: Dict[str, Any] | None) -> str:
    data = payload if isinstance(payload, dict) else {}
    patches = data.get("patches") if isinstance(data.get("patches"), list) else []
    must_keep = _str_list(data.get("must_keep"))
    constraints = _str_list(data.get("global_constraints"))
    forbidden = _str_list(data.get("forbidden"))
    conflicts = _str_list(data.get("input_conflicts"))
    node_reqs = _str_list(data.get("node_level_requirements"))
    if not any((patches, must_keep, constraints, forbidden, conflicts, node_reqs)):
        return ""
    payload_json = json.dumps(
        {
            "patches": patches[:40],
            "must_keep": must_keep[:20],
            "forbidden": forbidden[:20],
            "global_constraints": constraints[:20],
            "input_conflicts": conflicts[:12],
            "node_level_requirements": node_reqs[:20],
        },
        ensure_ascii=False,
    )


def build_integrated_flat_plan_review_block(
    *, rework_issues: List[str] | None = None
) -> str:
    """Embed an audit-only multi-view review in the existing planner call."""

    issues = _str_list(rework_issues or [], limit=20)
    issue_block = "\n".join(f"- {item}" for item in issues) if issues else "- 无既有缺陷"
    return (
        "【同轮多视角审查（audit-only，不增加 LLM 调用）】\n"
        "在输出阶段计划前同时检查来源覆盖、互斥分支、终态和连通性。"
        "审查结果只能约束本轮计划，不得返回独立整图或额外 patches。\n"
        f"既有返工问题：\n{issue_block}\n"
    )


def normalize_merged_flat_plan_findings(obj: Any) -> Dict[str, Any]:
    """Normalize planner-embedded review findings as audit metadata only."""

    data = obj if isinstance(obj, dict) else {}
    return {
        "mode": "merged_into_flat_plan",
        "llm_calls": 0,
        "input_conflicts": _str_list(data.get("input_conflicts"), limit=12),
        "must_keep": _str_list(data.get("must_keep"), limit=20),
        "global_constraints": _str_list(data.get("global_constraints"), limit=20),
        "forbidden": _str_list(data.get("forbidden"), limit=20),
        "node_level_requirements": _str_list(
            data.get("node_level_requirements"), limit=20
        ),
        "patches": [],
    }
    return (
        "【单次辩论补丁（必须落实到 main_sop_nodes；禁止只写进 notes）】\n"
        "1) patches 必须体现在 transitions / instruction / is_end_state；\n"
        "2) forbidden 禁止生成；global_constraints 只进 semantic_routing_map.global_rule_seeds，不改拓扑；\n"
        "3) input_conflicts 以 SOP 原文为准，禁止更换业务目标。\n"
        f"{payload_json}\n\n"
    )


def _str_list(raw: Any, *, limit: int = 24) -> List[str]:
    if isinstance(raw, str):
        text = raw.strip()
        return [text] if text else []
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        out.append(text[:400])
        if len(out) >= limit:
            break
    return out
