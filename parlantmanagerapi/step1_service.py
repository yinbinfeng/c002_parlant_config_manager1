from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, Tuple

from src.mining_agents.engine import build_core_engine
from src.mining_agents.utils.model_name_resolver import ensure_dotenv_loaded
from src.mining_agents.utils.language_utils import get_primary_language, parse_supported_languages
from src.mining_agents.utils.logger import logger
from .config_paths import describe_system_config_resolution, resolve_system_config_path


def compose_business_inputs(
    *,
    region: str,
    industry: str,
    industry_desc: str,
    use_case: str,
    use_case_desc: str,
) -> Tuple[str, str]:
    business_desc = f"我是{region}{industry}领域的营销/客服Agent。{industry_desc}".strip()
    business_scenario = f"业务场景：{use_case}。场景说明：{use_case_desc}".strip()
    return business_desc, business_scenario


def _build_step1_args(
    *,
    output_dir: str,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
) -> argparse.Namespace:
    config_path = resolve_system_config_path()
    logger.info("parlantmanager Step1 config resolution: %s", describe_system_config_resolution())

    return argparse.Namespace(
        business_desc=business_desc,
        business_scenario=business_scenario,
        step1_main_sop_file=None,
        excel_file=None,
        enable_private_data=False,
        output_dir=output_dir,
        config=str(config_path),
        env_file=None,
        execution_mode="pipeline",
        start_step=1,
        end_step=1,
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


async def run_step1_and_get_sop(
    *,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
) -> Dict[str, Any]:
    ensure_dotenv_loaded()

    with TemporaryDirectory(prefix="parlant_step1_") as tmp:
        args = _build_step1_args(
            output_dir=tmp,
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=supported_languages,
            agent_name=agent_name,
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
            "step1_main_sop_file": "",
            "mock_mode": args.mode == "mock",
            "debug_mode": bool(args.debug),
            "force_rerun": bool(args.force_rerun),
            "skip_clarification": bool(args.skip_clarification),
            "agent_package_name": args.agent_name,
            "context_supported_languages": args.supported_languages,
            "supported_languages": supported,
            "primary_language": primary,
            # 与 Step2/Step3 API 一致：跳过 Step1 终端 input() 确认，保证纯 HTTP 无阻塞
            "ui_mode": True,
            # 阶段B：内存优先，Step1 handler 不再要求产物写盘后再回读
            "persist_outputs": False,
        }
        try:
            await step_manager.run_steps(start_step=1, end_step=1, context=context)
            sop = context.get("main_sop_backbone")
            soplists = sop.get("main_sop_nodes", [])
            soplistsresult = []
            for node in soplists:
                node_key_info = node["node_key_info"]
                if node_key_info:
                    soplistsresult.append(node_key_info)

            if not soplistsresult:
                raise RuntimeError("Step1 completed but SOP no content  ")
            return soplistsresult
        finally:
            try:
                await orchestrator.cleanup()
            except Exception:
                pass

