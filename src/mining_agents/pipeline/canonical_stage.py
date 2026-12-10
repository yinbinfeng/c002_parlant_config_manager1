"""Canonical package stage orchestration shared by API and CLI pipelines."""

from __future__ import annotations

import json
import hashlib
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict

from ..utils.pipeline_steps import is_step_enabled
from .artifact_manifest import build_artifact_manifest, write_artifact_manifest
from .package_preprocessor import preprocess_json_files
from .rework_planner import merge_stage_rework_metadata
from .main_journey_compiler import (
    compare_shadow_journey,
    load_canned_responses_from_package,
    load_main_journey_from_package,
)


StageHandler = Callable[[Dict[str, Any], Any], Awaitable[Dict[str, Any]]]


def _manifest_fingerprint(manifest: Any) -> str:
    artifacts = {
        item.path: item.sha256
        for item in (manifest.artifacts if manifest is not None else [])
    }
    payload = json.dumps(artifacts, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _frozen_mutation_audit(before: Any, after: Any) -> Dict[str, Any]:
    before_files = {
        item.path: item.sha256 for item in (before.artifacts if before is not None else [])
    }
    after_files = {
        item.path: item.sha256 for item in (after.artifacts if after is not None else [])
    }
    changed_paths = sorted(
        path
        for path in set(before_files) | set(after_files)
        if before_files.get(path) != after_files.get(path)
    )
    return {
        "passed": not changed_paths,
        "freeze_boundary": "after_canonical_assembly_before_validation",
        "authorized_mutators": [
            "canonical_assembly",
            "package_json_preprocessor",
        ],
        "read_only_consumers": ["step8_validation", "step9_translation"],
        "before_hash": _manifest_fingerprint(before),
        "after_hash": _manifest_fingerprint(after),
        "changed_paths": changed_paths,
    }


async def run_canonical_package_stage(
    context: Dict[str, Any],
    orchestrator: Any,
    *,
    assembly_handler: StageHandler,
    validation_handler: StageHandler,
) -> Dict[str, Any]:
    """Assemble, validate, and return one authoritative Step8 result."""

    assembly_result = await assembly_handler(context, orchestrator)
    if isinstance(assembly_result, dict):
        context.update(assembly_result)

    output_base = Path(context.get("output_base_dir", "./output"))
    validation_dir = output_base / "step8_validation"
    run_config = context.get("config") or {}
    system_config = (
        run_config.get("system_config")
        if isinstance(run_config, dict)
        and isinstance(run_config.get("system_config"), dict)
        else run_config
    )
    auto_fix_config = (
        system_config.get("step8_auto_fix_json", {})
        if isinstance(system_config, dict)
        else {}
    )
    package_dir = output_base / "parlant_agent_config"
    if not package_dir.exists():
        package_dir = output_base / "step7_config_assembly" / "parlant_agent_config"
    json_files = sorted(package_dir.rglob("*.json")) if package_dir.exists() else []
    preprocess_report = preprocess_json_files(
        json_files,
        write_repairs=bool((auto_fix_config or {}).get("enabled", False)),
    )
    manifest_path = output_base / "step7_config_assembly" / "package_manifest.json"
    package_manifest = None
    if package_dir.exists():
        package_manifest = build_artifact_manifest(
            package_dir,
            producer="canonical_package_assembly",
        )
        write_artifact_manifest(package_manifest, manifest_path)

    validation_context = dict(context)
    validation_context.update(
        {
            "output_dir": str(validation_dir),
            "step_log_dir": str(output_base / "logs" / "step8_validation"),
            "step_message_archive_dir": str(
                output_base / "message_archive" / "step8_validation"
            ),
            "package_json_preprocess_report": preprocess_report.to_dict(),
        }
    )
    validation_result = await validation_handler(validation_context, orchestrator)

    post_validation_manifest = None
    if package_dir.exists():
        post_validation_manifest = build_artifact_manifest(
            package_dir,
            producer="post_validation_read_only_audit",
        )
    frozen_audit = _frozen_mutation_audit(package_manifest, post_validation_manifest)
    if not frozen_audit["passed"]:
        validation_result = dict(validation_result or {})
        validation_result["passed"] = False
        validation_metadata = dict(validation_result.get("metadata") or {})
        reason = "Step8 validation modified the frozen canonical package"
        prior_reason = str(validation_metadata.get("rework_reason") or "").strip()
        validation_metadata.update(
            {
                "rework_required": True,
                "rework_restart_step": 8,
                "rework_reason": "; ".join(
                    item for item in (prior_reason, reason) if item
                ),
                "frozen_mutation_audit": frozen_audit,
            }
        )
        defects = list(validation_metadata.get("journey_rework_defects") or [])
        defects.append(
            "[FROZEN_PACKAGE_MUTATED] validation changed: "
            + ", ".join(frozen_audit["changed_paths"])
        )
        validation_metadata["journey_rework_defects"] = list(dict.fromkeys(defects))
        validation_result["metadata"] = validation_metadata

    # Preserve the historical validation-only artifact while StepManager writes
    # the combined authoritative result to the runtime Step8 directory.
    validation_dir.mkdir(parents=True, exist_ok=True)
    (validation_dir / "result.json").write_text(
        json.dumps(validation_result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    result = dict(validation_result or {})
    disabled_steps = [
        step_num
        for step_num in (4, 5, 6)
        if not is_step_enabled(run_config, step_num)
    ]
    result["metadata"] = merge_stage_rework_metadata(
        assembly_result,
        validation_result,
        main_only_package=bool(context.get("main_only_package")),
        disabled_steps=disabled_steps,
    )
    result["metadata"]["frozen_mutation_audit"] = frozen_audit
    result["frozen_mutation_audit"] = frozen_audit
    shadow_comparison_path = validation_dir / "main_journey_shadow_comparison.json"
    shadow_contract = context.get("main_journey_shadow")
    authoritative_journey = load_main_journey_from_package(package_dir)
    if isinstance(shadow_contract, dict) and authoritative_journey:
        authoritative_canned = load_canned_responses_from_package(package_dir)
        shadow_comparison = compare_shadow_journey(
            shadow_contract,
            authoritative_journey,
            authoritative_canned_responses=authoritative_canned,
        )
        shadow_comparison_path.write_text(
            json.dumps(shadow_comparison, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        result["metadata"]["main_journey_shadow_comparison"] = shadow_comparison
        result["main_journey_shadow_comparison"] = shadow_comparison
    result["assembly_result"] = assembly_result
    result["stage_results"] = {
        "assembly": assembly_result,
        "validation": validation_result,
    }
    if package_manifest is not None:
        result["artifact_manifest"] = package_manifest.to_dict()
    result["output_files"] = list(
        dict.fromkeys(
            list((assembly_result or {}).get("output_files") or [])
            + list(result.get("output_files") or [])
            + ([str(manifest_path)] if package_manifest is not None else [])
            + ([str(shadow_comparison_path)] if shadow_comparison_path.is_file() else [])
        )
    )
    return result
