#!/usr/bin/env python3
"""验证生成结果投影只对缺失的 Guideline 优先级补 1。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from parlantmanagerapi.final_definition_projection import (  # noqa: E402
    FinalDefinitionProjectionError,
    project_generated_elements_to_definition,
)


def main() -> None:
    """覆盖新旧包装、显式历史值和非法输入，不调用生成模型。"""
    for section in ("guidelines", "agent_guidelines", "sop_scoped_guidelines"):
        for priority in (None, 0, 1, 10, 100):
            guideline = {"id": "g", "condition": "Asked", "action": "Reply"}
            if priority is not None:
                guideline["priority"] = priority
            payload = {
                "agent": {},
                "variables": {"variables": []},
                "canned_responses": {"responses": []},
                "guidelines": {section: [guideline]},
                "journeys": {"journeys": []},
            }
            projected = project_generated_elements_to_definition(
                payload, agent_id="a", display_name="A", default_language="en-US"
            )
            assert projected["guidelines"]["guidelines"][0]["priority"] == (1 if priority is None else priority)
            assert ("priority" in guideline) == (priority is not None)

        for invalid in (None, "invalid", {}):
            guideline["priority"] = invalid
            try:
                project_generated_elements_to_definition(
                    payload, agent_id="a", display_name="A", default_language="en-US"
                )
            except FinalDefinitionProjectionError as exc:
                assert ".priority" in str(exc)
            else:
                raise AssertionError("显式非法 priority 不得退回默认值")
    print("Guideline priority projection: 24 checks passed")


if __name__ == "__main__":
    main()
