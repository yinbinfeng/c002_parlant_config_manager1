#!/usr/bin/env python3
"""
user_profile_agent.py
文件格式: Python 源码

UserProfileAgent:
- 基于 Step2 的宏观目标（global_objective / core_goal）与业务描述生成用户分群与典型画像
- 强制使用 Deep Research（由提示词约束 + 工具可用性）
- 输出工程化的 `agent_user_profiles.json` 结构（用于后续组装为 Parlant 配置包）
"""

from __future__ import annotations

from typing import Any, Dict
import json
from json_repair import repair_json

from .base_agent import BaseAgent
from ..utils.business_context import apply_business_placeholders, placeholder_business_scenario
from ..utils.prefetched_research import ANTI_REACT_PLACEHOLDER_GUARD, truncate_research_text


class UserProfileAgent(BaseAgent):
    _INVALID_REACT_SNIPPETS = (
        "interrupted me",
        "what can i do for you",
        "i noticed that you",
    )

    def __init__(self, name: str, orchestrator, **kwargs):
        super().__init__(name, orchestrator, **kwargs)
        use_react = bool((self.model_config or {}).get("use_react", True))
        if use_react:
            self._init_react_agent()
        else:
            self.logger.info("UserProfile ReAct disabled by config (use_react=false)")
        self.json_validator = self.tools.get("json_validator")

    def _build_deep_research_brief(self, task: str, context: Dict[str, Any]) -> str:
        task_prompts = self.task_prompts or {}
        template = task_prompts.get("deep_research_brief_template", "")
        business_desc = context.get("business_desc", "")
        core_goal = context.get("core_goal", business_desc[:200] if business_desc else "")
        industry = context.get("industry", "通用")
        global_objective = context.get("global_objective", "")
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
                .replace("{global_objective}", str(global_objective))
            )
        bs = placeholder_business_scenario(context.get("business_scenario"))
        return (
            "请围绕该业务场景输出用户画像研究报告，覆盖：用户分群维度、行为信号、"
            "可判定标签、异议/痛点模式、合规注意事项。"
            f" 业务描述={business_desc}；具体业务场景={bs}；核心目标={core_goal}；行业={industry}"
        )

    def _extract_main_node_hints(self, context: Dict[str, Any]) -> list[str]:
        hints: list[str] = []
        backbone = context.get("main_sop_backbone") or {}
        states = backbone.get("sop_states") if isinstance(backbone, dict) else []
        if isinstance(states, list):
            for st in states:
                if not isinstance(st, dict):
                    continue
                sid = str(st.get("state_id", "") or "").strip()
                sname = str(st.get("state_name", "") or "").strip()
                if sid or sname:
                    hints.append(f"{sid}:{sname}")
        if hints:
            return hints[:12]
        markdown = str(context.get("main_sop_markdown", "") or "")
        for line in markdown.splitlines():
            text = line.strip()
            if text.startswith("## "):
                hints.append(text.replace("## ", "", 1))
        return hints[:12]

    def _build_grounding_block(self, context: Dict[str, Any]) -> str:
        node_hints = self._extract_main_node_hints(context)
        clarification_answers = context.get("clarification_answers_flat") or {}
        inferred_industry = str(context.get("inferred_industry", "generic") or "generic")
        inferred_scenarios = context.get("inferred_scenarios") or []
        industry_evidence = context.get("industry_evidence") or []
        scenario_evidence = context.get("scenario_evidence") or []
        answer_items = []
        if isinstance(clarification_answers, dict):
            for k, v in clarification_answers.items():
                if len(answer_items) >= 8:
                    break
                answer_items.append(f"- {k}: {str(v)[:80]}")
        return (
            "【业务锚点（必须用于画像设计）】\n"
            f"0) 行业推断：{inferred_industry}；场景推断：{json.dumps(inferred_scenarios, ensure_ascii=False)}\n"
            f"0.1) 行业证据：{json.dumps(industry_evidence, ensure_ascii=False)}\n"
            f"0.2) 场景证据：{json.dumps(scenario_evidence, ensure_ascii=False)}\n"
            f"1) 主干节点参考：{json.dumps(node_hints, ensure_ascii=False)}\n"
            f"2) 澄清问答参考：\n{chr(10).join(answer_items) if answer_items else '- 无'}\n"
            "3) 输出要求：每个segment必须有可执行metadata_rules、非空custom_variables，"
            "并在preferred_journeys中体现与主干/分支节点相关的路径。\n"
            "4) 禁止输出行业无关的通用画像；必须显式体现上述行业/场景证据。"
        )

    def _is_low_value_profiles(self, profiles: Dict[str, Any]) -> bool:
        if not isinstance(profiles, dict):
            return True
        segments = profiles.get("user_segments") or []
        personas = profiles.get("personas") or []
        if not isinstance(segments, list) or len(segments) < 3:
            return True
        if not isinstance(personas, list) or len(personas) < 2:
            return True
        generic_keywords = ("新用户", "进行中用户", "高合规风险用户", "通用业务流程", "generic", "fallback")
        remark = str(profiles.get("remark", "") or "")
        if any(k in remark for k in generic_keywords):
            return True
        low_value_hits = 0
        for seg in segments:
            if not isinstance(seg, dict):
                low_value_hits += 1
                continue
            segment_name = str(seg.get("segment_name", "") or "")
            if any(k in segment_name for k in generic_keywords):
                low_value_hits += 1
            md_rules = ((seg.get("definition") or {}).get("metadata_rules") if isinstance(seg.get("definition"), dict) else {}) or {}
            custom_vars = seg.get("custom_variables") or {}
            journeys = seg.get("preferred_journeys") or []
            if not isinstance(md_rules, dict) or not md_rules:
                low_value_hits += 1
            if not isinstance(custom_vars, dict) or not custom_vars:
                low_value_hits += 1
            if not isinstance(journeys, list) or not journeys:
                low_value_hits += 1
        return low_value_hits >= max(3, len(segments))

    async def _fallback_template_fill(self, task: str, context: Dict[str, Any]) -> Dict[str, Any] | None:
        business_desc = context.get("business_desc", "")
        core_goal = context.get("core_goal", business_desc[:200] if business_desc else "")
        grounding = self._build_grounding_block(context)
        prompt = (
            "你需要按固定JSON模板填充字段并决定数组数量。\n"
            "要求：user_segments 3-6 个，personas 2-4 个；内容必须贴合业务，不得引入无关行业。\n"
            "禁止出现“新用户/进行中用户/高合规风险用户”等通用分群命名。\n"
            "每个segment必须提供至少2条metadata_rules和至少2个custom_variables。\n"
            "仅输出 JSON，不要解释。\n\n"
            f"任务: {task}\n业务描述: {business_desc}\n核心目标: {core_goal}\n\n"
            f"{grounding}\n\n"
            "JSON模板:\n"
            "{\n"
            '  "agent_id": "xxx_agent_001",\n'
            '  "remark": "xxx",\n'
            '  "fallback_source": "template_fill_mode",\n'
            '  "user_segments": [],\n'
            '  "personas": []\n'
            "}\n"
        )
        response = await self.call_llm(prompt, context)
        parsed = None
        for candidate in self._extract_json_text_candidates(str(response or "")):
            try:
                parsed = repair_json(candidate, return_objects=True)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                break
        if not isinstance(parsed, dict):
            try:
                fixed = await self._llm_fix_json_once(response, context, schema_hint="JSON object")
                parsed = repair_json(fixed, return_objects=True)
            except Exception:
                parsed = None
        if isinstance(parsed, dict):
            parsed.setdefault("fallback_source", "template_fill_mode")
            return parsed
        return None

    async def execute(self, task: str, context: Dict[str, Any]) -> Dict[str, Any]:
        self.logger.info(f"Executing UserProfileAgent task: {task}")

        self.logger.info(f"UserProfileAgent self.task_prompts type: {type(self.task_prompts)}")
        self.logger.info(f"UserProfileAgent self.task_prompts: {self.task_prompts}")
        task_prompts = self.task_prompts or {}
        self.logger.info(f"UserProfileAgent task_prompts keys: {list(task_prompts.keys()) if task_prompts else 'None'}")
        react_prompt_template = task_prompts.get("generate_user_profiles", "")
        self.logger.info(f"UserProfileAgent react_prompt_template len: {len(react_prompt_template) if react_prompt_template else 0}")

        business_desc = context.get("business_desc", "")
        core_goal = context.get("core_goal", business_desc[:200] if business_desc else "")
        industry = context.get("industry", "通用")
        global_objective = context.get("global_objective", "")

        class _SafeDict(dict):
            def __missing__(self, key):
                return ""

        fmt_vars = _SafeDict(
            task=task,
            business_desc=business_desc,
            business_scenario=placeholder_business_scenario(context.get("business_scenario")),
            core_goal=core_goal,
            industry=industry,
            global_objective=global_objective,
            inferred_industry=context.get("inferred_industry", "generic"),
            inferred_scenarios=json.dumps(context.get("inferred_scenarios", []), ensure_ascii=False),
        )

        if react_prompt_template:
            try:
                react_prompt = react_prompt_template.format_map(fmt_vars)
            except Exception as e:
                self.logger.error(f"UserProfileAgent format_map failed: {e}")
                react_prompt = ""
        else:
            react_prompt = ""

        if not react_prompt:
            self.logger.warning("UserProfileAgent prompt not found in config, using minimal fallback")
            react_prompt = (
                "请基于业务描述与全局目标，生成用户分群与典型画像，输出 JSON。"
            )

        dr_brief = self._build_deep_research_brief(task, context)
        react_guard = (
            "\n\n【执行流程约束（必须遵守）】\n"
            f"1) 先调用 deep_research，query 必须使用以下完整调研任务说明：\n{dr_brief}\n"
            "2) deep_research 返回的是研究文本证据，不要把它当 JSON 解析；\n"
            "3) 基于研究证据输出最终 parlant JSON；\n"
            "4) 最终输出前可调用 json_validator 自检；\n"
            "5) 最终回答只允许 JSON 本体，不要解释文本/代码块。\n"
            + ANTI_REACT_PLACEHOLDER_GUARD
        )

        prefetched_dr = (context.get("deep_research_results") or "").strip()
        grounding_block = self._build_grounding_block(context)
        if prefetched_dr:
            dr_text = truncate_research_text(prefetched_dr)
            full_prompt = (
                f"{react_prompt}\n\n"
                f"## 用户画像 Deep Research（流水线已预取，禁止再调用 deep_research 工具）\n\n{dr_text}"
                f"\n\n{grounding_block}\n"
                "\n\n【执行流程约束】**禁止调用 deep_research**；仅输出 JSON。\n"
                + ANTI_REACT_PLACEHOLDER_GUARD
            )
            self.logger.info(
                "UserProfileAgent：使用预取 Deep Research（{} chars），直连 LLM，跳过 ReAct 工具调用",
                len(dr_text),
            )
            response = await self.call_llm(full_prompt, context)
        else:
            response = await self.call_react_agent(react_prompt + react_guard, context)

        result: Any = None
        
        if any(s in (response or "").lower() for s in self._INVALID_REACT_SNIPPETS) or len((response or "").strip()) < 100:
            self.logger.warning(f"UserProfileAgent received interrupted/short response, trying direct LLM call")
            try:
                response = await self.call_llm(react_prompt + react_guard, context)
            except Exception as e:
                self.logger.error(f"UserProfileAgent direct LLM call also failed: {e}")

        for candidate in self._extract_json_text_candidates(str(response or "")):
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
                break

        if isinstance(result, dict):
            if self._is_low_value_profiles(result):
                self.logger.warning("UserProfileAgent produced low-value generic profiles, switching to template-fill fallback")
                result = None
            else:
                self.logger.info("Successfully generated user profiles with ReAct")
                return {
                    "user_profiles": result,
                    "message": "User profiles generated successfully",
                }

        if result is None:
            context_with_grounding = dict(context)
            context_with_grounding["grounding_block"] = grounding_block
            fb = await self._fallback_template_fill(task, context_with_grounding)
            if isinstance(fb, dict):
                self.logger.warning("UserProfileAgent fallback template-fill activated")
                return {
                    "user_profiles": fb,
                    "message": "User profiles generated with template-fill fallback",
                }
        raise ValueError("UserProfileAgent failed to parse model output as JSON object")

