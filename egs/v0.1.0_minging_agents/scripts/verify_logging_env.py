#!/usr/bin/env python3
"""验证日志环境变量的优先级、回退和重复配置，无需启动服务。"""

from __future__ import annotations

import io
import os
import sys
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from src.mining_agents.utils.logger import configure_logging, logger  # noqa: E402


def main() -> None:
    """检查控制台与文件过滤一致，并确保重新配置不会覆盖环境变量。"""
    output = io.StringIO()
    with TemporaryDirectory() as directory, patch.dict(os.environ), redirect_stderr(output):
        log_file = Path(directory) / "app.log"
        cases = (
            (None, "INFO", False, True),
            ("", "WARNING", False, False),
            ("   ", "DEBUG", True, True),
            (" debug ", "INFO", True, True),
            ("ERROR", "DEBUG", False, False),
        )
        for index, (env_level, level, debug_visible, info_visible) in enumerate(cases):
            if env_level is None:
                os.environ.pop("LOG_LEVEL", None)
            else:
                os.environ["LOG_LEVEL"] = env_level
            output.seek(0)
            output.truncate()
            for _ in range(2):
                configure_logging(level=level, log_file=str(log_file))
            logger.debug("debug-marker-{}", index)
            logger.info("info-marker-{}", index)
            logger.error("error-marker-{}", index)
            for text in (output.getvalue(), log_file.read_text(encoding="utf-8")):
                assert (f"debug-marker-{index}" in text) == debug_visible
                assert (f"info-marker-{index}" in text) == info_visible
                assert f"error-marker-{index}" in text

        os.environ["LOG_LEVEL"] = "invalid-level"
        try:
            configure_logging()
        except ValueError:
            pass
        else:
            raise AssertionError("非法 LOG_LEVEL 必须明确报错")
        logger.remove()
    print("日志环境变量检查通过")


if __name__ == "__main__":
    main()
