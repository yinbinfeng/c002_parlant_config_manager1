"""Step3–6 合规门控：默认 warn_only，不中断 question-confirm（仅记录 compliance_warnings）。"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from loguru import logger

_VALID_MODES = frozenset({"fail_closed", "warn_only"})
_DEFAULT_MODE = "warn_only"


def sys_cfg_from_context(
    context: Optional[Dict[str, Any]],
    orchestrator: Any = None,
) -> Dict[str, Any]:
    raw_ctx = (context or {}).get("config") or {}
    raw_orch = getattr(orchestrator, "config", {}) or {}
    return (
        (raw_ctx.get("system_config") if isinstance(raw_ctx, dict) else {})
        or (raw_ctx if isinstance(raw_ctx, dict) else {})
        or (raw_orch.get("system_config") if isinstance(raw_orch, dict) else {})
        or (raw_orch if isinstance(raw_orch, dict) else {})
        or {}
    )


def resolve_compliance_gate_mode(sys_cfg: Optional[Dict[str, Any]] = None) -> str:
    """默认 warn_only，避免线上合规门控导致 HTTP 500。仅显式配置 fail_closed 或环境变量才中断。"""
    env_mode = str(os.environ.get("PARLANT_COMPLIANCE_GATE_MODE") or "").strip().lower()
    if env_mode in _VALID_MODES:
        return env_mode
    block = (sys_cfg or {}).get("compliance_gate") or {}
    if not isinstance(block, dict):
        block = {}
    mode = str(block.get("mode") or _DEFAULT_MODE).strip().lower()
    return mode if mode in _VALID_MODES else _DEFAULT_MODE


def compliance_issues_preview(
    compliance_res: Optional[Dict[str, Any]],
    *,
    limit: int = 8,
) -> List[str]:
    if not isinstance(compliance_res, dict):
        return []
    report = compliance_res.get("compliance_report") or {}
    issues = report.get("issues") if isinstance(report, dict) else []
    if not isinstance(issues, list):
        return []
    return [str(x) for x in issues[:limit]]


def enforce_compliance_gate(
    compliance_res: Optional[Dict[str, Any]],
    *,
    stage: str,
    sys_cfg: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> None:
    """passed=False 时：fail_closed 抛错；warn_only 写入 context.compliance_warnings 并继续。"""
    if not isinstance(compliance_res, dict) or compliance_res.get("passed") is not False:
        return
    issues = compliance_issues_preview(compliance_res)
    summary = f"{stage} compliance check failed: {issues[:5]}"
    if resolve_compliance_gate_mode(sys_cfg) == "warn_only":
        logger.warning("[compliance_gate warn_only] {}", summary)
        if context is not None:
            bucket = context.setdefault("compliance_warnings", [])
            if isinstance(bucket, list):
                bucket.append({"stage": stage, "issues": issues})
        return
    raise ValueError(summary)
