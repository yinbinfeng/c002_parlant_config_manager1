#!/usr/bin/env python3
"""
Mining Agents v0.1.0 - 5-Step Pipeline
Main Entry Point

Usage:
    # From project root directory
    python egs/v0.1.0_minging_agents/main.py --business-desc "Your business description"

    # Optional private knowledge injection (disabled by default)
    python egs/v0.1.0_minging_agents/main.py --enable-private-data --excel-file "tests/fixtures/private_knowledge.sample.json" --business-desc "Your business description"
    python egs/v0.1.0_minging_agents/main.py --agent-name car --business-desc "我是岚途汽车的外呼营销专员，致力于通过线上沟通实现销售转化。我擅长在通话中快速捕捉客户核心需求，精准匹配岚途汽车的优势车型，并提供顾问式的解答服务。我的目标不仅是解决客户疑问，更是通过专业的沟通技巧消除购买阻力，最大化提升营销转化率。" --business-scenario "汽车贷款/分期购车外呼，需讲解利率、首付、审批与还款计划，并合规披露费用"

    # Or use the run scripts
    Windows: egs\\v0.1.0_minging_agents\\scripts\\run_all_steps.bat
    Linux/Mac: bash egs/v0.1.0_minging_agents/scripts/run_all_steps.sh

    # 若终端长时间看不到日志，请用无缓冲解释器（推荐）：
    #   python -u egs/v0.1.0_minging_agents/main.py ...
    # 或先设置：set PYTHONUNBUFFERED=1  （PowerShell: $env:PYTHONUNBUFFERED=1）
"""

import sys
from pathlib import Path
import os


def _early_stdio_line_buffering() -> None:
    """尽量行缓冲 stdout/stderr；与 loguru 每条 flush 配合，便于终端实时日志。"""
    for stream in (sys.stderr, sys.stdout):
        r = getattr(stream, "reconfigure", None)
        if callable(r):
            try:
                r(line_buffering=True)
            except Exception:
                pass


_early_stdio_line_buffering()

# Add project root to Python path
project_root = Path(__file__).parent.parent.parent
sys.path.insert(0, str(project_root))

from src.mining_agents.cli import main

if __name__ == "__main__":
    # 默认从指定 env 文件加载（如存在），实际加载逻辑在 src/mining_agents/cli.py 中统一处理
    # env_file_path = r"E:\cursorworkspace\c002_parlant_config_manager1\.env"
    env_file_path = r"E:\cursorworkspace\c002_parlant_config_manager1\.env"
    if "--env-file" not in sys.argv and os.path.exists(env_file_path):
        sys.argv.extend(["--env-file", env_file_path])
    main()
