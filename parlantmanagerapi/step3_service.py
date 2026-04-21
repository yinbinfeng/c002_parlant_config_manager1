from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List
from datetime import datetime

from dotenv import load_dotenv

from src.mining_agents.engine import build_core_engine
from src.mining_agents.utils.language_utils import get_primary_language, parse_supported_languages
from src.mining_agents.utils.parlant_resume_seed import (
    build_main_sop_backbone_from_markdown,
    build_main_sop_markdown_from_text,
    build_answers_document,
    resolve_step1_main_sop_raw_for_seed,
    write_step1_step2_seed_files,
)


def _normalize_run_key(raw: str) -> str:
    token = (raw or "").strip() or datetime.now().strftime("%Y%m%d%H%M%S")
    safe = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in token)
    if len(safe) <= 24:
        return safe
    digest = hashlib.sha1(safe.encode("utf-8")).hexdigest()[:8]
    return f"{safe[:15]}_{digest}"


def _win_long_path(path: Path) -> str:
    # Windows 默认 MAX_PATH=260，复制深层目录时可能触发 WinError 206。
    # 使用 \\?\ 前缀让底层文件 API 支持长路径。
    p = str(path.resolve())
    if os.name != "nt":
        return p
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return f"\\\\?\\UNC\\{p[2:]}"
    return f"\\\\?\\{p}"


def _contains_winerror_206(exc: BaseException) -> bool:
    if isinstance(exc, OSError) and getattr(exc, "winerror", None) == 206:
        return True
    if isinstance(exc, shutil.Error):
        details = exc.args[0] if exc.args else []
        if isinstance(details, list):
            for item in details:
                if isinstance(item, tuple) and len(item) >= 3 and "WinError 206" in str(item[2]):
                    return True
    return "WinError 206" in str(exc)


def _build_step3_args(
    *,
    output_dir: str,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
    questions: List[Dict[str, str]],
) -> argparse.Namespace:
    project_root = Path(__file__).resolve().parents[1]
    config_path = project_root / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml"
    return argparse.Namespace(
        business_desc=business_desc,
        business_scenario=business_scenario,
        step1_main_sop_file=step1_main_sop_file,
        questions=questions,
        excel_file=None,
        enable_private_data=False,
        output_dir=output_dir,
        config=str(config_path),
        env_file=None,
        execution_mode="pipeline",
        start_step=3,
        end_step=9,
        force_rerun=True,
        clean_output=False,
        max_parallel=1,
        verbose=False,
        debug=False,
        mode="real",
        skip_clarification=False,
        agent_name=agent_name,
        supported_languages=supported_languages,
    )


