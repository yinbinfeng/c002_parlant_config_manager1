from __future__ import annotations

import argparse
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List

from dotenv import load_dotenv

from src.mining_agents.engine import build_core_engine
from src.mining_agents.utils.language_utils import get_primary_language, parse_supported_languages


def _build_step2_args(
    *,
    output_dir: str,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
) -> argparse.Namespace:
    project_root = Path(__file__).resolve().parents[1]
    config_path = project_root / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml"

    return argparse.Namespace(
        business_desc=business_desc,
        business_scenario=business_scenario,
        step1_main_sop_file=step1_main_sop_file,
        excel_file=None,
        enable_private_data=False,
        output_dir=output_dir,
        config=str(config_path),
        env_file=None,
        execution_mode="pipeline",
        start_step=2,
        end_step=2,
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


def _normalize_questions(raw_questions: List[Any]) -> List[Dict[str, str]]:
    normalized: List[Dict[str, str]] = []
    seen = set()
    for item in raw_questions or []:
        if isinstance(item, dict):
            question = str(item.get("question", "")).strip()
        else:
            question = str(item).strip()
        if not question:
            continue
        question = re.sub(r"^\s*(Q\d+[:：]|\d+[.)、]\s*)", "", question).strip()
        if not question or question in seen:
            continue
        seen.add(question)
        normalized.append({"question": question, "answer": ""})
    return normalized


async def run_step2_and_get_questions(
    *,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
) -> List[Dict[str, str]]:
    project_root = Path(__file__).resolve().parents[1]
    env_path = project_root / ".env"
    if env_path.exists():
        load_dotenv(env_path)

    with TemporaryDirectory(prefix="parlant_step2_") as tmp:
        args = _build_step2_args(
            output_dir=tmp,
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=supported_languages,
            agent_name=agent_name,
            step1_main_sop_file=step1_main_sop_file,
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
            "skip_clarification": bool(args.skip_clarification),
            "agent_package_name": args.agent_name,
            "context_supported_languages": args.supported_languages,
            "supported_languages": supported,
            "primary_language": primary,
            # API/后台任务不应阻塞在人工确认 input()，统一走 UI 模式分支
            "ui_mode": True,
        }
        try:
            await step_manager.run_steps(start_step=2, end_step=2, context=context)
            questions = context.get("clarification_questions")
            if isinstance(questions, list):
                normalized = _normalize_questions(questions)
                if normalized:
                    return normalized
            raise RuntimeError("Step2 completed but questions missing in context")
        finally:
            try:
                await orchestrator.cleanup()
            except Exception:
                pass
