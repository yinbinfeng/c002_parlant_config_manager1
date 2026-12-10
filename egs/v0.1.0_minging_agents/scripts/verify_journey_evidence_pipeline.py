"""Regression checks for evidence-driven Journey authority and allocation."""

from __future__ import annotations

from src.mining_agents.pipeline.main_journey_compiler import (
    compile_main_journey_shadow,
    select_main_journey_authority,
)
from src.mining_agents.utils.api3_journey_delta import journey_graph_hash
from src.mining_agents.utils.final_definition_audit import audit_final_definition
from src.mining_agents.utils.final_definition_playback import (
    build_requirement_playback_scenarios,
    playback_scenarios,
)


def _state(state_id: str, *, terminal: bool = False, target: str = "") -> dict:
    return {
        "state_id": state_id,
        "state_name": state_id,
        "instruction": f"Execute {state_id}",
        "is_end_state": terminal,
        "transitions": (
            [
                {
                    "transition_id": f"{state_id}:tr:001",
                    "target_state_id": target,
                    "condition": "The observable result is available",
                }
            ]
            if target
            else []
        ),
        "source_unit_ids": [f"source:{state_id}"],
    }


def _bundle(nodes: list[dict]) -> dict:
    return {
        "confirmed_ir": {
            "primary_layout": "plain_flat",
            "nodes": nodes,
            "source_units": [],
        },
        "reconciliation": {
            "coverage": 1.0,
            "mappings": [],
            "missing_evidence_source_unit_ids": [],
            "conflicts": [],
            "topology": {"checked": True, "missing_edges": []},
        },
    }


def verify_authority_selection() -> None:
    legacy = {
        "sop_states": [
            _state("legacy_start", target="legacy_end"),
            _state("legacy_end", terminal=True),
        ]
    }
    draft = {
        "sop_states": [
            _state("new_start", target="new_wait"),
            _state("new_wait", target="new_end"),
            _state("new_end", terminal=True),
        ]
    }
    shadow = {
        "status": "frozen",
        "journey_frozen": True,
        "main_journey_draft": draft,
        "journey_graph_hash": journey_graph_hash(draft),
        "preflight_issues": [],
    }
    selected, audit = select_main_journey_authority(
        legacy,
        shadow,
        authority_config={
            "enabled": True,
            "producer": "shadow_compiler",
            "selection_mode": "quality_gate",
            "require_graph_equal": False,
        },
    )
    assert audit["selected_producer"] == "shadow_compiler"
    assert audit["legacy_equivalent"] is False
    assert len(selected["sop_states"]) == 3


def verify_candidate_allocation() -> None:
    manifest = {
        "requirements": [
            {
                "requirement_id": "sequence_001",
                "type": "sequence",
                "from_node_id": "state_a",
                "expected_target_node_id": "state_b",
                "condition": "Required facts are confirmed",
                "source_ref": {"quote": "Complete processing after confirming facts"},
            }
        ]
    }
    compiled = compile_main_journey_shadow(
        _bundle(
            [
                {
                    "node_id": "state_a",
                    "node_name": "Collect facts",
                    "instruction": "Collect and confirm required facts",
                    "source_unit_ids": ["source_a"],
                    "transitions": [],
                },
                {
                    "node_id": "state_b",
                    "node_name": "Complete",
                    "instruction": "Complete processing",
                    "source_unit_ids": ["source_b"],
                    "semantic_role": "terminal",
                    "transitions": [],
                },
            ]
        ),
        requirement_manifest=manifest,
    )
    assert compiled["status"] == "frozen"
    assert compiled["guideline_coverage_ledger"][0]["decision"] == "absorbed_by_journey"
    assert compiled["remaining_guidelines"] == []

    missing = compile_main_journey_shadow(
        _bundle(
            [
                {
                    "node_id": "state_a",
                    "node_name": "Start",
                    "instruction": "Start",
                    "source_unit_ids": ["source_a"],
                    "semantic_role": "terminal",
                    "transitions": [],
                }
            ]
        ),
        requirement_manifest={
            "requirements": [
                {
                    "requirement_id": "branch_001",
                    "type": "branch",
                    "from_node_id": "state_a",
                    "expected_target_node_id": "missing_state",
                    "condition": "A branch result is observed",
                    "source_ref": {"quote": "Continue after the result"},
                }
            ]
        },
    )
    assert missing["guideline_coverage_ledger"][0]["decision"] == "needs_repair"
    assert missing["remaining_guidelines"] == []

    required_action = compile_main_journey_shadow(
        _bundle(
            [
                {
                    "node_id": "state_a",
                    "node_name": "Handle request",
                    "instruction": "Perform the base action",
                    "source_unit_ids": ["source_a"],
                    "semantic_role": "terminal",
                    "transitions": [],
                }
            ]
        ),
        requirement_manifest={
            "requirements": [
                {
                    "requirement_id": "required_action_001",
                    "type": "required_action",
                    "expected_scope": "state_a",
                    "action": "Perform the confirmed follow-up action",
                    "source_ref": {"quote": "Perform the confirmed follow-up action"},
                }
            ]
        },
    )
    assert required_action["status"] == "draft"
    assert required_action["remaining_guidelines"] == []
    assert any(
        item.get("code") == "REQUIREMENT_ACTION_NOT_MAPPED"
        for item in required_action["preflight_issues"]
    )


def verify_playback_gate() -> None:
    definition = {
        "agent": {"metadata": {}},
        "variables": {"variables": []},
        "canned_responses": {"responses": []},
        "guidelines": {"guidelines": []},
        "journeys": {
            "journeys": [
                {
                    "id": "journey_main",
                    "sop_type": "main",
                    "entry_node": "state_end",
                    "states": [
                        {
                            "id": "state_end",
                            "type": "terminal",
                            "transitions": [],
                            "canned_responses": [],
                            "variables": [],
                        }
                    ],
                    "metadata": {},
                }
            ]
        },
    }
    audit = audit_final_definition(definition, scenarios=[], require_playback=True)
    assert audit["semantic_passed"] is False
    assert audit["runtime_ready"] is False
    assert "playback_scenarios_missing" in audit["open_issue_ids"]


def verify_requirement_playback_generation() -> None:
    definition = {
        "journeys": {
            "journeys": [
                {
                    "id": "journey_main",
                    "entry_node": "state_a",
                    "states": [
                        {
                            "id": "state_a",
                            "transitions": [
                                {
                                    "transition_id": "edge_a_b",
                                    "to": "state_b",
                                    "condition": "Required facts are confirmed",
                                }
                            ],
                        },
                        {"id": "state_b", "transitions": []},
                    ],
                }
            ]
        }
    }
    manifest = {
        "requirements": [
            {
                "requirement_id": "sequence_001",
                "type": "sequence",
                "from_node_id": "state_a",
                "expected_target_node_id": "state_b",
                "condition": "Required facts are confirmed",
            }
        ]
    }
    scenarios = build_requirement_playback_scenarios(definition, manifest)
    results = playback_scenarios(definition, scenarios)
    assert len(scenarios) == 1
    assert results[0]["status"] == "passed"


def main() -> None:
    verify_authority_selection()
    verify_candidate_allocation()
    verify_playback_gate()
    verify_requirement_playback_generation()
    print("journey evidence pipeline verification passed")


if __name__ == "__main__":
    main()