def _read_file_payload(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        try:
            return json.loads(text)
        except Exception:
            return text
    return text


def _package_final_sop(output_root: Path) -> Dict[str, Any]:
    final_dir = output_root / "final_parlant_config"
    package_dir = final_dir
    if not package_dir.exists():
        # Step9 仅在校验通过时才会生成 final_parlant_config；失败场景回退到 Step8 产物。
        fallback = output_root / "parlant_agent_config"
        if fallback.exists():
            package_dir = fallback
        else:
            raise FileNotFoundError(
                f"final_parlant_config/parlant_agent_config not found under {output_root}"
            )

    agent_root = package_dir / "agents"
    folder = None
    if agent_root.exists():
        subdirs = [p for p in agent_root.iterdir() if p.is_dir()]
        if subdirs:
            folder = subdirs[0]
    if folder is None:
        folder = package_dir

    files: Dict[str, Any] = {}
    for p in sorted(folder.rglob("*")):
        if p.is_file():
            rel = p.relative_to(folder).as_posix()
            files[rel] = _read_file_payload(p)

    agent_id = ""
    metadata = files.get("00_agent_base/agent_metadata.json")
    if isinstance(metadata, dict):
        agent_id = str(metadata.get("agent_id", "")).strip()

    return {
        "agentId": agent_id or folder.name,
        "fullAgent": {
            "kind": "local_agent_folder",
            "folderName": folder.name,
            "files": files,
        },
    }


async def run_step3_to_step9_and_get_final_sop(
    *,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
    questions: List[Dict[str, str]],
    task_id: str = "",
    persist_artifacts: bool = False,
    debug_output_dir: str = "",
) -> Dict[str, Any]:
    project_root = Path(__file__).resolve().parents[1]
    env_path = project_root / ".env"
    if env_path.exists():
        load_dotenv(env_path)

    main_sop_markdown = build_main_sop_markdown_from_text(
        resolve_step1_main_sop_raw_for_seed(step1_main_sop_file), title="# Step1 主SOP（API 注入）"
    )
    if not main_sop_markdown:
        raise ValueError("step1_main_sop_file must not be empty")
    main_sop_backbone = build_main_sop_backbone_from_markdown(
        main_sop_markdown, sop_id="main_sop_backbone_from_api"
    )
    if not (main_sop_backbone.get("main_sop_nodes") or []):
        raise ValueError("step1_main_sop_file could not be parsed into SOP nodes")
    answers_document = build_answers_document(questions, business_desc)

    with TemporaryDirectory(prefix="parlant_step3_") as tmp:
        output_root = Path(tmp)
        write_step1_step2_seed_files(
            output_root=output_root,
            main_sop_markdown=main_sop_markdown,
            main_sop_backbone=main_sop_backbone,
            answers_document=answers_document,
            business_desc=business_desc,
            business_scenario=business_scenario,
        )
        args = _build_step3_args(
            output_dir=str(output_root),
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=supported_languages,
            agent_name=agent_name,
            step1_main_sop_file=step1_main_sop_file,
            questions=questions,
        )
        step_manager, orchestrator = build_core_engine(
            config_path=str(Path(args.config)),
            output_dir=str(args.output_dir),
            mode=str(args.mode),
            max_parallel=int(args.max_parallel),
            debug_mode=bool(args.debug),
        )
        supported = parse_supported_languages(getattr(args, "supported_languages", None))
        primary = get_primary_language(supported)
        context: Dict[str, Any] = {
            "business_desc": args.business_desc,
            "business_scenario": args.business_scenario or "",
            "step1_main_sop_file": args.step1_main_sop_file,
            "mock_mode": args.mode == "mock",
            "debug_mode": bool(args.debug),
            "force_rerun": bool(args.force_rerun),
            # API question-confirm 是人工确认后的续跑入口；即便编号映射异常触发到澄清步骤，也不应阻塞等待终端输入。
            "skip_clarification": True,
            "ui_mode": True,
            "agent_package_name": args.agent_name,
            "context_supported_languages": args.supported_languages,
            "supported_languages": supported,
            "primary_language": primary,
            "output_base_dir": str(output_root),
            "main_sop_backbone": main_sop_backbone,
            "main_sop_markdown": main_sop_markdown,
            "clarification_answers": answers_document,
            "use_clarification": True,
        }
        try:
            await step_manager.run_steps(start_step=3, end_step=9, context=context)
            packaged = _package_final_sop(output_root)
            if persist_artifacts:
                project_root = Path(__file__).resolve().parents[1]
                base = (
                    Path(debug_output_dir).resolve()
                    if (debug_output_dir or "").strip()
                    else (project_root / "output" / "parlantmanager_api_runs").resolve()
                )
                run_key = _normalize_run_key(task_id)
                persist_dir = base / f"question_confirm_{run_key}"
                if persist_dir.exists():
                    shutil.rmtree(persist_dir, ignore_errors=True)
                persist_dir.mkdir(parents=True, exist_ok=True)
                pipeline_out = persist_dir / "pipeline_output"
                try:
                    shutil.copytree(
                        _win_long_path(output_root),
                        _win_long_path(pipeline_out),
                        dirs_exist_ok=True,
                    )
                except Exception as e:
                    if _contains_winerror_206(e):
                        # 兜底：若指定目录过长，改用更短路径，避免影响主结果返回。
                        fallback_dir = Path("E:/o").resolve() / f"qc_{run_key}"
                        fallback_out = fallback_dir / "pipeline_output"
                        try:
                            if fallback_dir.exists():
                                shutil.rmtree(fallback_dir, ignore_errors=True)
                            fallback_dir.mkdir(parents=True, exist_ok=True)
                            shutil.copytree(
                                _win_long_path(output_root),
                                _win_long_path(fallback_out),
                                dirs_exist_ok=True,
                            )
                            pipeline_out = fallback_out
                        except Exception as fallback_err:
                            packaged["persist_warning"] = (
                                f"persist_artifacts failed after WinError 206 fallback: {type(fallback_err).__name__}: {fallback_err}"
                            )
                    else:
                        packaged["persist_warning"] = (
                            f"persist_artifacts failed: {type(e).__name__}: {e}"
                        )
                if not packaged.get("persist_warning"):
                    packaged["debug_artifacts_dir"] = str(pipeline_out.resolve())
            return packaged
        finally:
            try:
                await orchestrator.cleanup()
            except Exception:
                pass
