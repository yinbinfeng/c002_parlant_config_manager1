from fastapi.testclient import TestClient

from parlantconfigmanagerapi.app import app


client = TestClient(app)


def test_create_agent_returns_default_sop():
    payload = {
        "agentName": "DemoAgent",
        "region": "CN",
        "industry": "insurance",
        "industryDesc": "保险行业",
        "useCase": "retention",
        "useCaseDesc": "流失挽留",
        "supportedLanguages": "zh-CN",
    }

    response = client.post("/parlantconfigmanager/create-agent", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert isinstance(data["taskId"], str)
    assert data["taskId"] != ""
    assert "## 1." in data["sop"]
    assert "## 4." in data["sop"]


def test_sop_confirm_returns_default_questions():
    payload = {
        "taskId": "task-123",
        "sop": "## 1. 修改后的SOP",
    }
    response = client.post("/parlantconfigmanager/sop-confirm", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["taskId"] == "task-123"
    assert len(data["clarifying_questions"]) >= 2
    assert "question" in data["clarifying_questions"][0]


def test_question_confirm_returns_agent_json():
    payload = {
        "taskId": "task-123",
        "clarifying_questions": [
            {"question": "question1", "answer": "answer1"},
            {"question": "question2", "answer": "answer2"},
        ],
    }
    response = client.post("/parlantconfigmanager/question-confirm", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["taskId"] == "task-123"
    assert isinstance(data["agent"], dict)
