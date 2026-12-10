#!/usr/bin/env python3
"""Step 1: 需求澄清与人工确认"""

from pathlib import Path
from datetime import datetime
import asyncio
import sys
import re
from ..utils.logger import logger
from ..utils.language_utils import get_primary_language, parse_supported_languages
from ..utils.file_utils import write_json
from ..utils.sop_document_parser import parse_sop_document
from ..utils.clarification_answers_parser import (
    answers_document_to_flat_map,
    build_step2_clarification_answers_document,
    merge_flat_answers_into_document,
    parse_clarification_answers_from_markdown_file,
)


def _load_step1_main_sop_markdown(context: dict, output_dir: Path) -> str:
    """读取 Step1 人工确认后的 main_sop.md，供 Step2 问题生成使用。

    显式输入统一走 sop_document_parser（Procedure 文档 / Step1 markdown /
    @ 分隔 / 自由文字 / 文件路径），解析失败再回退到目录候选。
    """
    explicit_input = (context.get("step1_main_sop_file") or "").strip()
    if explicit_input:
        doc = parse_sop_document(explicit_input, title="# Step1 主SOP（API 注入文本解析）")
        if doc.normalized_markdown:
            context["sop_reference_text"] = doc.reference_text
            # 保留旧行为：显式输入为文件路径时记录 main_sop_file
            try:
                p = Path(explicit_input).resolve()
                if p.is_file():
                    context["main_sop_file"] = str(p)
            except Exception:
                pass
            logger.info(
                "Step2 使用显式传入的 step1_main_sop_file（格式={}，节点数={}，参考文本={}字符）",
                doc.source_format,
                len(doc.nodes),
                len(doc.reference_text),
            )
            return doc.normalized_markdown
        logger.warning("Step2 显式 step1_main_sop_file 未能解析出 SOP 节点，回退到目录候选")

    candidates = []
    output_base = context.get("output_base_dir")
    if output_base:
        candidates.append(Path(str(output_base)) / "step1_objective_alignment_main_sop" / "main_sop.md")
    candidates.append(output_dir.parent / "step1_objective_alignment_main_sop" / "main_sop.md")
    # 最后才回退到上下文显式路径，避免历史会话残留路径覆盖当前工作目录人工稿
    explicit = (context.get("main_sop_file") or "").strip()
    if explicit:
        candidates.append(Path(explicit))

    for p in candidates:
        try:
            rp = p.resolve()
            if rp.exists():
                text = rp.read_text(encoding="utf-8").strip()
                if text:
                    logger.info(f"Step2 使用 Step1 main_sop.md: {rp}")
                    return text
        except Exception:
            continue
    return ""


def _build_step2_research_queries(business_desc: str, business_scenario: str) -> list[str]:
    """基于业务描述与场景动态生成 Step2 Deep Research 查询，避免行业硬编码。"""
    desc = " ".join((business_desc or "").split())
    scenario = " ".join((business_scenario or "").split())
    merged = f"{desc} {scenario}".strip()

    industry_keywords = []
    industry_patterns = [
        (r"保险|insurance", "保险"),
        (r"银行|bank", "银行"),
        (r"医疗|hospital|health", "医疗"),
        (r"电商|e-?commerce|shopping", "电商"),
        (r"教育|education|school", "教育"),
        (r"旅游|travel|hotel", "旅游"),
        (r"金融|finance|loan|credit", "金融"),
        (r"物流|logistics|delivery", "物流"),
        (r"汽车|auto|car", "汽车"),
    ]
    for pattern, keyword in industry_patterns:
        if re.search(pattern, merged, re.IGNORECASE):
            industry_keywords.append(keyword)

    scenario_keywords = []
    scenario_patterns = [
        (r"外呼|outbound|电话营销", "外呼营销"),
        (r"客服|customer service|客户服务", "客服"),
        (r"投诉|complaint", "投诉处理"),
        (r"挽留|retention|挽回", "挽留"),
        (r"续保|renewal", "续保"),
        (r"理赔|claim", "理赔"),
        (r"预约|appointment|booking|试驾", "预约"),
        (r"咨询|consultation|inquiry", "咨询"),
        (r"贷款|loan|提额|授信", "贷款授信"),
    ]
    for pattern, keyword in scenario_patterns:
        if re.search(pattern, merged, re.IGNORECASE):
            scenario_keywords.append(keyword)

    industry_str = " ".join(industry_keywords) if industry_keywords else "通用行业"
    scenario_str = " ".join(scenario_keywords) if scenario_keywords else "通用客服场景"

    return [
        f"{industry_str} {scenario_str} 合规要求 禁止用语 信息披露 关键点 {merged}",
        f"{industry_str} {scenario_str} 话术最佳实践 状态识别 意图判定 {merged}",
        f"{industry_str} {scenario_str} 主流程阶段划分 退出条件 风险控制 {merged}",
    ]


