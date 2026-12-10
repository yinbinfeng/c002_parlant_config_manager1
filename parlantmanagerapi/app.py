from __future__ import annotations

import json
import time
import traceback
from pathlib import Path
from typing import Any, Dict
from uuid import uuid4

from fastapi import FastAPI, HTTPException

from src.mining_agents.utils.logger import configure_logging, logger
from src.mining_agents.utils.model_name_resolver import ensure_dotenv_loaded

from .models import (
    CreateAgentRequest,
    CreateAgentResponse,
    QuestionConfirmRequest,
    QuestionConfirmResponse,
    SopConfirmRequest,
    SopConfirmResponse,
)
from .step1_service import run_step1_and_get_sop
from .step2_service import run_step2_and_get_questions
from .step3_service import (
    run_step3_to_step9_and_get_final_sop,
)


app = FastAPI(title="Parlant Manager API")


def _log_production_gate_status(gate: Any) -> None:
    """记录发布门禁结论，但不因此隐藏已生成内容。"""
    if isinstance(gate, dict) and gate.get("productionReady") is True:
        return
    safe_gate = (
        gate
        if isinstance(gate, dict)
        else {
            "productionReady": False,
            "productionReadyReasons": ["production gate is missing"],
        }
    )
    logger.warning(
        "question-confirm returning generated content with productionReady=false: {}",
        json.dumps(safe_gate, ensure_ascii=False, default=str)[:3000],
    )


def _log_api_request(api_name: str, payload: Dict[str, Any]) -> None:
    """只记录请求形状和文本长度，避免将 SOP 与回答写入运行日志。"""
    # logger 模块 import 时会 remove 默认 sink；须先 configure，否则 info 会被静默丢弃
    configure_logging(level="INFO")
    logger.info(
        "API request [{}] task_id={} agent_scenario={} sop_chars={} sop_markdown_chars={} "
        "question_count={} industry_desc_present={} use_case_desc_present={}",
        api_name,
        payload.get("taskId", ""),
        payload.get("agentScenario", ""),
        len(str(payload.get("sop") or "")),
        len(str(payload.get("sopMarkdown") or "")),
        len(payload.get("questions") or []),
        bool(str(payload.get("industryDesc") or "").strip()),
        bool(str(payload.get("useCaseDesc") or "").strip()),
    )


@app.on_event("startup")
async def _load_env_on_startup() -> None:
    """进程启动时加载项目根 .env，统一 QWEN_MODEL_NAME / OPENAI_* 等变量。"""
    ensure_dotenv_loaded()
    configure_logging(level="INFO")
    logger.info("Parlant Manager API startup: request logging enabled")


@app.api_route("/", methods=["GET", "POST"])
async def index() -> Dict[str, str]:
    return {"result": "OK"}

@app.post("/parlantmanager/create-agent", response_model=CreateAgentResponse)
async def create_agent(request: CreateAgentRequest) -> CreateAgentResponse:
    try:
        # 直连映射：将 industry/useCase 拼入 Step1 输入语义
        business_desc = f"{(request.industry or '').strip()}。{(request.industryDesc or '').strip()}".strip("。 ").strip()
        business_scenario = f"{(request.useCase or '').strip()}。{(request.useCaseDesc or '').strip()}".strip("。 ").strip()
        if not (request.industryDesc or "").strip():
            raise HTTPException(status_code=422, detail="industryDesc must not be empty")
        if not (request.useCaseDesc or "").strip():
            raise HTTPException(status_code=422, detail="useCaseDesc must not be empty")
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
    except HTTPException:
        raise
    except Exception as e:
        logger.error("create-agent failed error_type={}", type(e).__name__)
        raise HTTPException(status_code=500, detail="create-agent failed") from e


