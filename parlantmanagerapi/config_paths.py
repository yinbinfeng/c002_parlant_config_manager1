from __future__ import annotations

import os
from pathlib import Path


def resolve_system_config_path() -> Path:
    return _system_config_candidates()[0]


def describe_system_config_resolution() -> dict:
    selected, candidates = _system_config_candidates(with_all=True)
    return {
        "selected": str(selected),
        "selected_exists": selected.is_file(),
        "env_path": os.getenv("PARLANTMANAGER_SYSTEM_CONFIG") or os.getenv("SYSTEM_CONFIG_PATH") or "",
        "candidates": [str(x) for x in candidates],
    }


def _system_config_candidates(*, with_all: bool = False):
    env_path = os.getenv("PARLANTMANAGER_SYSTEM_CONFIG") or os.getenv("SYSTEM_CONFIG_PATH")
    checked = []
    if env_path:
        candidate = Path(env_path).expanduser()
        checked.append(candidate)
        if candidate.is_file():
            return (candidate, checked) if with_all else [candidate]

    here = Path(__file__).resolve()
    candidates = [
        here.parents[1] / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml",
        here.parents[2] / "agent_generator" / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml",
        here.parents[2] / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml",
        Path.cwd() / "agent_generator" / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml",
        Path.cwd() / "egs" / "v0.1.0_minging_agents" / "config" / "system_config.yaml",
    ]
    for candidate in candidates:
        checked.append(candidate)
        if candidate.is_file():
            return (candidate, checked) if with_all else [candidate]
    fallback = candidates[0]
    return (fallback, checked) if with_all else [fallback]
