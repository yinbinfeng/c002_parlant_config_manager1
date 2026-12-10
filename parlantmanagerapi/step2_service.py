from __future__ import annotations

import argparse
import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List

from src.mining_agents.engine import build_core_engine
from src.mining_agents.utils.model_name_resolver import ensure_dotenv_loaded
from src.mining_agents.utils.language_utils import (
    contains_cjk_text,
    get_primary_language,
    normalize_language_token,
    uses_pipeline_llm_language_rewrite,
)
from src.mining_agents.utils.logger import logger
from src.mining_agents.utils.clarification_grounding import (
    ensure_every_question_has_answer,
    ground_prefilled_answer,
)
from src.mining_agents.utils.sop_document_parser import (
    missing_execution_content_nodes,
    parse_sop_document,
)
from src.mining_agents.utils.sop_source_completion import (
    build_source_completion_questions,
    build_unmaterialized_terminal_branch_questions,
    fill_source_completion_answers,
)
from .config_paths import describe_system_config_resolution, resolve_system_config_path

_MAX_ANSWER_CHARS = 100
_MAX_GAP_FILL_ROUNDS = 2
_NEAR_DUPLICATE_ANSWER_RATIO = 0.92


def _parse_requested_languages(raw: str) -> List[str]:
    """Preserve explicit extended language tags while normalizing known aliases."""
    requested: List[str] = []
    for part in str(raw or "").replace("，", ",").split(","):
        token = part.strip()
        if not token:
            continue
        language = normalize_language_token(token) or token
        if language not in requested:
            requested.append(language)
    return requested or ["zh-CN"]


def _build_step2_args(
    *,
    output_dir: str,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
) -> argparse.Namespace:
    config_path = resolve_system_config_path()
    logger.info("parlantmanager Step2 config resolution: %s", describe_system_config_resolution())

    return argparse.Namespace(
        business_desc=business_desc,
        business_scenario=business_scenario,
        step1_main_sop_file=step1_main_sop_file,
        excel_file=None,
        enable_private_data=False,
        output_dir=output_dir,
        config=str(config_path),
        env_file=None,
        execution_mode="pipeline",
        start_step=2,
        end_step=2,
        force_rerun=True,
        clean_output=False,
        max_parallel=1,
        verbose=False,
        debug=False,
        mode="real",
        skip_clarification=False,
        agent_name=agent_name,
        supported_languages=supported_languages,
    )


def _normalize_questions(
    raw_questions: List[Any],
    *,
    source_text: str = "",
    reference_text: str = "",
) -> List[Dict[str, str]]:
    """Keep only adequate source-grounded answers; leave gaps empty for LLM fill."""
    normalized: List[Dict[str, str]] = []
    seen = set()
    for item in raw_questions or []:
        if isinstance(item, dict):
            question = str(item.get("question", "")).strip()
            prefilled = str(
                item.get("answer") or item.get("suggested_answer") or item.get("suggestedAnswer") or ""
            ).strip()
        else:
            question = str(item).strip()
            prefilled = ""
        if not question:
            continue
        question = re.sub(r"^\s*(Q\d+[:：]|\d+[.)、]\s*)", "", question).strip()
        if not question or question in seen:
            continue
        seen.add(question)
        normalized.append(
            {
                "question": question,
                "answer": ground_prefilled_answer(
                    question,
                    prefilled,
                    source_text=source_text,
                    reference_text=reference_text,
                    allow_related_recommendation=False,
                ),
            }
        )
    completed = ensure_every_question_has_answer(
        normalized,
        source_text=source_text,
        reference_text=reference_text,
    )
    for item in completed:
        if _answer_repeats_unresolved_choice(
            item.get("question", ""), item.get("answer", ""), source_text
        ):
            item["answer"] = ""
    return completed


