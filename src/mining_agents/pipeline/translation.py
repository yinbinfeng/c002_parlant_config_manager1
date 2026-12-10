"""Public Step9 translation boundary.

The implementation currently delegates to the legacy assembly module while
translation helpers are migrated incrementally. API and orchestration code
must import this module instead of depending on step-private functions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from ..steps.step7_config_assembly import (
    _normalize_agent_json_files_language,
    _sop_language_rewrite_integrity_issues,
)


async def normalize_agent_json_files_language(
    agent_root: Path,
    primary_language: str,
    orchestrator: Any = None,
    *,
    allow_llm_rewrite: bool = True,
) -> None:
    """Translate a copied agent package without changing its identifiers."""

    await _normalize_agent_json_files_language(
        agent_root,
        primary_language,
        orchestrator=orchestrator,
        allow_llm_rewrite=allow_llm_rewrite,
    )


def sop_language_rewrite_integrity_issues(
    rewritten: Dict[str, Any],
    original: Dict[str, Any],
    *,
    primary_language: str,
) -> List[str]:
    """Validate that translation preserved the executable Journey graph."""

    return _sop_language_rewrite_integrity_issues(
        rewritten,
        original,
        primary_language=primary_language,
    )
