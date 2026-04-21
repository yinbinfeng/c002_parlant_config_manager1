from __future__ import annotations

from uuid import uuid4

from fastapi import FastAPI, HTTPException

from parlantmanagerapi.models import (
    CreateAgentRequest,
    CreateAgentResponse,
    QuestionConfirmRequest,
    QuestionConfirmResponse,
    SopConfirmRequest,
    SopConfirmResponse,
)
from parlantmanagerapi.step1_service import run_step1_and_get_sop
from parlantmanagerapi.step2_service import run_step2_and_get_questions
from parlantmanagerapi.step3_service import run_step3_to_step9_and_get_final_sop


app = FastAPI(title="Parlant Manager API")


@app.post("/parlantmanager/create-agent", response_model=CreateAgentResponse)
async def create_agent(request: CreateAgentRequest) -> CreateAgentResponse:
    try:
        # 直连映射：将 industry/useCase 拼入 Step1 输入语义
        business_desc = f"{(request.industry or '').strip()}。{(request.industryDesc or '').strip()}".strip("。 ").strip()
        business_scenario = f"{(request.useCase or '').strip()}。{(request.useCaseDesc or '').strip()}".strip("。 ").strip()
        if not (request.industryDesc or "").strip():
            raise ValueError("industryDesc must not be empty")
        if not (request.useCaseDesc or "").strip():
            raise ValueError("useCaseDesc must not be empty")
        sop = await run_step1_and_get_sop(
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=request.supportedLanguages,
            agent_name=request.agentName,
        )

        return CreateAgentResponse(
            taskId=str(uuid4()),
            agentName=request.agentName,
            region=request.region,
            industry=request.industry,
            industryDesc=request.industryDesc,
            useCase=request.useCase,
            useCaseDesc=request.useCaseDesc,
            supportedLanguages=request.supportedLanguages,
            sop=sop,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"create-agent failed: {type(e).__name__}: {e}")


@app.post("/parlantmanager/sop-confirm", response_model=SopConfirmResponse)
async def sop_confirm(request: SopConfirmRequest) -> SopConfirmResponse:
    try:
        business_desc = f"{(request.industry or '').strip()}。{(request.industryDesc or '').strip()}".strip("。 ").strip()
        business_scenario = f"{(request.useCase or '').strip()}。{(request.useCaseDesc or '').strip()}".strip("。 ").strip()
        if not (request.industryDesc or "").strip():
            raise ValueError("industryDesc must not be empty")
        if not (request.useCaseDesc or "").strip():
            raise ValueError("useCaseDesc must not be empty")
        if not (request.sop or "").strip():
            raise ValueError("sop must not be empty")

        questions = await run_step2_and_get_questions(
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=request.supportedLanguages,
            agent_name=request.agentName,
            step1_main_sop_file=request.sop,
        )
        return SopConfirmResponse(
            taskId=request.taskId,
            agentName=request.agentName,
            region=request.region,
            industry=request.industry,
            industryDesc=request.industryDesc,
            useCase=request.useCase,
            useCaseDesc=request.useCaseDesc,
            supportedLanguages=request.supportedLanguages,
            sop=request.sop,
            questions=questions,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"sop-confirm failed: {type(e).__name__}: {e}")


@app.post("/parlantmanager/question-confirm", response_model=QuestionConfirmResponse)
async def question_confirm(request: QuestionConfirmRequest) -> QuestionConfirmResponse:
    try:
        business_desc = f"{(request.industry or '').strip()}。{(request.industryDesc or '').strip()}".strip("。 ").strip()
        business_scenario = f"{(request.useCase or '').strip()}。{(request.useCaseDesc or '').strip()}".strip("。 ").strip()
        if not (request.industryDesc or "").strip():
            raise ValueError("industryDesc must not be empty")
        if not (request.useCaseDesc or "").strip():
            raise ValueError("useCaseDesc must not be empty")
        if not (request.sop or "").strip():
            raise ValueError("sop must not be empty")
        if not request.questions:
            raise ValueError("questions must not be empty")

        final_sop = await run_step3_to_step9_and_get_final_sop(
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=request.supportedLanguages,
            agent_name=request.agentName,
            step1_main_sop_file=request.sop,
            questions=[item.model_dump() for item in request.questions],
            task_id=request.taskId,
            persist_artifacts=bool(request.persistArtifacts),
            debug_output_dir=(request.debugOutputDir or "").strip(),
        )
        return QuestionConfirmResponse(
            taskId=request.taskId,
            agentName=request.agentName,
            region=request.region,
            industry=request.industry,
            industryDesc=request.industryDesc,
            useCase=request.useCase,
            useCaseDesc=request.useCaseDesc,
            supportedLanguages=request.supportedLanguages,
            sop=request.sop,
            questions=request.questions,
            final_sop=final_sop,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"question-confirm failed: {type(e).__name__}: {e}")