def _clip_answer(text: str, *, max_chars: int = _MAX_ANSWER_CHARS) -> str:
    value = str(text or "").strip()
    if len(value) <= max_chars:
        return value
    window = value[:max_chars]
    cut = max(window.rfind(ch) for ch in "；;。！？!?.,，、 ")
    if cut >= max_chars // 2:
        return window[:cut].rstrip("；;，,、 ")
    return window.rstrip()


def _answer_comparison_key(text: str) -> str:
    """Normalize punctuation and spacing before comparing answer content."""
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(text or "").casefold(), flags=re.UNICODE)


def _answer_repeats_unresolved_choice(question: str, answer: str, source: str) -> bool:
    """An unchanged 'A or B' source clause does not resolve a selection question."""
    prompt = str(question or "")
    response = str(answer or "")
    if not (
        prompt.count("什么情况下") >= 2
        or re.search(r"(?:如何|怎么|何时)(?:选择|决定|区分)", prompt)
    ):
        return False
    if "或" not in response or re.search(r"(?:如果|若|当|否则|优先|分别|时则|情况下)", response):
        return False
    key = _answer_comparison_key(response)
    return len(key) >= 8 and key in _answer_comparison_key(source)


def _answers_are_duplicates(left: str, right: str) -> bool:
    """Detect exact and near-identical answers across different questions."""
    left_key = _answer_comparison_key(left)
    right_key = _answer_comparison_key(right)
    if not left_key or not right_key:
        return False
    if left_key == right_key:
        return True

    shorter, longer = sorted((left_key, right_key), key=len)
    if len(shorter) < 12:
        return False
    if shorter in longer and len(shorter) / len(longer) >= 0.8:
        return True
    return SequenceMatcher(None, left_key, right_key).ratio() >= _NEAR_DUPLICATE_ANSWER_RATIO


def _clear_duplicate_answers(questions: List[Dict[str, str]]) -> List[int]:
    """Keep the first answer and reopen later duplicates for targeted filling."""
    accepted: List[str] = []
    cleared: List[int] = []
    for index, item in enumerate(questions):
        answer = str(item.get("answer") or "").strip()
        if not answer:
            continue
        if any(_answers_are_duplicates(answer, previous) for previous in accepted):
            item["answer"] = ""
            cleared.append(index)
            continue
        accepted.append(answer)
    return cleared


def _build_unresolved_answer(question: str) -> str:
    subject = re.sub(r"[？?。.!！]+$", "", str(question or "").strip())
    if not subject:
        return "SOP未明确，建议人工确认标准处理口径后再写入配置。"
    return _clip_answer(f"SOP未明确。请人工确认“{subject}”的标准处理口径后再写入配置。")


def _bracketed_source_questions(source_doc: Any) -> List[Dict[str, str]]:
    if getattr(source_doc, "parse_mode", "") != "bracketed_nodes":
        return []
    diagnostics = getattr(source_doc, "parse_diagnostics", {}) or {}
    nodes = {
        str(node.get("node_id") or ""): node
        for node in (getattr(source_doc, "nodes", None) or [])
        if isinstance(node, dict)
    }
    questions: List[str] = []
    for item in diagnostics.get("target_title_mismatches") or []:
        questions.append(
            f"节点{item['from']}把节点{item['target']}称为「{item['referenced_title']}」，"
            f"但其标题是「{item['actual_title']}」，应按哪个处理？"
        )
    for item in diagnostics.get("unresolved_targets") or []:
        questions.append(
            f"节点{item['from']}指向不存在的节点{item['target']}，实际应进入哪个节点？"
        )
    for item in diagnostics.get("unresolved_terminal_outcomes") or []:
        questions.append(
            f"节点{item['from']}出现「{item['condition']}」并执行处理后，"
            "应直接结束还是进入哪个收尾节点？"
        )
    for node_id in diagnostics.get("not_reachable_from_explicit_edges") or []:
        node = nodes.get(str(node_id)) or {}
        if node.get("is_end_state") is True:
            continue
        section = str(node.get("section_path") or node_id)
        questions.append(
            f"节点{section}「{node.get('node_name') or section}」应在什么条件下进入？"
        )
    return [
        {"question": question, "answer": "SOP未明确，需人工确认。"}
        for question in dict.fromkeys(questions)
    ][:3]


