from __future__ import annotations

from typing import Any, List, Literal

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
    # 接口2 优先返回 Procedure / Referance 原文答案；缺口由模型生成可审核建议，
    # 仍无法回答时标明需人工确认。接口3 请求时直接消费该字段。
    answer: str = ""


class VariableCandidate(BaseModel):
    id: str = Field(min_length=1)
    description: str = ""
    sourceEvidence: str = Field(min_length=1)
    sourceNodeId: str = ""
    sourceMarker: str = ""
    sourceSpan: str = ""
    sourceLiteral: str = ""
    bindingHint: str = ""
    valueSource: Literal["pre_call_input", "conversation", "system_lookup"]
    usedBy: List[str] = Field(default_factory=list)
    required: bool = False
    reviewRequired: bool = False


class SopConfirmRequest(BaseModel):
    taskId: str
    agentName: str
    agentScenario: Literal["inbound", "outbound"]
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
    agentScenario: Literal["inbound", "outbound"]
    region: str
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str
    sop: str
    questions: List[QuestionItem]
    # 服务端对 sop 入参的归一化解析结果（节点化 markdown），供调用方核对理解是否一致
    sopMarkdown: str = ""


class QuestionConfirmRequest(BaseModel):
    taskId: str
    agentName: str
    agentScenario: Literal["inbound", "outbound"]
    region: str = ""
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str = Field(min_length=1)
    sop: str
    sopMarkdown: str = ""
    sopStructureMode: Literal["auto", "flat", "hierarchy"] = "auto"
    questions: List[QuestionItem]
    confirmedInputDigest: str | None = None
    confirmedVariables: List[VariableCandidate] | None = None
    persistArtifacts: bool = False
    debugOutputDir: str = ""


class QuestionConfirmResponse(BaseModel):
    taskId: str
    agentName: str
    agentScenario: Literal["inbound", "outbound"]
    region: str
    industry: str
    industryDesc: str
    useCase: str
    useCaseDesc: str
    supportedLanguages: str
    sop: str
    questions: List[QuestionItem]
    final_sop: dict
    gate: dict[str, Any]

