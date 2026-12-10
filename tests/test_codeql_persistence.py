from fastapi.testclient import TestClient

import parlantmanagerapi.step3_service as step3_service
from parlantmanagerapi.app import app


def test_question_confirm_rejects_client_selected_output_directory():
    payload = {
        "taskId": "task-1",
        "agentName": "demo",
        "agentScenario": "inbound",
        "industry": "example",
        "industryDesc": "example",
        "useCase": "example",
        "useCaseDesc": "example",
        "supportedLanguages": "zh-CN",
        "sop": "example",
        "questions": [{"question": "example", "answer": "example"}],
        "persistArtifacts": True,
        "debugOutputDir": "C:/untrusted-location",
    }

    response = TestClient(app).post("/parlantmanager/question-confirm", json=payload)

    assert response.status_code == 422
    assert "debugOutputDir is no longer accepted" in response.json()["detail"]


def test_persisted_output_uses_new_server_directory_without_replacing_existing_run(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        step3_service,
        "__file__",
        str(tmp_path / "parlantmanagerapi" / "step3_service.py"),
    )
    source = tmp_path / "generated"
    source.mkdir()
    (source / "result.json").write_text('{"status":"ok"}', encoding="utf-8")
    base = tmp_path / "output" / "parlantmanager_api_runs"
    old_run = base / "question_confirm_existing"
    old_run.mkdir(parents=True)
    (old_run / "keep.txt").write_text("keep", encoding="utf-8")

    step3_service._persist_pipeline_output(source)

    assert (old_run / "keep.txt").read_text(encoding="utf-8") == "keep"
    new_runs = [p for p in base.iterdir() if p != old_run]
    assert len(new_runs) == 1
    assert new_runs[0].name.startswith("question_confirm_")
    assert (new_runs[0] / "pipeline_output" / "result.json").read_text(
        encoding="utf-8"
    ) == '{"status":"ok"}'
