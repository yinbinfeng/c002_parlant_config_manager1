"""Pipeline step enable/disable policy (system_config.pipeline_steps)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from ..utils.file_utils import write_json
from ..utils.logger import logger

_STEP_KEYS = {
    4: "step4_user_profiles",
    5: "step5_branch_sop",
    6: "step6_edge_cases",
}


def resolve_pipeline_steps_cfg(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = config or {}
    block = cfg.get("pipeline_steps")
    if not isinstance(block, dict):
        block = {}
    return block


def is_step_enabled(config: Optional[Dict[str, Any]], step_num: int, *, default: bool = True) -> bool:
    key = _STEP_KEYS.get(int(step_num))
    if not key:
        return default
    block = resolve_pipeline_steps_cfg(config)
    entry = block.get(key)
    if not isinstance(entry, dict):
        return default
    return bool(entry.get("enabled", default))


def is_child_journey_pipeline_enabled(config: Optional[Dict[str, Any]] = None) -> bool:
    """Step5 分支 + Step6 边缘均关闭时，视为仅主流程包（接口3 默认）。"""
    return is_step_enabled(config, 5) or is_step_enabled(config, 6)


def build_step4_skipped_stub(*, business_desc: str = "") -> Dict[str, Any]:
    scene = str(business_desc or "").strip()[:40] or "当前业务"
    return {
        "agent_id": "skipped_step4_001",
        "remark": (
            f"用户画像步骤已关闭（pipeline_steps.step4_user_profiles.enabled=false）；"
            f"场景锚点：{scene}"
        ),
        "skipped": True,
        "skip_reason": "pipeline_step_disabled",
        "user_segments": [],
        "personas": [],
    }


def write_step4_skipped_outputs(*, output_dir: Path, business_desc: str = "") -> Dict[str, Any]:
    """写入 Step4 空壳产物，供 Step7 组装与 Step5 snippet 读取。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = build_step4_skipped_stub(business_desc=business_desc)
    profiles_file = output_dir / "agent_user_profiles.json"
    profiles_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    result = {
        "user_profiles": payload,
        "output_files": [str(profiles_file)],
        "metadata": {
            "skipped": True,
            "skip_reason": "pipeline_step_disabled",
            "segments_count": 0,
            "personas_count": 0,
        },
    }
    write_json(result, str(output_dir / "result.json"))
    logger.info("Step4 skipped (pipeline_steps): wrote stub %s", profiles_file)
    return result


def write_step5_skipped_outputs(*, output_dir: Path) -> Dict[str, Any]:
    """写入 Step5 空壳产物，供 Step8 组装与校验。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    result = {
        "skipped": True,
        "skip_reason": "pipeline_step_disabled",
        "branch_count": 0,
        "output_files": [],
        "metadata": {"skipped": True, "skip_reason": "pipeline_step_disabled"},
    }
    write_json(result, str(output_dir / "result.json"))
    logger.info("Step5 skipped (pipeline_steps): wrote stub %s", output_dir / "result.json")
    return result


def write_step6_skipped_outputs(*, output_dir: Path) -> Dict[str, Any]:
    """写入 Step6 空壳产物，供 Step8 组装与校验。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    edge_sops_file = output_dir / "step6_edge_case_sops.json"
    edge_sops_file.write_text(json.dumps([], ensure_ascii=False), encoding="utf-8")
    result = {
        "skipped": True,
        "skip_reason": "pipeline_step_disabled",
        "edge_case_sops": [],
        "output_files": [str(edge_sops_file)],
        "metadata": {"skipped": True, "skip_reason": "pipeline_step_disabled", "edge_count": 0},
    }
    write_json(result, str(output_dir / "result.json"))
    logger.info("Step6 skipped (pipeline_steps): wrote stub %s", output_dir / "result.json")
    return result
