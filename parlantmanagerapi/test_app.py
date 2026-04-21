from fastapi.testclient import TestClient

from parlantmanagerapi import app as app_module


client = TestClient(app_module.app)


def test_create_agent_maps_industry_and_usecase_desc(monkeypatch):
    captured = {}

    async def fake_run_step1_and_get_sop(*, business_desc, business_scenario, supported_languages, agent_name):
        captured["business_desc"] = business_desc
        captured["business_scenario"] = business_scenario
        captured["supported_languages"] = supported_languages
        captured["agent_name"] = agent_name
        return ["节点一关键语义", "节点二关键语义"]

    monkeypatch.setattr(app_module, "run_step1_and_get_sop", fake_run_step1_and_get_sop)

    payload = {
        "agentName": "kyoroei_insurance_retention",
        "region": "CN",
        "industry": "insurance",
        "industryDesc": "共荣保险",
        "useCase": "retention",
        "useCaseDesc": "客户挽留",
        "supportedLanguages": "zh-CN,en-US",
    }
    response = client.post("/parlantmanager/create-agent", json=payload)
    assert response.status_code == 200
    assert captured["business_desc"] == "insurance。共荣保险"
    assert captured["business_scenario"] == "retention。客户挽留"
    assert captured["supported_languages"] == "zh-CN,en-US"
    assert captured["agent_name"] == "kyoroei_insurance_retention"
    assert response.json()["sop"] == ["节点一关键语义", "节点二关键语义"]


