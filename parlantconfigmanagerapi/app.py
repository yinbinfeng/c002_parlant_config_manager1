import json
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from pydantic import BaseModel, Field


app = FastAPI(title="Parlant Config Manager Demo API")


DEFAULT_SOP = """## 1. 身份确认与沟通建立
- 核验用户身份信息并确认当前沟通目标，建立清晰、礼貌的沟通语境。

## 2. 流失意图识别与合规挽留触发
- 识别用户表达的流失风险信号，并在合规前提下触发挽留流程。

## 3. 犹豫期权益告知与转化路径引导
- 说明关键权益、限制和时间窗口，提供可执行的下一步转化建议。

## 4. 方案透明呈现与附加特约说明
- 清晰展示方案内容、费用和附加条款，确认用户理解后进入下一阶段。
"""

DEFAULT_QUESTIONS = [
    {"question": "请确认该 Agent 的核心目标是提升留存率还是提升转化率？"},
    {"question": "是否有必须遵守的行业合规话术或禁用表达？"},
]

EXAMPLE_AGENT_PATH = Path(__file__).with_name("exampleagent.json")


class CreateAgentRequest(BaseModel):
    agentName: str
    region: str
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str = Field(pattern="^(zh-CN|en-US)$")


class CreateAgentResponse(BaseModel):
    taskId: str
    sop: str


class SopConfirmRequest(BaseModel):
    taskId: str
    sop: str


class ClarifyingQuestion(BaseModel):
    question: str


class SopConfirmResponse(BaseModel):
    taskId: str
    clarifying_questions: list[ClarifyingQuestion]


class QuestionAnswer(BaseModel):
    question: str
    answer: str


class QuestionConfirmRequest(BaseModel):
    taskId: str
    clarifying_questions: list[QuestionAnswer]


class QuestionConfirmResponse(BaseModel):
    taskId: str
    agent: dict


def _load_example_agent() -> dict:
    if not EXAMPLE_AGENT_PATH.exists():
        return {"name": "demo-agent", "description": "default demo agent"}

    with EXAMPLE_AGENT_PATH.open("r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {"content": data}


@app.post("/parlantconfigmanager/create-agent", response_model=CreateAgentResponse)
def create_agent(_: CreateAgentRequest) -> CreateAgentResponse:
    return CreateAgentResponse(taskId=str(uuid4()), sop=DEFAULT_SOP)


@app.post("/parlantconfigmanager/sop-confirm", response_model=SopConfirmResponse)
def sop_confirm(request: SopConfirmRequest) -> SopConfirmResponse:
    questions = [ClarifyingQuestion(**item) for item in DEFAULT_QUESTIONS]
    return SopConfirmResponse(taskId=request.taskId, clarifying_questions=questions)


@app.post("/parlantconfigmanager/question-confirm", response_model=QuestionConfirmResponse)
def question_confirm(request: QuestionConfirmRequest) -> QuestionConfirmResponse:
    return QuestionConfirmResponse(taskId=request.taskId, agent=_load_example_agent())
