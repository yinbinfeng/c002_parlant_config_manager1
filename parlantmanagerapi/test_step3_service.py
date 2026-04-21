import json

from parlantmanagerapi.step3_service import _package_final_sop


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_package_final_sop_falls_back_to_parlant_agent_config(tmp_path):
    output_root = tmp_path
    _write_json(
        output_root / "parlant_agent_config" / "agents" / "demo_agent" / "00_agent_base" / "agent_metadata.json",
        {"agent_id": "demo_agent_id"},
    )

    payload = _package_final_sop(output_root)

    assert payload["agentId"] == "demo_agent_id"
    assert payload["fullAgent"]["folderName"] == "demo_agent"
    assert "00_agent_base/agent_metadata.json" in payload["fullAgent"]["files"]


def test_package_final_sop_prefers_final_parlant_config(tmp_path):
    output_root = tmp_path
    _write_json(
        output_root / "parlant_agent_config" / "agents" / "old_agent" / "00_agent_base" / "agent_metadata.json",
        {"agent_id": "old_agent"},
    )
    _write_json(
        output_root / "final_parlant_config" / "agents" / "final_agent" / "00_agent_base" / "agent_metadata.json",
        {"agent_id": "final_agent"},
    )

    payload = _package_final_sop(output_root)

    assert payload["agentId"] == "final_agent"
    assert payload["fullAgent"]["folderName"] == "final_agent"