def test_create_agent_returns_input_fields_in_response(monkeypatch):
    async def fake_run_step1_and_get_sop(*, business_desc, business_scenario, supported_languages, agent_name):
        return ["legacy-key-info"]

    monkeypatch.setattr(app_module, "run_step1_and_get_sop", fake_run_step1_and_get_sop)

    payload = {
        "agentName": "legacy_agent",
        "region": "CN",
        "industry": "insurance",
        "industryDesc": "保险行业直传描述",
        "useCase": "retention",
        "useCaseDesc": "客户挽留直传场景",
        "supportedLanguages": "zh-CN",
    }
    response = client.post("/parlantmanager/create-agent", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["region"] == "CN"
    assert data["industry"] == "insurance"
    assert data["industryDesc"] == "保险行业直传描述"
    assert data["useCase"] == "retention"
    assert data["useCaseDesc"] == "客户挽留直传场景"
    assert data["sop"] == ["legacy-key-info"]


def test_create_agent_requires_industry_desc_and_usecase_desc(monkeypatch):
    async def fake_run_step1_and_get_sop(*, business_desc, business_scenario, supported_languages, agent_name):
        return ["ok"]

    monkeypatch.setattr(app_module, "run_step1_and_get_sop", fake_run_step1_and_get_sop)

    payload = {
        "agentName": "bad-input",
        "industry": "insurance",
        "industryDesc": "",
        "useCase": "retention",
        "useCaseDesc": "客户挽留",
        "supportedLanguages": "zh-CN",
    }
    response = client.post("/parlantmanager/create-agent", json=payload)
    assert response.status_code == 500
    assert "industryDesc must not be empty" in response.json()["detail"]


def test_sop_confirm_maps_arguments_and_returns_questions(monkeypatch):
    captured = {}

    async def fake_run_step2_and_get_questions(
        *,
        business_desc,
        business_scenario,
        supported_languages,
        agent_name,
        step1_main_sop_file,
    ):
        captured["business_desc"] = business_desc
        captured["business_scenario"] = business_scenario
        captured["supported_languages"] = supported_languages
        captured["agent_name"] = agent_name
        captured["step1_main_sop_file"] = step1_main_sop_file
        return [{"question": "问题1", "answer": ""}, {"question": "问题2", "answer": ""}]

    monkeypatch.setattr(app_module, "run_step2_and_get_questions", fake_run_step2_and_get_questions)

    payload = {
        "taskId": "t-123",
        "agentName": "changan_auto_new_user_mining",
        "region": "中国",
        "industry": "汽车行业",
        "industryDesc": "汽车新车销售",
        "useCase": "汽车行业用户贷款场景",
        "useCaseDesc": "汽车行业用户贷款场景",
        "supportedLanguages": "zh-CN",
        "sop": "主流程1@主流程2@主流程3@",
    }
    response = client.post("/parlantmanager/sop-confirm", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["taskId"] == "t-123"
    assert captured["business_desc"] == "汽车行业。汽车新车销售"
    assert captured["business_scenario"] == "汽车行业用户贷款场景。汽车行业用户贷款场景"
    assert captured["step1_main_sop_file"] == "主流程1@主流程2@主流程3@"
    assert len(data["questions"]) == 2


def test_sop_confirm_requires_sop(monkeypatch):
    async def fake_run_step2_and_get_questions(**kwargs):
        return []

    monkeypatch.setattr(app_module, "run_step2_and_get_questions", fake_run_step2_and_get_questions)

    payload = {
        "taskId": "t-123",
        "agentName": "changan_auto_new_user_mining",
        "region": "中国",
        "industry": "汽车行业",
        "industryDesc": "汽车新车销售",
        "useCase": "汽车行业用户贷款场景",
        "useCaseDesc": "汽车行业用户贷款场景",
        "supportedLanguages": "zh-CN",
        "sop": "",
    }
    response = client.post("/parlantmanager/sop-confirm", json=payload)
    assert response.status_code == 500
    assert "sop must not be empty" in response.json()["detail"]


def test_question_confirm_maps_arguments_and_returns_final_sop(monkeypatch):
    captured = {}

    async def fake_run_step3_to_step9_and_get_final_sop(
        *,
        business_desc,
        business_scenario,
        supported_languages,
        agent_name,
        step1_main_sop_file,
        questions,
        task_id="",
        persist_artifacts=False,
        debug_output_dir="",
    ):
        captured["business_desc"] = business_desc
        captured["business_scenario"] = business_scenario
        captured["supported_languages"] = supported_languages
        captured["agent_name"] = agent_name
        captured["step1_main_sop_file"] = step1_main_sop_file
        captured["questions"] = questions
        captured["task_id"] = task_id
        captured["persist_artifacts"] = persist_artifacts
        captured["debug_output_dir"] = debug_output_dir
        return {
            "agentId": "agent-001",
            "fullAgent": {
                "kind": "local_agent_folder",
                "folderName": "demo_agent",
                "files": {"00_agent_base/agent_metadata.json": {"agent_name": "demo_agent"}},
            },
        }

    monkeypatch.setattr(app_module, "run_step3_to_step9_and_get_final_sop", fake_run_step3_to_step9_and_get_final_sop)

    payload = {
        "taskId": "t-456",
        "agentName": "changan_auto_new_user_mining",
        "region": "中国",
        "industry": "汽车行业",
        "industryDesc": "汽车新车销售",
        "useCase": "汽车行业用户贷款场景",
        "useCaseDesc": "新用户购车贷款咨询与授信提额",
        "supportedLanguages": "zh-CN",
        "sop": "主流程1@主流程2@主流程3@",
        "questions": [
            {"question": "问题1", "answer": "答案1"},
            {"question": "问题2", "answer": "答案2"},
        ],
        "persistArtifacts": True,
        "debugOutputDir": "./output/debug_runs",
    }
    response = client.post("/parlantmanager/question-confirm", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["taskId"] == "t-456"
    assert captured["business_desc"] == "汽车行业。汽车新车销售"
    assert captured["business_scenario"] == "汽车行业用户贷款场景。新用户购车贷款咨询与授信提额"
    assert captured["step1_main_sop_file"] == "主流程1@主流程2@主流程3@"
    assert captured["questions"] == payload["questions"]
    assert captured["task_id"] == "t-456"
    assert captured["persist_artifacts"] is True
    assert captured["debug_output_dir"] == "./output/debug_runs"
    assert data["questions"] == payload["questions"]
    assert data["final_sop"]["agentId"] == "agent-001"


def test_question_confirm_requires_sop_and_questions(monkeypatch):
    async def fake_run_step3_to_step9_and_get_final_sop(**kwargs):
        return {}

    monkeypatch.setattr(app_module, "run_step3_to_step9_and_get_final_sop", fake_run_step3_to_step9_and_get_final_sop)

    payload = {
        "taskId": "t-456",
        "agentName": "bad-input",
        "region": "中国",
        "industry": "汽车行业",
        "industryDesc": "汽车新车销售",
        "useCase": "汽车行业用户贷款场景",
        "useCaseDesc": "新用户购车贷款咨询与授信提额",
        "supportedLanguages": "zh-CN",
        "sop": "",
        "questions": [],
    }
    response = client.post("/parlantmanager/question-confirm", json=payload)
    assert response.status_code == 500
    assert "sop must not be empty" in response.json()["detail"]
