from __future__ import annotations

from typing import List

from pydantic import BaseModel, Field


class CreateAgentRequest(BaseModel):
    agentName: str
    region: str = ""
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str = Field(min_length=1)


class CreateAgentResponse(BaseModel):
    taskId: str
    agentName: str
    region: str
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str
    # 仅返回 Step1 提取出的 node_key_info 列表
    sop: List[str]


class QuestionItem(BaseModel):
    question: str
    answer: str = ""


class SopConfirmRequest(BaseModel):
    taskId: str
    agentName: str
    region: str = ""
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str = Field(min_length=1)
    sop: str


class SopConfirmResponse(BaseModel):
    taskId: str
    agentName: str
    region: str
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str
    sop: str
    questions: List[QuestionItem]


class QuestionConfirmRequest(BaseModel):
    taskId: str
    agentName: str
    region: str = ""
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str = Field(min_length=1)
    sop: str
    questions: List[QuestionItem]
    persistArtifacts: bool = False
    debugOutputDir: str = ""


class QuestionConfirmResponse(BaseModel):
    taskId: str
    agentName: str
    region: str
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str
    sop: str
    questions: List[QuestionItem]
    final_sop: dict

