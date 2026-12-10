import json

from json_repair import repair_json
from .base_agent import BaseAgent
from ..utils.business_context import apply_business_placeholders, placeholder_business_scenario
from ..utils.prefetched_research import ANTI_REACT_PLACEHOLDER_GUARD, truncate_research_text


CANNED_RESPONSE_CONTENT_RULE = (
    "\n\n【Canned Response 内容语义（必须遵守）】\n"
    "1) agent_canned_responses[].content 必须是客户可直接听到/看到的完整话术模板，不是内部执行指令。\n"
    "2) 严禁把 guideline.action 原样复制到 canned_response.content。\n"
    "3) 如果 guideline.action 是暂停流程、转人工、记录状态、调用工具、触发策略、执行阻断或标记工单等内部动作，content 必须改写为对客户的解释、安抚、确认或下一步说明。\n"
    "4) canned_response.content 禁止出现“立即暂停、转由坐席、标记工单、更新变量、调用工具、执行策略、触发流程、不得、必须”等内部指令式表达。\n"
    "5) 参数保真（硬性）：content 中的具体日期（如2025年4月30日）、金额、折扣、时限、次数等数字参数，必须与 SOP 原文或澄清答案中的表述完全一致；"
    "语料中没有具体值时，使用原文相对表述（如“本月底”“限时优惠”）或省略具体值，严禁自行编造任何日期/数字。\n"
    "6) content 如需运行时模板参数，只能使用 {{lower_snake_case_english_id}}；禁止 {中文字段} 或单大括号。"
    "这些 canned 参数必须进入 variables，但不占业务状态变量最多3条的额度。\n"
)


def _render_rules_prompt_template(template: str, values: dict) -> str:
    """Replace known placeholders without interpreting JSON example braces."""
    rendered = str(template or "")
    for key, value in values.items():
        rendered = rendered.replace("{" + str(key) + "}", str(value))
    return rendered