@app.post("/parlantmanager/sop-confirm", response_model=SopConfirmResponse)
async def sop_confirm(request: SopConfirmRequest) -> SopConfirmResponse:
    _log_api_request("sop-confirm", request.model_dump())
    started = time.monotonic()
    try:
        business_desc = f"{(request.industry or '').strip()}。{(request.industryDesc or '').strip()}".strip("。 ").strip()
        business_scenario = f"{(request.useCase or '').strip()}。{(request.useCaseDesc or '').strip()}".strip("。 ").strip()
        if not (request.industryDesc or "").strip():
            raise HTTPException(status_code=422, detail="industryDesc must not be empty")
        if not (request.useCaseDesc or "").strip():
            raise HTTPException(status_code=422, detail="useCaseDesc must not be empty")
        if not (request.sop or "").strip():
            raise HTTPException(status_code=422, detail="sop must not be empty")

        from src.mining_agents.utils.sop_document_parser import (
            promote_thin_procedure_from_reference,
        )

        normalized_sop, promoted = promote_thin_procedure_from_reference(request.sop)
        if promoted:
            logger.info(
                "sop-confirm: Procedure 过短/为空，已用 Referance file 回填 Procedure "
                "(procedure_chars_before<5, reference_promoted=true)"
            )

        step2_result = await run_step2_and_get_questions(
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=request.supportedLanguages,
            agent_name=request.agentName,
            step1_main_sop_file=normalized_sop,
            agent_scenario=request.agentScenario,
        )
        sop_markdown = step2_result.get("sop_markdown", "")
        response = SopConfirmResponse(
            taskId=request.taskId,
            agentName=request.agentName,
            agentScenario=request.agentScenario,
            region=request.region,
            industry=request.industry,
            industryDesc=request.industryDesc,
            useCase=request.useCase,
            useCaseDesc=request.useCaseDesc,
            supportedLanguages=request.supportedLanguages,
            sop=normalized_sop,
            questions=step2_result["questions"],
            sopMarkdown=sop_markdown,
        )
        logger.info(
            "sop-confirm completed task_id={} duration_ms={} question_count={} sop_markdown_chars={}",
            request.taskId,
            int((time.monotonic() - started) * 1000),
            len(response.questions),
            len(sop_markdown),
        )
        return response
    except HTTPException:
        raise
    except Exception as e:
        from src.mining_agents.utils.sop_llm_skeleton import SopSkeletonQualityError

        frames = traceback.extract_tb(e.__traceback__)
        location = " > ".join(
            f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
            for frame in frames[-6:]
        )
        logger.error(
            "sop-confirm failed task_id={} duration_ms={} error_type={} traceback_location={}",
            request.taskId,
            int((time.monotonic() - started) * 1000),
            type(e).__name__,
            location,
        )
        if isinstance(e, SopSkeletonQualityError):
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "sop_skeleton_quality_failed",
                    "quality": e.quality,
                },
            ) from e
        detail = str(e)
        low = detail.lower()
        if "connection error" in low or "apiconnectionerror" in low or "connecterror" in low:
            raise HTTPException(
                status_code=503,
                detail=(
                    "sop-confirm failed: LLM gateway unreachable (Connection error). "
                    "请检查网络/VPN、OPENAI_BASE_URL 与 OPENAI_API_KEY 是否可用后重试。"
                ),
            ) from e
        raise HTTPException(status_code=500, detail="sop-confirm failed") from e


@app.post("/parlantmanager/question-confirm", response_model=QuestionConfirmResponse)
async def question_confirm(request: QuestionConfirmRequest) -> QuestionConfirmResponse:
    _log_api_request("question-confirm", request.model_dump())
    try:
        if (request.debugOutputDir or "").strip():
            raise HTTPException(
                status_code=422,
                detail="debugOutputDir is no longer accepted; artifacts use a server-managed directory",
            )
        if request.confirmedVariables is not None or request.confirmedInputDigest is not None:
            raise HTTPException(
                status_code=422,
                detail="confirmedVariables and confirmedInputDigest are retired; API3 generates variables from SOP",
            )
        confirmed_sop = (request.sopMarkdown or "").strip() or request.sop
        business_desc = f"{(request.industry or '').strip()}。{(request.industryDesc or '').strip()}".strip("。 ").strip()
        business_scenario = f"{(request.useCase or '').strip()}。{(request.useCaseDesc or '').strip()}".strip("。 ").strip()
        if not (request.industryDesc or "").strip():
            raise HTTPException(status_code=422, detail="industryDesc must not be empty")
        if not (request.useCaseDesc or "").strip():
            raise HTTPException(status_code=422, detail="useCaseDesc must not be empty")
        if not (confirmed_sop or "").strip():
            raise HTTPException(status_code=422, detail="sop must not be empty")
        if not request.questions:
            raise HTTPException(status_code=422, detail="questions must not be empty")

        # API3 receives confirmed answers. Their semantic normalization has one
        # owner inside step3_service; the HTTP boundary passes them losslessly.
        questions_payload = [item.model_dump() for item in request.questions]

        final_sop, gate = await run_step3_to_step9_and_get_final_sop(
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=request.supportedLanguages,
            agent_name=request.agentName,
            agent_id=request.taskId,
            agent_scenario=request.agentScenario,
            step1_main_sop_file=confirmed_sop,
            source_sop_text=request.sop,
            questions=questions_payload,
            task_id=request.taskId,
            persist_artifacts=bool(request.persistArtifacts),
            industry=request.industry,
            industry_desc=request.industryDesc,
            use_case=request.useCase,
            use_case_desc=request.useCaseDesc,
            region=request.region,
            sop_structure_mode=request.sopStructureMode,
        )
        _log_production_gate_status(gate)
        return QuestionConfirmResponse(
            taskId=request.taskId,
            agentName=request.agentName,
            agentScenario=request.agentScenario,
            region=request.region,
            industry=request.industry,
            industryDesc=request.industryDesc,
            useCase=request.useCase,
            useCaseDesc=request.useCaseDesc,
            supportedLanguages=request.supportedLanguages,
            sop=confirmed_sop,
            questions=questions_payload,
            final_sop=final_sop,
            gate=gate,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error("question-confirm failed error_type={}", type(e).__name__)
        raise HTTPException(status_code=500, detail="question-confirm failed") from e