def _question_answer_text_matches_language(text: str, primary_language: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    language = str(primary_language or "zh-CN").strip().lower()
    has_han = bool(re.search(r"[\u4e00-\u9fff]", value))
    has_kana = bool(re.search(r"[\u3040-\u30ff]", value))
    has_hangul = bool(re.search(r"[\uac00-\ud7af]", value))
    if language.startswith("zh"):
        return has_han and not has_kana and not has_hangul
    if language.startswith("en") or language.startswith("es"):
        return not contains_cjk_text(value) and bool(
            re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]", value)
        )
    if language.startswith("ja"):
        return has_kana
    if language.startswith("ko"):
        return has_hangul
    return not contains_cjk_text(value)


def _literal_tokens(text: str) -> List[str]:
    return list(
        dict.fromkeys(
            re.findall(
                r"\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}|\d+(?:\.\d+)?%?",
                str(text or ""),
            )
        )
    )


async def _translate_question_answer_pairs(
    agent: Any,
    questions: List[Dict[str, str]],
    *,
    primary_language: str,
    max_attempts: int = 2,
) -> List[Dict[str, str]]:
    """Translate final API2 question-answer pairs without changing their mapping."""
    output = [dict(item) for item in questions]
    if not uses_pipeline_llm_language_rewrite(primary_language):
        return output
    if agent is None or not getattr(agent, "call_llm", None):
        raise RuntimeError(
            f"Step2 final question/answer translation requires an LLM agent for {primary_language}"
        )
    source = [dict(item) for item in questions]

    for attempt in range(1, max(1, max_attempts) + 1):
        pending_indexes = [
            index
            for index, item in enumerate(output)
            if not _question_answer_text_matches_language(
                str(item.get("question") or ""), primary_language
            )
            or not _question_answer_text_matches_language(
                str(item.get("answer") or ""), primary_language
            )
        ]
        if not pending_indexes:
            return output
        pending = [
            {
                "index": index,
                "question": source[index].get("question", ""),
                "answer": source[index].get("answer", ""),
            }
            for index in pending_indexes
        ]
        prompt = (
            "Translate every question and answer below into the requested target language.\n"
            f"Target language: {primary_language}\n"
            "Strict rules:\n"
            "- Preserve each index exactly and return one item for every input item.\n"
            "- Translate both question and answer completely; do not summarize, expand, or omit information.\n"
            "- Preserve all numbers, percentages, product names, quoted policy values, and {{variable}} references exactly.\n"
            "- Keep each answer paired with its original question and keep answers distinct across different questions.\n"
            "- Return JSON array only: [{\"index\":0,\"question\":\"...\",\"answer\":\"...\"}].\n\n"
            f"JSON:\n{json.dumps(pending, ensure_ascii=False, indent=2)}"
        )
        try:
            raw = await agent.call_llm(
                prompt,
                {
                    "ui_mode": True,
                    "task": "step2_final_question_answer_translation",
                    "primary_language": primary_language,
                    "attempt": attempt,
                },
            )
        except Exception as exc:
            logger.warning(
                "Step2 final question/answer translation attempt {} failed: {}: {}",
                attempt,
                type(exc).__name__,
                exc,
            )
            continue

        translated_by_index: Dict[int, Dict[str, str]] = {}
        for row in _extract_json_array(raw):
            if not isinstance(row, dict):
                continue
            try:
                index = int(row.get("index"))
            except (TypeError, ValueError):
                continue
            if index not in pending_indexes or index in translated_by_index:
                continue
            question = str(row.get("question") or "").strip()
            answer = str(row.get("answer") or "").strip()
            if not _question_answer_text_matches_language(
                question, primary_language
            ) or not _question_answer_text_matches_language(answer, primary_language):
                continue
            original_blob = (
                str(source[index].get("question") or "")
                + "\n"
                + str(source[index].get("answer") or "")
            )
            translated_blob = question + "\n" + answer
            if any(token not in translated_blob for token in _literal_tokens(original_blob)):
                continue
            translated_by_index[index] = {
                "question": question,
                "answer": answer,
            }

        accepted_answers = [
            str(item.get("answer") or "").strip()
            for index, item in enumerate(output)
            if index not in pending_indexes
            and str(item.get("answer") or "").strip()
        ]
        repaired = 0
        for index in pending_indexes:
            candidate = translated_by_index.get(index)
            if not candidate or any(
                _answers_are_duplicates(candidate["answer"], previous)
                for previous in accepted_answers
            ):
                continue
            output[index].update(candidate)
            accepted_answers.append(candidate["answer"])
            repaired += 1
        logger.info(
            "Step2 final question/answer translation target={} attempt={} repaired={} remaining={}",
            primary_language,
            attempt,
            repaired,
            len(pending_indexes) - repaired,
        )

    remaining = [
        index
        for index, item in enumerate(output)
        if not _question_answer_text_matches_language(
            str(item.get("question") or ""), primary_language
        )
        or not _question_answer_text_matches_language(
            str(item.get("answer") or ""), primary_language
        )
    ]
    if remaining:
        raise RuntimeError(
            "Step2 final question/answer translation incomplete for "
            f"{primary_language}: indexes={remaining}"
        )
    return output


