# CLI「具体业务场景」参数 `--business-scenario` - 实施方案与落盘说明

## 背景

`--business-desc` 侧重**角色、目标与业务范围**（例如「岚途汽车外呼营销专员、提升转化」）。实践中还需要一层 **更细的业务场景约束**（例如「汽车贷款/分期外呼：利率、首付、审批、合规披露」），以便：

- Step1–2 的澄清问题、Deep Research 查询与主干 journey 不漂移到泛化「卖车」；
- Step3–4 的全局 guideline、术语、用户画像优先覆盖该场景；
- Step5–6 的二级 journey、分支术语、边缘场景与该场景一致。

因此增加可选参数 **`--business-scenario`（`-S`）**，写入运行上下文 `business_scenario`，在全链路提示词与检索中显式注入。

## 目标

1. CLI 支持 `--business-scenario` / `-S`，可选；与 `business_desc` 并列进入 `context`。
2. 未指定时行为与改动前一致（占位文案：**「（未额外指定具体业务场景）」** 或由各提示中的「未指定」说明承接）。
3. 在挖掘流水线关键步骤中注入「具体业务场景」：**澄清、任务分解/主 SOP、全局规则与术语/画像、分支 SOP、边缘场景、配置组装**。

## 非目标

- 不替代 `business_desc`，也不自动从 `business_desc` 推断场景（推断仍由模型在场景为空时完成）。
- 不改变 Step 编号与默认 `end-step` 等行为。

## 方案总览

### A. 工具函数（统一占位与多行块）

文件：`src/mining_agents/utils/business_context.py`

- `normalize_business_scenario`：去空白。
- `placeholder_business_scenario`：模板内短占位 `{business_scenario}`。
- `apply_business_placeholders`：同时替换 `{business_desc}` 与 `{business_scenario}`。
- `scenario_block_markdown`：嵌入 LLM 提示的多行「具体业务场景」小节。

### B. CLI 与上下文

文件：`src/mining_agents/cli.py`

- 参数：`--business-scenario` / `-S`，`default=None`。
- `context["business_scenario"]`：空字符串或用户输入；有值时 INFO 日志预览。

### C. Agent 与步骤串联（已实现）

| 区域 | 行为摘要 |
|------|----------|
| `CoordinatorAgent` | DR brief、`llm_task_breakdown`、fallback 与无 DR 路径均带 `business_scenario`。 |
| `GlossaryAgent` / `GlobalRulesAgent` / `UserProfileAgent` | `deep_research_brief` 与 `format_map` / 定向替换中的 `{business_scenario}`。 |
| `RequirementAnalystAgent` | JSON 问题生成 prompt 增加可选「具体业务场景」小节。 |
| `ConfigAssemblerAgent` | `assemble_config` 模板与 `README` 使用指南中展示场景。 |
| Step1 `requirement_clarification` | Deep Research 查询串追加场景词；传给 Analyst 的 context 含 `business_scenario`。 |
| Step2 `step2_objective_alignment_main_sop` | 辩论 context、主 SOP 生成/ fallback、Step2 DR `research_brief`、`_build_business_objectives` 融合场景。 |
| Step5 `step5_branch_sop_parallel` | 分支 journey / fallback / 分支术语 prompt 与 `call_llm` context。 |
| Step6 `step6_edge_cases` | 边缘场景类型生成 prompt 与 `_build_edge_case_for_node`。 |

### D. 配置文件（YAML 占位符）

以下模板已增加 `具体业务场景={business_scenario}` 或独立小节（与 `apply_business_placeholders` / `format_map` 一致）：

- `egs/v0.1.0_minging_agents/config/agents/coordinator_agent.yaml`
- `egs/v0.1.0_minging_agents/config/agents/glossary_agent.yaml`
- `egs/v0.1.0_minging_agents/config/agents/global_rules_agent.yaml`
- `egs/v0.1.0_minging_agents/config/agents/user_profile_agent.yaml`
- `egs/v0.1.0_minging_agents/config/agents/config_assembler_agent.yaml`

### E. 示例命令

```bash
python "egs/v0.1.0_minging_agents/main.py" --mode real --agent-name car --max-parallel 2 ^
  --skip-clarification --force-rerun --debug True --start-step 1 --end-step 8 ^
  --business-desc "（业务描述原文……）" ^
  --business-scenario "汽车贷款/分期购车外呼：讲解利率、首付、审批材料、月供与提前还款规则，并合规披露费用与征信授权"
```

简写：`-S "……"`。

`egs/v0.1.0_minging_agents/main.py` 文件头 Usage 中已补充带 `--business-scenario` 的示例。

## 与「整体工程 8 步法」的对应关系

1. **Step1 澄清**：检索 query 与澄清问题生成可聚焦场景。
2. **Step2 宏观目标与主干 journey**：DR、辩论、主 SOP prompt 优先贴合场景。
3. **Step3 全局 guideline**：YAML + Agent 注入场景。
4. **Step4 用户画像**：画像与 DR 贴合场景。
5. **Step5 二级 journey / 局部内容**：每节点分支与术语生成带场景段。
6. **Step6 边缘场景**：单节点边缘类型与 guideline 补充贴合场景。
7. **Step7–8**：上下文继承；组装 README 可展示「具体业务场景」。

（若流水线中某步未单独改代码，只要该步从全局 `context` 读取并下发到子 Agent，即会携带 `business_scenario`。）

## 验收标准

1. `python egs/v0.1.0_minging_agents/main.py --help` 出现 `--business-scenario` / `-S` 与说明。
2. 传入 `-S` 时日志出现「具体业务场景」预览；产物侧提示词/报告中可见场景约束（随各步落盘文件而定）。
3. 不传 `-S` 时全流程可跑通，无因缺失 `{business_scenario}` 导致的 `KeyError` / `format` 异常（占位已统一）。

## 风险与注意

- 场景文本过长会撑大 prompt；宜在运维文档建议「1–3 句，可带关键词」。
- 与 `--business-desc` 冲突时，以设计为准：**描述定角色与目标，场景定垂直子域**；模型应优先在场景内展开 journey。

## 实施状态

**已实现**（2026-04-11）：代码与上述 YAML 已落地，详见仓库内 `src/mining_agents/utils/business_context.py`、`cli.py` 及各 Agent/Step 引用。

## 相关文件清单（便于评审）

- `src/mining_agents/utils/business_context.py` — 占位与 Markdown 块。
- `src/mining_agents/cli.py` — 参数与 context。
- `src/mining_agents/agents/coordinator_agent.py`、`glossary_agent.py`、`global_rules_agent.py`、`user_profile_agent.py`、`requirement_analyst_agent.py`、`config_assembler_agent.py`
- `src/mining_agents/steps/requirement_clarification.py`、`step2_objective_alignment_main_sop.py`、`step5_branch_sop_parallel.py`、`step6_edge_cases.py`
- `egs/v0.1.0_minging_agents/main.py`、`egs/v0.1.0_minging_agents/config/agents/*.yaml`（见上文列表）
