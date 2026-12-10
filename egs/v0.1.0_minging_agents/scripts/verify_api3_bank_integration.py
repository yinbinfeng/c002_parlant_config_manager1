#!/usr/bin/env python3
"""使用已有请求样例验证 API3 Step3-Step9 路径。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from parlantmanagerapi.step3_service import run_step3_to_step9_and_get_final_sop
from src.mining_agents.utils.main_sop_hierarchy_graph import (
    validate_main_journey_connectivity,
)


def _main_sop_from_response(result: dict) -> dict:
    journeys = result.get("journeys") or []
    if isinstance(journeys, dict) and (
        "sop_states" in journeys or "states" in journeys
    ):
        return journeys
    if isinstance(journeys, dict):
        wrapped = journeys.get("journeys")
        if isinstance(wrapped, list):
            journey_values = [journey for journey in wrapped if isinstance(journey, dict)]
        else:
            journey_values = [
                journey for journey in journeys.values() if isinstance(journey, dict)
            ]
    else:
        journey_values = [
            journey for journey in journeys if isinstance(journey, dict)
        ]
    main_journey = next(
        (
            journey
            for journey in journey_values
            if (
                journey.get("sop_type") == "main"
                or journey.get("journey_type") == "main"
            )
        ),
        None,
    )
    if not main_journey and journey_values:
        main_journey = journey_values[0]
    main_journey = main_journey or result.get("main_journey") or {}
    nested_sop = main_journey.get("sop")
    return nested_sop if isinstance(nested_sop, dict) else main_journey


def _connectivity_states(sop: dict) -> list[dict]:
    states = sop.get("states") or sop.get("sop_states") or []
    normalized = []
    for state in states:
        if not isinstance(state, dict):
            continue
        row = dict(state)
        row["state_id"] = str(state.get("id") or state.get("state_id") or "")
        row["state_name"] = str(state.get("title") or state.get("state_name") or "")
        row["state_type"] = str(state.get("type") or state.get("state_type") or "chat")
        row["instruction"] = str(state.get("chat_state") or state.get("instruction") or "")
        row["transitions"] = [
            {
                **transition,
                "target_state_id": str(
                    transition.get("to") or transition.get("target_state_id") or ""
                ),
            }
            for transition in state.get("transitions") or []
            if isinstance(transition, dict)
        ]
        normalized.append(row)
    return normalized


async def _run(fixture_path: Path, result_path: Path | None = None) -> bool:
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    source = str(payload.get("sopMarkdown") or payload.get("sop") or "").strip()
    result, gate = await run_step3_to_step9_and_get_final_sop(
        business_desc=(
            f"{payload.get('industry', '')}。{payload.get('industryDesc', '')}"
        ).strip("。"),
        business_scenario=(
            f"{payload.get('useCase', '')}。{payload.get('useCaseDesc', '')}"
        ).strip("。"),
        supported_languages=payload.get("supportedLanguages") or "zh-CN",
        agent_name=payload.get("agentName") or "integration-agent",
        agent_id=payload.get("taskId") or "integration-agent",
        step1_main_sop_file=source,
        source_sop_text=str(payload.get("sop") or source),
        questions=payload.get("questions") or [],
        task_id=f"{payload.get('taskId', 'api3')}-structure-fix-verification",
        persist_artifacts=False,
        industry=payload.get("industry") or "",
        industry_desc=payload.get("industryDesc") or "",
        use_case=payload.get("useCase") or "",
        use_case_desc=payload.get("useCaseDesc") or "",
        region=payload.get("region") or "",
        sop_structure_mode=str(payload.get("sopStructureMode") or "auto"),
    )
    if result_path is not None:
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(
            json.dumps({"final_sop": result, "gate": gate}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    journeys = result.get("journeys") or []
    sop = _main_sop_from_response(result)
    states = _connectivity_states(sop) if isinstance(sop, dict) else []
    connectivity = (
        validate_main_journey_connectivity(states)
        if states
        else {"passed": False, "issues": ["main states not found"]}
    )
    focus_states = []
    for state in states:
        name = str(state.get("state_name") or "")
        if any(token in name for token in ("理解", "收尾", "人工", "工单", "转接")):
            focus_states.append(
                {
                    "state_id": state.get("state_id"),
                    "state_name": name,
                    "is_end_state": state.get("is_end_state"),
                    "transitions": state.get("transitions") or [],
                }
            )
    journey_items = journeys.get("journeys", []) if isinstance(journeys, dict) else journeys
    print(
        "INTEGRATION_SUMMARY="
        + json.dumps(
            {
                "validationPassed": gate.get("validationPassed"),
                "productionReady": gate.get("productionReady"),
                "journey_count": (
                    1
                    if isinstance(journeys, dict)
                    and ("sop_states" in journeys or "states" in journeys)
                    else len(journey_items)
                ),
                "state_count": len(states),
                "connectivity": connectivity,
                "focus_states": focus_states,
            },
            ensure_ascii=False,
        )
    )
    return bool(
        gate.get("validationPassed") is True
        and gate.get("productionReady") is True
        and connectivity.get("passed") is True
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--result", type=Path)
    args = parser.parse_args()
    passed = asyncio.run(_run(args.fixture, args.result))
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