def _extract_main_sop_nodes_seed(main_sop_markdown: str) -> list[dict]:
    """在 Step2 侧提取节点种子，避免后续 Agent 误用历史上下文。"""
    nodes = []
    title = ""
    node_name = ""
    node_id = ""
    node_key_info = ""
    for raw in (main_sop_markdown or "").splitlines():
        s = raw.strip()
        if s.startswith("## "):
            if node_id:
                nodes.append(
                    {
                        "title": title,
                        "node_name": node_name,
                        "node_id": node_id,
                        "node_key_info": node_key_info,
                    }
                )
            title = s[3:].strip()
            node_name = ""
            node_id = ""
            node_key_info = ""
            continue
        if s.startswith("- node_name:"):
            node_name = s.split(":", 1)[1].strip()
            continue
        if s.startswith("- node_id:"):
            node_id = s.split(":", 1)[1].strip().strip("`").strip()
            continue
        if s.startswith("- node_key_info:"):
            node_key_info = s.split(":", 1)[1].strip()
            continue
    if node_id:
        nodes.append(
            {
                "title": title,
                "node_name": node_name,
                "node_id": node_id,
                "node_key_info": node_key_info,
            }
        )
    return [n for n in nodes if n.get("node_id")]


async def requirement_clarification_handler(context, orchestrator):
    """需求澄清与人工确认"""
    from ..agents.requirement_analyst_agent import RequirementAnalystAgent
    
    logger.info("Starting Requirement Clarification...")
    
    # 若显式跳过澄清，则不生成澄清问题（与新流程规范一致）
    if bool(context.get("skip_clarification", False)):
        output_dir = Path(context.get("output_dir", "./output/requirement_clarification"))
        output_dir.mkdir(parents=True, exist_ok=True)
        step_prefix = "step2"
        clarification_questions_file = output_dir / f"{step_prefix}_clarification_questions.md"
        clarification_answers_file = output_dir / f"{step_prefix}_clarification_answers.json"
        clarification_questions_file.write_text("# 待澄清问题\n\n已跳过澄清，不生成问题。\n", encoding="utf-8")
        bd0 = (context.get("business_desc") or "").strip()
        write_json({"questions": [], "business_desc": bd0}, str(clarification_answers_file))
        user_feedback_file = output_dir / "user_feedback.md"
        user_feedback_file.write_text(
            "# 用户反馈\n\n"
            f"- 时间: {datetime.now().isoformat()}\n"
            "- 确认状态: skipped\n"
            "- 说明: 通过 --skip-clarification 跳过澄清问题生成与回答环节。\n",
            encoding="utf-8",
        )
        context["clarification_questions"] = []
        context["clarification_answers"] = {}
        return {
            "clarification_questions": [],
            "clarification_answers": {},
            "clarification_questions_file": str(clarification_questions_file),
            "clarification_answers_file": str(clarification_answers_file),
            "user_confirmation": "skipped",
            "use_clarification": False,
            "output_files": [str(clarification_questions_file), str(clarification_answers_file), str(user_feedback_file)],
        }

    # 初始化 Agent
    agent = await orchestrator.initialize_agent(
        agent_type="RequirementAnalystAgent",
        agent_name="RequirementAnalyst"
    )
    
    # Step2: 强制调用 Deep Research，用于生成更贴近业务的澄清问题（若工具可用）
    output_dir = Path(context.get("output_dir", "./output/requirement_clarification"))
    output_dir.mkdir(parents=True, exist_ok=True)

    mock_mode = context.get("mock_mode", True)
    deep_research_tool = (
        orchestrator.get_tool("deep_research")
        if hasattr(orchestrator, "list_tools") and "deep_research" in (orchestrator.list_tools() or [])
        else None
    )
    research_results = {}
    if deep_research_tool:
        try:
            business_desc = (context.get("business_desc") or "").strip()
            business_scenario = (context.get("business_scenario") or "").strip()
            query_templates = _build_step2_research_queries(business_desc, business_scenario)
            deep_research_cfg = ((context.get("config") or {}).get("deep_research") or {})
            # Step1 默认只执行 1 条查询，避免串行多轮导致耗时过长。
            step1_query_count = int(deep_research_cfg.get("step1_query_count", 1))
            step1_query_count = max(1, min(step1_query_count, len(query_templates)))
            queries = query_templates[:step1_query_count]
            # DeepResearchAgent 非并发安全，默认串行；可按配置启用小并发（建议 <= 2）。
            max_parallel = int(deep_research_cfg.get("step1_max_parallel_queries", 1))
            max_parallel = max(1, min(max_parallel, len(queries)))
            semaphore = asyncio.Semaphore(max_parallel)

            async def _run_query(idx: int, q: str):
                async with semaphore:
                    try:
                        rep = await deep_research_tool.search(
                            q,
                            audit_output_dir=str(output_dir),
                            caller_agent="Step2_RequirementClarification",
                            query_tag=f"step2_q{idx}",
                        )
                        return idx, q, rep, None
                    except Exception as e:
                        return idx, q, None, e

            reports = await asyncio.gather(
                *[_run_query(idx, q) for idx, q in enumerate(queries, start=1)],
                return_exceptions=False,
            )
            reports_dir = output_dir / "step2_research_reports"
            reports_dir.mkdir(parents=True, exist_ok=True)

            for idx, q, rep, err in reports:
                if err is not None:
                    logger.warning(f"Deep Research failed for query[{idx}]: {q}. err={err}")
                    research_results[f"q{idx}"] = {"query": q, "error": str(err), "report_path": None}
                    continue
                fp = reports_dir / f"report_{idx:02d}.md"
                fp.write_text(str(rep), encoding="utf-8")
                research_results[f"q{idx}"] = {"query": q, "report_path": str(fp), "excerpt": str(rep)[:1200]}
        except Exception as e:
            import traceback

            logger.warning(f"Deep Research execution failed in Step2: {e}")
            logger.warning(f"Traceback: {traceback.format_exc()}")

    main_sop_markdown = _load_step1_main_sop_markdown(context, output_dir)
    # 无层级格式 Procedure 才走 LLM 骨架；有编号/层级则保留确定性解析结果
    explicit_sop = (context.get("step1_main_sop_file") or "").strip()
    if explicit_sop and not mock_mode and agent is not None:
        try:
            from ..utils.sop_llm_skeleton import maybe_plan_flat_sop_markdown

            planning_agent = agent
            source_doc = parse_sop_document(explicit_sop)
            from ..utils.sop_llm_skeleton import should_plan_sop_skeleton_via_llm

            if source_doc.parse_mode == "inline_flow" or should_plan_sop_skeleton_via_llm(source_doc):
                try:
                    planning_agent = await orchestrator.initialize_agent(
                        agent_type="GlobalRulesAgent",
                        agent_name=(
                            "InlineFlowTopologyPlanner"
                            if source_doc.parse_mode == "inline_flow"
                            else "SopSkeletonPlanner"
                        ),
                    )
                    logger.info(
                        "Step2 使用独立 SOP 规划 Agent: parse_mode=%s",
                        source_doc.parse_mode,
                    )
                except Exception as planner_exc:
                    planning_agent = None
                    logger.warning(
                        "Step2 SOP 规划 Agent 初始化失败，保留确定性来源单元: %s",
                        planner_exc,
                    )

            planned_md, planned_doc, used_llm = await maybe_plan_flat_sop_markdown(
                explicit_sop,
                agent=planning_agent,
                title="# Step1 主SOP（API 注入文本解析）",
                business_desc=str(context.get("business_desc") or ""),
                business_scenario=str(context.get("business_scenario") or ""),
                context={"mock_mode": False},
                mock_mode=False,
            )
            _plan_diag = (planned_doc.parse_diagnostics or {}) if planned_doc else {}
            _topology_lock = bool(
                _plan_diag.get("named_flat_lock")
                or _plan_diag.get("flat_compiler_lock")
                or _plan_diag.get("flat_source_lock")
            )
            if (used_llm or _topology_lock) and planned_md:
                main_sop_markdown = planned_md
                context["sop_reference_text"] = planned_doc.reference_text
                context["sop_llm_skeleton_used"] = bool(used_llm)
                logger.info(
                    f"Step2 SOP 已完成结构规划：parse_mode={planned_doc.parse_mode} "
                    f"nodes={len(planned_doc.nodes)} used_llm={used_llm} "
                    f"topology_lock={_topology_lock}"
                )
        except Exception as e:
            logger.warning(f"Step2 LLM SOP 骨架规划异常，使用确定性解析结果: {e}")

    if main_sop_markdown:
        nodes_seed = _extract_main_sop_nodes_seed(main_sop_markdown)
        context["main_sop_markdown"] = main_sop_markdown
        context["main_sop_nodes_seed"] = nodes_seed
        logger.info("Step2 已加载 Step1 main_sop.md（用于澄清问题生成）")
        if nodes_seed:
            logger.info(f"Step2 main_sop 节点首项: {nodes_seed[0]}")
    else:
        logger.warning("Step2 未找到可用的 Step1 main_sop.md，澄清问题将仅基于业务描述与研究结果")

    # 执行 Agent（将研究结果注入，便于基于 Deep Research 产出澄清问题）
    raw_sup = context.get("context_supported_languages")
    sup_raw_str = raw_sup.strip() if isinstance(raw_sup, str) else ""
    sup_list_ctx = context.get("supported_languages")
    supported_languages_eff: list[str]
    if isinstance(sup_list_ctx, list) and sup_list_ctx:
        supported_languages_eff = list(sup_list_ctx)
    else:
        supported_languages_eff = parse_supported_languages(sup_raw_str or "zh-CN")
    primary_eff = context.get("primary_language") or get_primary_language(supported_languages_eff)

    result = await orchestrator.execute_agent(
        agent_name="RequirementAnalyst",
        task="分析需求并生成澄清问题，包含结构化需求规格说明",
        context={
            "business_desc": context.get("business_desc", ""),
            "business_scenario": context.get("business_scenario", ""),
            "step1_main_sop_file": context.get("step1_main_sop_file", ""),
            "mock_mode": context.get("mock_mode", True),
            "output_dir": str(output_dir),
            "step_num": context.get("step_num"),
            "research_results": research_results,
            "main_sop_markdown": main_sop_markdown,
            "main_sop_nodes_seed": context.get("main_sop_nodes_seed", []),
            "sop_reference_text": context.get("sop_reference_text", ""),
            "context_supported_languages": sup_raw_str if sup_raw_str else raw_sup if isinstance(raw_sup, str) else "",
            "supported_languages": supported_languages_eff,
            "primary_language": primary_eff,
        },
    )
    
    # 保存结果到上下文，供后续步骤使用
    clarification_questions = result.get("questions", [])
    context["clarification_questions"] = clarification_questions
    context["requirement_output"] = result
    context["structured_requirements"] = result.get("structured_requirements", {})
    
    # 保存输出文件：固定使用 step2 前缀，与步骤编号一致，便于人工在约定目录中查找与编辑
    step_prefix = "step2"
    clarification_questions_file = output_dir / f"{step_prefix}_clarification_questions.md"
    structured_requirements_file = output_dir / f"{step_prefix}_structured_requirements.md"

    # 说明：
    # - RequirementAnalystAgent 自身会在 output_dir 下写入 `step2_clarification_questions.md`。
    # - 这里避免在缺少 markdown 字段时用兜底内容覆盖掉 Agent 已生成的文件。
    if not clarification_questions_file.exists():
        questions_lines = ["# 待澄清问题", ""]
        if clarification_questions:
            for q in clarification_questions:
                qid = q.get("id", "")
                qq = q.get("question", "")
                cat = q.get("category", "")
                pr = q.get("priority", "")
                questions_lines.extend(
                    [
                        f"## {qid}: {qq}",
                        "",
                        f"- 类别: `{cat}`",
                        f"- 优先级: `{pr}`",
                        "",
                        "### 您的回答",
                        "",
                        "```",
                        "（请填写）",
                        "```",
                        "",
                        "---",
                        "",
                    ]
                )
        else:
            questions_lines.append("暂无问题")
        with open(clarification_questions_file, "w", encoding="utf-8") as f:
            f.write("\n".join(questions_lines))

    # 结构化需求：如果 Agent 未提供，则生成最小可用版本，确保后续步骤有输入
    should_write_structured = not structured_requirements_file.exists()
    if structured_requirements_file.exists():
        try:
            existing = structured_requirements_file.read_text(encoding="utf-8").strip()
            if existing in {"# 结构化需求\n\n暂无需求", "# 结构化需求\n\n暂无需求\n", "# 结构化需求", "暂无需求"}:
                should_write_structured = True
        except Exception:
            # 读取失败时不覆盖，避免误伤
            should_write_structured = False

    if should_write_structured:
        business_desc = (context.get("business_desc") or "").strip()
        sr_lines = [
            "# 结构化需求",
            "",
            "## 业务描述（原文）",
            "",
            business_desc or "（未提供）",
            "",
            "## 目标与范围",
            "",
            "- 主要目标: （待补充）",
            "- 适用范围/边界: （待补充）",
            "",
            "## 关键场景（初版）",
            "",
            "- 场景: （请基于业务描述补充具体业务场景）",
            "- 触发: （请补充用户进入该场景的可观测触发条件）",
            "- 目标: （请补充本场景需要达成的业务目标与完成标准）",
            "",
            "## 合规与约束",
            "",
            "- 行业合规: （待补充具体条款/禁语/必须告知事项）",
            "- 隐私与数据: （待补充）",
            "",
            "## 待澄清问题（引用）",
            "",
        ]
        if clarification_questions:
            for q in clarification_questions:
                sr_lines.append(f"- {q.get('id', '')}: {q.get('question', '')}")
        else:
            sr_lines.append("- （无）")
        sr_lines.append("")
        with open(structured_requirements_file, "w", encoding="utf-8") as f:
            f.write("\n".join(sr_lines))

    # 与 step2_questions.json 同构的答案模板（多 answer 字段，默认占位文案供人工替换）
    bd_for_answers = (context.get("business_desc") or "").strip()
    questions_json_path = output_dir / "step2_questions.json"
    answers_path = output_dir / "step2_clarification_answers.json"
    answers_document = build_step2_clarification_answers_document(
        questions_json_path=questions_json_path,
        questions_fallback=clarification_questions,
        business_desc=bd_for_answers,
    )
    write_json(answers_document, str(answers_path))
    
    # Human-in-the-Loop 人工确认
    logger.info("\n" + "=" * 60)
    logger.info("需求澄清完成！")
    logger.info("=" * 60)
    logger.info(f"已生成问题清单：{clarification_questions_file.absolute()}")
    logger.info(f"已生成结构化需求：{structured_requirements_file.absolute()}")
    logger.info("")
    
    # UI 模式：不在 Step 1 内阻塞等待人工确认，交由上层（如 Streamlit UI）收集回答后再继续。
    if bool(context.get("ui_mode", False)):
        confirmation_status = "pending"
        use_clarification = False
        feedback_text = "UI 模式：等待用户在界面中完成澄清后再继续执行。"

        user_feedback_file = output_dir / "user_feedback.md"
        with open(user_feedback_file, "w", encoding="utf-8") as f:
            f.write(
                "# 用户反馈\n\n"
                f"- 时间: {datetime.now().isoformat()}\n"
                f"- 确认状态: {confirmation_status}\n"
                f"- 说明: {feedback_text}\n"
            )

        result["clarification_questions"] = clarification_questions
        result["clarification_questions_file"] = str(clarification_questions_file)
        result["structured_requirements_file"] = str(structured_requirements_file)
        result["user_confirmation"] = confirmation_status
        result["use_clarification"] = use_clarification
        result["clarification_answers"] = {}
        result["clarification_answers_file"] = str(answers_path)
        result["output_files"] = [
            str(clarification_questions_file),
            str(structured_requirements_file),
            str(answers_path),
            str(user_feedback_file),
        ]
        return result

    # CLI 跳过澄清等待：前置分支已直接返回，这里仅保留兼容说明
    if bool(context.get("skip_clarification", False)):
        confirmation_status = "skipped"
        use_clarification = False
        feedback_text = "通过 --skip-clarification 参数跳过澄清等待环节，继续执行后续步骤（仍生成澄清问题，但不注入后续提示词）。"

        user_feedback_file = output_dir / "user_feedback.md"
        with open(user_feedback_file, "w", encoding="utf-8") as f:
            f.write(
                "# 用户反馈\n\n"
                f"- 时间: {datetime.now().isoformat()}\n"
                f"- 确认状态: {confirmation_status}\n"
                f"- 说明: {feedback_text}\n"
            )
        logger.info(f"用户反馈已保存：{user_feedback_file}")
        logger.info(feedback_text)

        result["clarification_questions"] = clarification_questions
        result["clarification_questions_file"] = str(clarification_questions_file)
        result["structured_requirements_file"] = str(structured_requirements_file)
        result["user_confirmation"] = confirmation_status
        result["use_clarification"] = use_clarification
        result["clarification_answers"] = {}
        result["clarification_answers_file"] = str(answers_path)
        result["output_files"] = [
            str(clarification_questions_file),
            str(structured_requirements_file),
            str(answers_path),
            str(user_feedback_file),
        ]
        return result
    
    # 等待用户在命令行确认：yes/no；超时则自动跳过澄清
    if True:
        timeout_minutes = (
            (((context.get("config") or {}).get("human_in_loop") or {}).get("clarification_timeout_minutes"))
            or 30
        )
        timeout_seconds = int(timeout_minutes) * 60

        logger.info("请在问题清单中补充/修改答案，然后在命令行输入 yes/no。")
        logger.info(f"- yes: 已完成澄清，后续步骤将使用澄清内容")
        logger.info(f"- no : 跳过澄清，后续步骤不使用澄清内容")
        logger.info(f"- 超时({timeout_minutes}分钟): 自动跳过澄清")

        # 非交互式运行（例如自动化/管道/IDE 后台运行）时，默认继续执行，避免卡死在 input()
        if not sys.stdin.isatty():
            user_confirmation = "timeout"
            logger.info("检测到非交互式环境，默认跳过澄清注入（use_clarification=false）并继续执行。")
        else:
            user_confirmation = None
            try:
                user_confirmation = await asyncio.wait_for(
                    asyncio.to_thread(input, "确认继续执行？(yes/no): "),
                    timeout=timeout_seconds,
                )
            except asyncio.TimeoutError:
                user_confirmation = "timeout"

        normalized = (user_confirmation or "").strip().lower()
        if normalized in {"y", "yes"}:
            confirmation_status = "yes"
            use_clarification = True
            feedback_text = "用户确认已完成澄清，继续执行后续步骤，并使用澄清内容。"
        elif normalized in {"n", "no"}:
            confirmation_status = "no"
            use_clarification = False
            feedback_text = "用户选择跳过澄清，继续执行后续步骤，不使用澄清内容。"
        else:
            confirmation_status = "timeout"
            use_clarification = False
            feedback_text = "用户未在超时时间内确认，系统自动跳过澄清并继续执行后续步骤。"

        clarification_answers_file = answers_path
        if use_clarification:
            parsed_flat = parse_clarification_answers_from_markdown_file(clarification_questions_file)
            answers_document = merge_flat_answers_into_document(answers_document, parsed_flat)
            write_json(answers_document, str(clarification_answers_file))
            clarification_answers = answers_document_to_flat_map(answers_document)
            context["clarification_answers"] = clarification_answers
            logger.info(
                f"已从 {clarification_questions_file.name} 解析澄清回答 {len(clarification_answers)} 条，已写入 {clarification_answers_file.name}"
            )
        else:
            context["clarification_answers"] = {}

        # 记录反馈
        user_feedback_file = output_dir / "user_feedback.md"
        with open(user_feedback_file, 'w', encoding='utf-8') as f:
            f.write(
                "# 用户反馈\n\n"
                f"- 时间: {datetime.now().isoformat()}\n"
                f"- 确认状态: {confirmation_status}\n"
                f"- 说明: {feedback_text}\n"
            )
        logger.info(f"用户反馈已保存：{user_feedback_file}")
    
    logger.info(f"Requirement clarification completed. Output files: {clarification_questions_file}, {structured_requirements_file}, {user_feedback_file}")
    
    # 在返回的结果中包含文件路径
    result["clarification_questions"] = clarification_questions
    result["clarification_questions_file"] = str(clarification_questions_file)
    result["structured_requirements_file"] = str(structured_requirements_file)
    result["user_confirmation"] = confirmation_status
    result["use_clarification"] = use_clarification
    result["clarification_answers"] = context.get("clarification_answers", {})
    result["clarification_answers_file"] = str(clarification_answers_file)
    result["output_files"] = [str(clarification_questions_file), str(structured_requirements_file), str(user_feedback_file)]
    result["output_files"].append(str(clarification_answers_file))
    
    return result
