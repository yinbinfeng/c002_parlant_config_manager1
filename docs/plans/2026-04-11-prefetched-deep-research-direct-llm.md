# 预取 Deep Research + 直连 LLM（消除 ReAct 占位告警）

**日期**：2026-04-11  
**状态**：已落盘实现（见 `changelog.md` 同日条目）

## 背景与问题

流水线中 Step2 已通过 Tavily 生成并落盘 `deep_research_results.md`，但后续 Agent（Coordinator、GlobalRules、Glossary、UserProfile）仍按 YAML 要求 **在 ReAct 内再次调用** `deep_research` 工具，导致：

- **重复检索**与超长上下文；
- 部分模型输出英语占位话术（如 *I noticed that you have interrupted me…*），触发 `Invalid ReAct response` / 降级告警；
- 与「检索证据已在前序步骤具备」的事实不一致，挖掘质量受损。

另：`ToolResponse` 必须使用 AgentScope `TextBlock` 格式，裸 `str` 会触发 `Invalid block`（已在 `base_agent.py` 修复）。

## 目标

- 在 **已有 Step2（及 Step4 画像专用）检索正文** 时，**不再强制 ReAct 二次调工具**，改为 **直连 LLM**，并注入截断后的证据与禁令提示。
- 无预取时 **保持原有 ReAct + 工具** 路径，兼容单独调试某一 Agent。
- 统一抑制占位话术（提示词层）。

## 设计要点

### 1. 工具模块 `src/mining_agents/utils/prefetched_research.py`

- `truncate_research_text(text, max_chars=14000)`：限制注入提示词长度。
- `ANTI_REACT_PLACEHOLDER_GUARD`：禁止输出常见英语占位句，要求输出任务所需结构化内容。

### 2. CoordinatorAgent

- `execute` 将 `context["deep_research_results"]`（Step2 辩论上下文已传入）传给 `_generate_task_breakdown_with_llm(..., prefetched_deep_research=...)`。
- **预取非空**：跳过 Coordinator 内 `deep_research_tool.search`；用 **直连 `call_llm`** 生成任务分解 JSON；失败则 `_generate_task_breakdown_without_deep_research(..., deep_research_override=...)` 仍携带预取正文。
- **预取为空**：沿用原 ReAct 路径；`react_guard` 追加 `ANTI_REACT_PLACEHOLDER_GUARD`。

### 3. Step3 `step3_global_guidelines_handler`

- 从 `output/.../step2_objective_alignment_main_sop/deep_research_results.md` 读取正文，注入 `agent_ctx` / `glossary_ctx` 的 `deep_research_results`，并补充 `business_scenario`。

### 4. GlobalRulesAgent / GlossaryAgent

- `context["deep_research_results"]` 非空：提示词追加「Step2 已预取」章节，**禁止再调 deep_research**，**直连 `call_llm`**。
- 否则：`call_react_agent` 不变；`react_guard` 与兜底 `tighten` 增加占位禁令。

### 5. Step4 + UserProfileAgent

- Step4 检索结果写入 `agent_ctx["deep_research_results"]`；若 Step4 检索失败，可回退读取 Step2 `deep_research_results.md`。
- UserProfileAgent：有预取则直连 LLM；否则 ReAct。

## 验证建议

- 快速：`--start-step 2 --end-step 4`，`--force-rerun`，检查 `mining_agents.log` 中是否仍大量出现占位话术或 ReAct 解析失败。
- 完整：`--start-step 1 --end-step 9`，核对 `output/performance_report.json` 与各步产物。

## 相关文件（实现）

- `src/mining_agents/utils/prefetched_research.py`（新建）
- `src/mining_agents/agents/base_agent.py`（`ToolResponse` TextBlock，历史修复）
- `src/mining_agents/agents/coordinator_agent.py`
- `src/mining_agents/agents/global_rules_agent.py`
- `src/mining_agents/agents/glossary_agent.py`
- `src/mining_agents/agents/user_profile_agent.py`
- `src/mining_agents/steps/step3_global_guidelines.py`
- `src/mining_agents/steps/step4_user_profiles.py`

## 修订（Step3 全局 observation）

- **现象**：`GlobalRulesAgent` 产出的 `agent_observations` 常为 **JSON 数组**，而 `step3_global_guidelines.py` 旧逻辑用 `isinstance(..., dict)` 判断，导致误判为「未生成」并走模板 fallback。
- **修复**：从 `global_rules` 取出 `agent_observations` 后，若为 **非空 list**，包装为 `{ agent_id, remark, agent_observations: [...] }` 再落盘；若已为带 `agent_observations` 键的 object 则直接使用。

## 后续可选优化

- 按环境调小 `truncate_research_text` 的 `max_chars` 或降低相关 Agent 的 `temperature`，若仍偶发占位。
- 在 `auto_mining_refine.md` 中增加指向本计划的链接（按需）。