class GlobalRulesAgent(BaseAgent):
    _INVALID_REACT_SNIPPETS = (
        "interrupted me",
        "what can i do for you",
        "i noticed that you",
    )

    def _react_response_is_invalid(self, response: str) -> bool:
        low = (response or "").lower()
        return any(p in low for p in self._INVALID_REACT_SNIPPETS)

    def _parse_rules_from_text(self, response: str):
        if not response or not str(response).strip():
            return None
        for candidate in self._extract_json_text_candidates(str(response)):
            result = None
            try:
                result = repair_json(candidate, return_objects=True)
            except Exception:
                try:
                    if self.json_validator:
                        ok, data, _ = self.json_validator.validate(candidate)
                        result = data if ok else repair_json(candidate, return_objects=True)
                    else:
                        result = repair_json(candidate, return_objects=True)
                except Exception:
                    result = None
            if isinstance(result, dict):
                return result
        return None

    def _rules_result_payload(self, result: dict, message: str) -> dict:
        return {
            "global_rules": result,
            "compatibility_report": result.get(
                "compatibility_report",
                {
                    "status": "success",
                    "issues": [],
                    "recommendations": ["全局规则已与所有流程规约兼容"],
                },
            ),
            "message": message,
        }

    async def _fallback_direct_llm_rules(self, react_prompt: str, context: dict):
        """ReAct/工具链解析失败时，用同一业务 prompt 直连 LLM（无工具），产出仍应与输入一致。"""
        tighten = (
            "\n\n### 输出要求（兜底轮次）\n"
            "仅输出一个 JSON 对象，包含业务相关的 agent_guidelines、agent_observations、agent_canned_responses 与 compatibility_report；"
            "不要使用 Markdown 代码围栏，不要添加任何解释性文字。"
            + CANNED_RESPONSE_CONTENT_RULE
            + ANTI_REACT_PLACEHOLDER_GUARD
        )
        self.logger.info("GlobalRulesAgent：尝试直连 LLM（无工具）兜底生成规则")
        response = await self.call_llm(react_prompt + tighten, context)
        if self._react_response_is_invalid(response):
            return None
        parsed = self._parse_rules_from_text(response)
        if isinstance(parsed, dict):
            return parsed
        # 解析失败后，再调用一次 LLM 执行“纯 JSON 修复”
        try:
            fixed = await self._llm_fix_json_once(response, context, schema_hint="JSON object")
            return self._parse_rules_from_text(fixed)
        except Exception:
            return None

    def _build_deep_research_brief(self, task: str, context: dict) -> str:
        template = (self.task_prompts or {}).get("deep_research_brief_template", "")
        business_desc = context.get("business_desc", "")
        core_goal = context.get("core_goal", business_desc[:200] if business_desc else "")
        industry = context.get("industry", "通用")
        if template:
            t = apply_business_placeholders(
                template,
                business_desc=str(business_desc),
                business_scenario=context.get("business_scenario"),
            )
            return (
                t.replace("{task}", str(task))
                .replace("{core_goal}", str(core_goal))
                .replace("{industry}", str(industry))
            )
        bs = placeholder_business_scenario(context.get("business_scenario"))
        return (
            "请围绕该业务场景输出全局规则研究报告，覆盖：合规约束、禁止项、"
            "跨 Journey 持续有效的用户异议边界、规则优先级与冲突消解。"
            "不要把正常步骤、条件分支、等待结果、成功/失败出口或多步骤处理写成全局规则。"
            f" 业务描述={business_desc}；具体业务场景={bs}；核心目标={core_goal}；行业={industry}"
        )

    async def _fallback_template_fill_rules(self, task: str, context: dict) -> dict | None:
        clarification_text = json.dumps(
            context.get("clarification_answers_full") or context.get("clarification_answers") or {},
            ensure_ascii=False,
        )
        prompt = (
            "你需要按固定JSON模板填充字段并决定规则条数。\n"
            "要求：agent_guidelines 按必要性生成，可以为空且最多12条；必须贴合业务主题；"
            "只保留跨 Journey 持续有效的约束。正常步骤、条件分支、等待结果、成功/失败出口、"
            "多步骤操作和仅在单个 Journey 成立的行为不得进入 agent_guidelines；仅输出 JSON。\n"
            f"任务: {task}\n"
            f"行业: {context.get('industry','')}\n"
            f"行业描述: {context.get('industry_desc','')}\n"
            f"用例: {context.get('use_case','')}\n"
            f"用例描述: {context.get('use_case_desc','')}\n"
            f"业务描述: {context.get('business_desc','')}\n"
            f"具体业务场景: {context.get('business_scenario','')}\n"
            f"澄清问答: {clarification_text[:5000]}\n\n"
            "JSON模板:\n"
            "{\n"
            '  "agent_id": "xxx_agent_001",\n'
            '  "remark": "xxx",\n'
            '  "fallback_source": "template_fill_mode",\n'
            '  "agent_guidelines": [],\n'
            '  "agent_observations": [],\n'
            '  "agent_canned_responses": [],\n'
            '  "compatibility_report": {"status":"success","issues":[],"recommendations":[]}\n'
            "}\n"
        )
        response = await self.call_llm(prompt, context)
        parsed = self._parse_rules_from_text(response)
        if not isinstance(parsed, dict):
            try:
                fixed = await self._llm_fix_json_once(response, context, schema_hint="JSON object")
                parsed = self._parse_rules_from_text(fixed)
            except Exception:
                parsed = None
        if isinstance(parsed, dict):
            parsed.setdefault("fallback_source", "template_fill_mode")
            return parsed
        return None
    def __init__(self, name, orchestrator, **kwargs):
        super().__init__(name, orchestrator, **kwargs)
        use_react = bool((self.model_config or {}).get("use_react", True))
        if use_react:
            self._init_react_agent()
        else:
            self.logger.info("GlobalRules ReAct disabled by config (use_react=false)")
        
        # 从工具字典中获取工具
        self.json_validator = self.tools.get('json_validator')
    
    async def execute(self, task, context):
        """执行全局规则生成任务（使用 ReAct 进行规则验证）
        
        Args:
            task: 任务描述
            context: 上下文信息，包含：
                - mock_mode: 是否允许降级到默认规则
                
        Returns:
            执行结果
            
        Raises:
            RuntimeError: 当 real 模式下解析失败且不允许降级时
        """
        self.logger.info(f"Executing GlobalRulesAgent task: {task}")
        
        # 提取 mock_mode 参数
        mock_mode = context.get("mock_mode", True)
        
        # 从配置中加载 ReAct prompt 模板
        agent_config = self.config or {}
        task_prompts = agent_config.get('task_prompts', {})
        react_prompt_template = task_prompts.get(
            'generate_rules',
            self._get_default_rules_prompt(task, context)
        )
        
        # 提取核心目标和行业参数
        business_desc = context.get("business_desc", "")
        core_goal = context.get("core_goal", business_desc[:200] if business_desc else "设计全局规则配置")
        industry = context.get("industry", "通用")
        
        # Only replace declared placeholders. str.format cannot safely process
        # the literal JSON objects embedded in prompt examples.
        fmt_vars = dict(
            task=task,
            business_desc=context.get("business_desc", ""),
            business_scenario=placeholder_business_scenario(context.get("business_scenario")),
            industry_desc=context.get("industry_desc", ""),
            use_case=context.get("use_case", ""),
            use_case_desc=context.get("use_case_desc", ""),
            step1_structured_requirements=context.get('step1_structured_requirements', context.get("structured_requirements", {})),
            step3_guidelines=context.get('step3_guidelines', context.get("journey_files", [])),
            global_constraints=context.get('global_constraints', {}),
            core_goal=core_goal,
            industry=industry,
            clarification_answers=json.dumps(
                context.get("clarification_answers_full") or context.get("clarification_answers") or {},
                ensure_ascii=False,
            )[:6000],
        )
        react_prompt = _render_rules_prompt_template(react_prompt_template, fmt_vars)
        final_sop_language_instruction = str(context.get("final_sop_language_instruction") or "").strip()
        if final_sop_language_instruction:
            react_prompt = f"{react_prompt}\n\n## Final SOP Language Policy\n{final_sop_language_instruction}\n"

        dr_brief = self._build_deep_research_brief(task, context)
        react_guard = (
            "\n\n【执行流程约束（必须遵守）】\n"
            f"1) 先调用 deep_research，query 必须使用以下完整调研任务说明：\n{dr_brief}\n"
            "2) deep_research 返回研究文本，不要把该结果当 JSON 解析；\n"
            "3) 再基于研究证据输出 parlant 全局规则 JSON；\n"
            "4) 最终输出前可调用 json_validator 做结构校验；\n"
            "5) 最终回答必须是 JSON 本体，不要附带说明。\n"
            + CANNED_RESPONSE_CONTENT_RULE
            + ANTI_REACT_PLACEHOLDER_GUARD
        )

        prefetched_dr = (context.get("deep_research_results") or "").strip()
        if prefetched_dr:
            dr_text = truncate_research_text(prefetched_dr)
            react_prompt = (
                f"{react_prompt}\n\n"
                f"## Deep Research 行业研究结果（Step2 已预取，禁止再调用 deep_research 工具）\n\n{dr_text}"
            )
            react_guard_pf = (
                "\n\n【执行流程约束】\n"
                "检索证据已在上方。**禁止调用 deep_research**。\n"
                "请输出完整 JSON（须同时包含 agent_guidelines、agent_observations 与 agent_canned_responses）。\n"
                + CANNED_RESPONSE_CONTENT_RULE
                + ANTI_REACT_PLACEHOLDER_GUARD
            )
            self.logger.info(
                "GlobalRulesAgent：使用 Step2 预取 Deep Research（{} chars），改为直连 LLM，跳过 ReAct 工具调用",
                len(dr_text),
            )
            response = await self.call_llm(react_prompt + react_guard_pf, context)
        else:
            # 使用 ReActAgent 进行规则生成和验证（无预取时仍可走工具链）
            try:
                response = await self.call_react_agent(react_prompt + react_guard, context)
            except Exception as e:
                self.logger.warning(
                    "GlobalRulesAgent ReAct 调用异常，将转直连LLM兜底: {}",
                    e,
                )
                response = ""

        if self._react_response_is_invalid(response):
            self.logger.warning(
                "Detected invalid ReAct response (placeholder/interruption) in GlobalRulesAgent",
            )
            result = None
        else:
            result = self._parse_rules_from_text(response)

        # 检查 Deep Research 工具是否已进入降级模式
        deep_research_tool = None
        if hasattr(self, 'orchestrator') and self.orchestrator:
            try:
                deep_research_tool = self.orchestrator.get_tool("deep_research")
            except Exception:
                pass
        
        is_fallback_mode = (
            deep_research_tool is not None and 
            hasattr(deep_research_tool, 'is_fallback_mode') and 
            deep_research_tool.is_fallback_mode()
        )
        
        if is_fallback_mode:
            self.logger.warning(
                f"DeepResearchTool is in fallback mode (failures={deep_research_tool.get_failure_count()}). "
                f"Retrying LLM call without Deep Research, using model's own knowledge."
            )
            return await self._generate_rules_without_deep_research(task, context)

        if isinstance(result, dict):
            self.logger.info("Successfully generated global rules with ReAct")
            return self._rules_result_payload(
                result,
                "Global rules check completed successfully with ReAct",
            )

        fb = await self._fallback_direct_llm_rules(react_prompt, context)
        if isinstance(fb, dict):
            self.logger.info("Global rules recovered via direct LLM fallback (no tools)")
            return self._rules_result_payload(
                fb,
                "Global rules check completed successfully (direct LLM fallback)",
            )

        templ = await self._fallback_template_fill_rules(task, context)
        if isinstance(templ, dict):
            self.logger.warning("GlobalRulesAgent template-fill fallback activated")
            return self._rules_result_payload(
                templ,
                "Global rules check completed with template-fill fallback",
            )

        if mock_mode:
            self.logger.warning(
                "Mock mode：LLM 兜底仍失败，使用与 Step3 契约对齐的最小默认 guideline（非通用业务假数据模板）",
            )
            return self._get_default_rules(context)
        raise RuntimeError("GlobalRulesAgent：ReAct/直连/模板填充均失败，无法生成有效全局规则。")
    
    def _get_default_rules_prompt(self, task, context) -> str:
        """获取默认全局规则生成提示词（配置降级保护）
        
        注意：提示词应从配置文件加载，此方法仅在配置缺失时作为降级保护
        """
        # 从配置中获取提示词模板
        prompt_template = self.task_prompts.get('generate_rules', '')
        if prompt_template:
            return prompt_template
        
        # 配置缺失时的最小化保护
        self.logger.warning("Generate rules prompt not found in config, using minimal fallback")
        return "请基于提供的结构化需求和流程规约，生成全局规则配置和兼容性检查报告。"
    
    @staticmethod
    def _derive_agent_id_prefix(context: dict) -> str:
        hint = (
            (context.get("business_desc") or context.get("core_goal") or "")
            or (context.get("industry") or "generic")
        )
        hint = str(hint).strip() or "generic"
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in hint[:80])
        safe = safe.strip("_") or "mining_agent"
        return safe[:48]

    def _get_default_rules(self, context: dict = None):
        """最后手段：与 Step3 `agent_guidelines.json` 合规模型对齐的最小结构；agent_id 前缀来自 context。"""
        ctx = context if isinstance(context, dict) else {}
        prefix = self._derive_agent_id_prefix(ctx)
        agent_id = f"{prefix}_agent"
        business_desc = str(ctx.get("business_desc") or "")
        business_scenario = str(ctx.get("business_scenario") or "")
        scenario_hint = f"{business_desc} / {business_scenario}".strip(" /")
        inner = {
            "agent_id": agent_id,
            "remark": f"{scenario_hint or '当前业务'} Agent 全局规则（最小兜底）",
            "agent_guidelines": [
                {
                    "guideline_id": f"{prefix}_guideline_001",
                    "scope": "agent_global",
                    "condition": "会话开始且用户提出当前业务相关诉求",
                    "action": "先确认用户当前要办理的业务类型与身份关系，再按当前业务流程推进，不得跳过必要核验或资格检查。",
                    "priority": 2,
                    "composition_mode": "FLUID",
                    "dependencies": [f"{prefix}_obs_intent_confirm_001"],
                    "bind_observation_ids": [f"{prefix}_obs_intent_confirm_001"],
                    "bind_canned_response_ids": [f"{prefix}_cr_greet_001"],
                },
                {
                    "guideline_id": f"{prefix}_guideline_002",
                    "scope": "agent_global",
                    "condition": "涉及身份核验、资格校验、结果回执或后续约束说明",
                    "action": "必须基于已确认规则与系统结果说明业务限制、后续动作和异常处理路径，不得擅自承诺规则外结果。",
                    "priority": 1,
                    "composition_mode": "FLUID",
                    "dependencies": [f"{prefix}_obs_rule_sensitive_001"],
                    "bind_observation_ids": [f"{prefix}_obs_rule_sensitive_001"],
                    "bind_canned_response_ids": [f"{prefix}_cr_rule_sensitive_001"],
                },
            ],
            "agent_observations": [
                {
                    "observation_id": f"{prefix}_obs_intent_confirm_001",
                    "condition": "用户进入当前业务场景，并表达需要咨询、查询、办理、变更、确认进度或获得人工协助等与当前业务相关的诉求。",
                    "remark": "用于触发业务入口确认与流程起点规则。",
                    "bind_guideline_ids": [f"{prefix}_guideline_001"],
                },
                {
                    "observation_id": f"{prefix}_obs_rule_sensitive_001",
                    "condition": "用户要求继续办理，或涉及身份核验、资格校验、回执确认、费用后果、规则限制、后续处理等敏感业务节点。",
                    "remark": "用于触发规则说明、系统结果解释与合规告知规则。",
                    "bind_guideline_ids": [f"{prefix}_guideline_002"],
                },
            ],
            "agent_canned_responses": [
                {
                    "canned_response_id": f"{prefix}_cr_greet_001",
                    "content": "您好，我先帮您确认当前要办理的具体事项，并核对继续办理所需的基础信息。",
                    "language": "zh-CN",
                    "bind_guideline_ids": [f"{prefix}_guideline_001"],
                },
                {
                    "canned_response_id": f"{prefix}_cr_rule_sensitive_001",
                    "content": "我会根据当前业务规则和系统结果为您说明是否可以继续办理、需要满足什么条件，以及下一步该怎么处理。",
                    "language": "zh-CN",
                    "bind_guideline_ids": [f"{prefix}_guideline_002"],
                },
            ],
            "compatibility_report": {
                "status": "success",
                "issues": [],
                "recommendations": [
                    "兜底结构已与 Parlant Step3 契约对齐；请优先使用 LLM 生成以贴合具体业务。",
                ],
            },
        }
        return {
            "global_rules": inner,
            "compatibility_report": inner["compatibility_report"],
            "message": "Global rules check completed with schema-compatible default (mock last-resort)",
        }
    
    async def _generate_rules_without_deep_research(self, task, context):
        """不使用 Deep Research，仅依靠模型自身知识生成全局规则（Real 模式降级用）
        
        Args:
            task: 任务描述
            context: 上下文信息
            
        Returns:
            全局规则配置
        """
        self.logger.info("Generating global rules WITHOUT Deep Research, using model's own knowledge")
        
        # 获取提示词模板
        react_prompt_template = self._get_default_rules_prompt(task, context)
        
        # 移除 Deep Research 相关的内容
        react_prompt = react_prompt_template.replace("\n\n## Deep Research 行业研究结果\n{deep_research_results}", "")
        react_prompt = react_prompt.replace("\n\n## Deep Research 行业研究结果\n[Deep Research 不可用]", "")
        
        # 使用 ReActAgent 生成规则
        response = await self.call_react_agent(react_prompt, context)

        if self._react_response_is_invalid(response):
            result = None
        else:
            result = self._parse_rules_from_text(response)

        if isinstance(result, dict):
            self.logger.info("Successfully generated global rules without Deep Research")
            return self._rules_result_payload(
                result,
                "Global rules check completed successfully without Deep Research",
            )

        fb = await self._fallback_direct_llm_rules(react_prompt, context)
        if isinstance(fb, dict):
            self.logger.info("Global rules (no-DR path) recovered via direct LLM fallback")
            return self._rules_result_payload(
                fb,
                "Global rules check completed successfully (no DR, direct LLM fallback)",
            )
        templ = await self._fallback_template_fill_rules(task, context)
        if isinstance(templ, dict):
            return self._rules_result_payload(
                templ,
                "Global rules check completed (no DR, template-fill fallback)",
            )
        if context.get("mock_mode", True):
            self.logger.warning(
                "Failed to generate rules without Deep Research, using schema-compatible default (mock mode)",
            )
            return self._get_default_rules(context)
        raise RuntimeError(
            "GlobalRulesAgent：无 Deep Research 路径下 ReAct 与直连 LLM 均失败；"
            "real 模式禁止返回默认规则。",
        )
    
    async def close(self):
        """关闭资源"""
        self.logger.info("GlobalRulesAgent closing")
