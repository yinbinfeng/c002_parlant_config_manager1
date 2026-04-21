# Step5/Step7 Glossary 防重复方案

**日期**：2026-04-13  
**状态**：已实现并回归验证通过  
**适用范围**：`step5_branch_sop_parallel.py` + `step7_config_assembly.py`

## 背景与问题

在 `kyoroei_insurance_retention` 全链路产物中，`00_agent_base/glossary/glossary_master.json` 出现大量重复术语（同 `name`/`description`/`synonyms`，仅 `term_id` 不同），导致：

- 术语表体积膨胀（可读性和可维护性下降）；
- 下游检索/匹配时噪声增大；
- 质量校验虽通过，但语义质量下降。

## 根因分析

### 根因 1：Step5 分支术语生成提示词约束冲突

`_generate_glossary_via_agent` 中同时存在两类冲突要求：

- 策略说明倾向“分支增量术语（少量）”；
- 重要提示又要求“每个分支 15-20 条且覆盖四类”。

结果是每个节点都输出一套相似的通用保险术语，跨节点高度重复。

### 根因 2：Step7 合并仅按 `term_id` 去重

Step7 旧逻辑按 `term_id` 去重。由于 Step5 各节点术语 ID 前缀不同，同名术语不会被识别为重复，最终全部进入 `glossary_master.json`。

## 目标

1. 在**生成阶段**降低重复（优先避免产出重复内容）；  
2. 在**组装阶段**兜底去重（即使上游重复也不进入 master）；  
3. 保持术语信息完整（同义词可合并，不丢语义）。

## 方案设计

## 1) Step5：分支术语改为“增量生成”

文件：`src/mining_agents/steps/step5_branch_sop_parallel.py`

- 新增 `_load_existing_glossary_names(step3_dir)`：
  - 从 `step3_glossary_master.json` 读取已有术语名；
  - 作为 Step5 分支术语生成的“黑名单”输入。
- 调整 `_generate_glossary_via_agent(...)`：
  - 新增参数 `existing_glossary_names`；
  - 在提示词中注入“已有主术语库（禁止重复输出）”；
  - 将分支术语约束统一为 `0-5` 条（允许 `need_glossary=false`）；
  - 明确禁止输出主术语库已存在术语（含近似表达）。
- 调整调用链：
  - `step5_branch_sop_parallel_handler` 先加载 `existing_glossary_names`；
  - `_run_node_task` 透传至 `_generate_glossary_via_agent`。

### 设计原则

- 主术语库负责“通用核心术语”；  
- 分支术语只补“节点特有增量概念”；  
- 能不生就不生（`need_glossary=false` 是一等路径）。

## 2) Step7：内容语义去重 + 同义词合并

文件：`src/mining_agents/steps/step7_config_assembly.py`

- 新增 `_normalize_term_text(text)`：
  - 统一去空白/大小写，构造稳定比较键。
- 新增 `_merge_term_synonyms(base, incoming)`：
  - 重复术语命中时合并同义词并去重。
- 改造术语合并逻辑：
  - 去重优先级由“仅 `term_id`”改为“术语内容键优先（`name`，缺失时退化 `description`）”；
  - 命中重复后不追加新项，仅合并 `synonyms`；
  - 保留原有 `term_id` 重复防护和最终重编号流程。

### 去重键策略

- 一级键：`normalize(name)`  
- 二级键：`desc:<normalize(description)>`（仅在 `name` 缺失时）

> 说明：当前规则在“同名不同义”场景会偏保守（同名按同术语处理）。如后续出现该类场景，再升级为 `name + description` 复合键。

## 验证与结果

执行命令（real，全链路 1→9，force rerun）：

- `python -u egs/v0.1.0_minging_agents/main.py --mode real --agent-name kyoroei_insurance_retention --supported-languages zh-CN --max-parallel 2 --skip-clarification --force-rerun --debug True --start-step 1 --end-step 9 --business-desc "...保险挽留..." --business-scenario "...续保/犹豫期..."`

结果：

- 退出码：`0`，Step1-9 全部完成；
- `glossary_master.json` 统计：
  - `total_terms=30`
  - `duplicate_name_keys=0`

## 风险与回滚

## 风险

- 若某行业存在“同名不同义”术语，当前按 `name` 去重可能过度合并；
- 若 Step3 主术语库质量较低，Step5 黑名单可能抑制必要增量术语。

## 回滚策略

- 可快速回滚到旧逻辑（仅 term_id 去重 + 不注入黑名单）；
- 建议保留 Step7 同义词合并函数，即使回滚也可最小保留收益。

## 后续优化（可选）

1. 去重键升级为 `name + description`，降低“同名不同义”误合并风险；  
2. Step9 增加质量指标：`duplicate_term_name_ratio`，超阈值触发返工；  
3. 在 Step5 增加“与主术语库相似度”打分，低于阈值才允许写入分支术语。

## 关联文件

- `src/mining_agents/steps/step5_branch_sop_parallel.py`
- `src/mining_agents/steps/step7_config_assembly.py`
- `changelog.md`（2026-04-13 条目）