def _extract_json_array(text: str) -> List[Any]:
    raw = str(text or "").strip()
    if not raw:
        return []
    candidates = [raw]
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.IGNORECASE)
    if fenced:
        candidates.insert(0, fenced.group(1).strip())
    start = raw.find("[")
    end = raw.rfind("]")
    if 0 <= start < end:
        candidates.append(raw[start : end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, list):
            return data
    return []


async def _fill_gap_answers_with_llm(
    agent: Any,
    questions: List[Dict[str, str]],
    *,
    procedure_text: str,
    reference_text: str,
    business_desc: str,
    business_scenario: str,
    primary_language: str = "zh-CN",
) -> List[Dict[str, str]]:
    """Fill answer gaps and reject answers duplicated across different questions."""
    output = [dict(item) for item in questions]
    cleared = _clear_duplicate_answers(output)
    if cleared:
        logger.warning(
            "Step2 reopened {} duplicate source/prefilled answers for targeted LLM fill: indexes={}",
            len(cleared),
            cleared,
        )
    if agent is None or not getattr(agent, "call_llm", None):
        return output

    procedure = (procedure_text or "").strip()
    reference = (reference_text or "").strip()
    if reference in {"", "无", "无。", "none", "N/A"}:
        reference = ""
    initial_gap_count = sum(1 for item in output if not str(item.get("answer") or "").strip())
    filled = 0
    duplicate_rejections = 0

    for round_number in range(1, _MAX_GAP_FILL_ROUNDS + 1):
        gap_indexes = [i for i, item in enumerate(output) if not str(item.get("answer") or "").strip()]
        if not gap_indexes:
            break
        gap_questions = [output[i]["question"] for i in gap_indexes]
        accepted_pairs = [
            {"question": item.get("question", ""), "answer": item.get("answer", "")}
            for item in output
            if str(item.get("answer") or "").strip()
        ]
        prompt = (
            "你是客服流程配置助手。下面这些问题在 SOP 原文中没有可直接引用的完整答案。\n"
            "请结合 SOP、业务描述与常识，为每个问题给出一条可人工审核的推荐答案。\n\n"
            "硬约束：\n"
            "1) 优先依据 SOP；原文未写明时给“建议做法”，不要编造具体内部金额/时限/系统名等硬指标；\n"
            "2) 每条 answer 不超过 100 个字符，只写能确定执行动作、客户反馈分支或下一去向的结论；\n"
            "3) 每个 answer 必须直接回答对应 question，并写明该问题特有的可观察条件或动作；不要复述整个 SOP；\n"
            "4) 禁止复用或轻微改写已有答案，也禁止为不同问题返回相同答案；\n"
            f"5) answer 必须使用目标语言 {primary_language or 'zh-CN'}；\n"
            "6) 只输出 JSON 数组，元素为 {\"question\":\"...\",\"answer\":\"...\"}，question 必须与输入完全一致。\n\n"
            f"业务描述：{business_desc or 'N/A'}\n"
            f"业务场景：{business_scenario or 'N/A'}\n\n"
            f"# Procedure\n{procedure[:6000]}\n\n"
            f"# Referance file\n{reference[:2000] or '无'}\n\n"
            "已有答案（禁止复用或近义改写）：\n"
            f"{json.dumps(accepted_pairs, ensure_ascii=False, indent=2)}\n\n"
            "待补充答案的问题：\n"
            f"{json.dumps(gap_questions, ensure_ascii=False, indent=2)}\n"
        )
        try:
            raw = await agent.call_llm(prompt, {"ui_mode": True})
        except Exception as exc:
            logger.warning("Step2 LLM gap-answer fill round {} failed: {}", round_number, exc)
            break

        parsed = _extract_json_array(raw)
        answer_by_question: Dict[str, str] = {}
        for item in parsed:
            if not isinstance(item, dict):
                continue
            question = str(item.get("question") or "").strip()
            answer = _clip_answer(str(item.get("answer") or "").strip())
            if question in gap_questions and answer:
                answer_by_question[question] = answer

        round_filled = 0
        accepted_answers = [
            str(item.get("answer") or "").strip()
            for item in output
            if str(item.get("answer") or "").strip()
        ]
        for index in gap_indexes:
            question = output[index]["question"]
            answer = answer_by_question.get(question) or ""
            if not answer:
                continue
            if _answer_repeats_unresolved_choice(question, answer, procedure):
                continue
            if any(_answers_are_duplicates(answer, previous) for previous in accepted_answers):
                duplicate_rejections += 1
                continue
            output[index]["answer"] = answer
            accepted_answers.append(answer)
            round_filled += 1
            filled += 1

        logger.info(
            "Step2 LLM gap-answer fill round {}: filled={} remaining={} duplicate_rejections={}",
            round_number,
            round_filled,
            sum(1 for item in output if not str(item.get("answer") or "").strip()),
            duplicate_rejections,
        )
        if round_filled == 0 and not parsed:
            break

    logger.info(
        "Step2 LLM filled {}/{} gap answers after deduplication (duplicate_rejections={})",
        filled,
        initial_gap_count,
        duplicate_rejections,
    )
    return output


async def run_step2_and_get_questions(
    *,
    business_desc: str,
    business_scenario: str,
    supported_languages: str,
    agent_name: str,
    step1_main_sop_file: str,
    agent_scenario: str = "",
) -> Dict[str, Any]:
    ensure_dotenv_loaded()

    with TemporaryDirectory(prefix="parlant_step2_") as tmp:
        args = _build_step2_args(
            output_dir=tmp,
            business_desc=business_desc,
            business_scenario=business_scenario,
            supported_languages=supported_languages,
            agent_name=agent_name,
            step1_main_sop_file=step1_main_sop_file,
        )
        step_manager, orchestrator = build_core_engine(
            config_path=str(Path(args.config)),
            output_dir=str(args.output_dir),
            mode=str(args.mode),
            max_parallel=int(args.max_parallel),
            debug_mode=bool(args.debug),
        )
        supported = _parse_requested_languages(
            getattr(args, "supported_languages", None)
        )
        primary = get_primary_language(supported)
        context: Dict[str, Any] = {
            "agent_scenario": agent_scenario,
            "business_desc": args.business_desc,
            "business_scenario": args.business_scenario or "",
            "step1_main_sop_file": args.step1_main_sop_file,
            "mock_mode": args.mode == "mock",
            "debug_mode": bool(args.debug),
            "force_rerun": bool(args.force_rerun),
            "skip_clarification": bool(args.skip_clarification),
            "agent_package_name": args.agent_name,
            "context_supported_languages": args.supported_languages,
            "supported_languages": supported,
            "primary_language": primary,
            # API/后台任务不应阻塞在人工确认 input()，统一走 UI 模式分支
            "ui_mode": True,
        }
        try:
            await step_manager.run_steps(start_step=2, end_step=2, context=context)
            questions = context.get("clarification_questions")
            sop_markdown = str(context.get("main_sop_markdown") or "")
            if isinstance(questions, list):
                source_doc = parse_sop_document(args.step1_main_sop_file)
                normalized = _normalize_questions(
                    questions,
                    source_text=source_doc.procedure_text,
                    reference_text=source_doc.reference_text,
                )
                existing_questions = {item["question"] for item in normalized}
                for gap in missing_execution_content_nodes(sop_markdown):
                    name = gap["node_name"]
                    question = f"在「{name}」中，具体要执行什么动作，什么结果表示完成？"
                    if name and question not in existing_questions:
                        normalized.append({"question": question, "answer": ""})
                        existing_questions.add(question)
                agent = orchestrator.agents.get("RequirementAnalyst")
                normalized = await _fill_gap_answers_with_llm(
                    agent,
                    normalized,
                    procedure_text=source_doc.procedure_text,
                    reference_text=source_doc.reference_text,
                    business_desc=str(args.business_desc or ""),
                    business_scenario=str(args.business_scenario or ""),
                    primary_language=primary,
                )
                source_completion = build_source_completion_questions(
                    args.step1_main_sop_file
                )
                source_completion = await fill_source_completion_answers(
                    agent,
                    source_completion,
                    procedure_text=source_doc.procedure_text,
                    reference_text=source_doc.reference_text,
                    business_desc=str(args.business_desc or ""),
                    business_scenario=str(args.business_scenario or ""),
                )
                if source_completion:
                    normalized = [*source_completion, *normalized]
                    logger.info(
                        "Step2 added source-completion questions: count={}",
                        len(source_completion),
                    )
                terminal_branch_questions = build_unmaterialized_terminal_branch_questions(
                    args.step1_main_sop_file,
                    sop_markdown,
                )
                if terminal_branch_questions:
                    existing_questions = {
                        str(item.get("question") or "").strip()
                        for item in normalized
                    }
                    additions = [
                        item
                        for item in terminal_branch_questions
                        if str(item.get("question") or "").strip()
                        not in existing_questions
                    ]
                    normalized.extend(additions)
                    if additions:
                        logger.info(
                            "Step2 exposed unmaterialized source terminal branches: count={}",
                            len(additions),
                        )
                existing_questions = {
                    str(item.get("question") or "").strip() for item in normalized
                }
                normalized.extend(
                    item
                    for item in _bracketed_source_questions(source_doc)
                    if item["question"] not in existing_questions
                )
                # 仍为空时明确标注对应缺口，避免不同问题共用无意义的统一答案。
                for item in normalized:
                    if not str(item.get("answer") or "").strip():
                        item["answer"] = _build_unresolved_answer(item.get("question", ""))
                normalized = await _translate_question_answer_pairs(
                    agent,
                    normalized,
                    primary_language=primary,
                )
                if normalized:
                    return {
                        "questions": normalized,
                        "sop_markdown": sop_markdown,
                    }
            raise RuntimeError("Step2 completed but questions missing in context")
        finally:
            try:
                await orchestrator.cleanup()
            except Exception:
                pass
