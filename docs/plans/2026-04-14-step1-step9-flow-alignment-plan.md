# 2026-04-14 Step1-Step9 流程对齐落盘

## 背景

根据 `auto_mining_refine` 新流程，当前工程需要从“历史步骤语义”切换到“新9步语义”，并确保以下约束一致：

- Step1 先生成主SOP并人工确认（4-6节点）
- Step2 再生成澄清问题（可跳过）
- Step3 基于 Step1+Step2 结果生成全局 guideline（数量不宜超过10）
- Step6 边缘场景数量 1-3
- Step8/Step9 支持返工门控
- Step9 仅通过时生成最终配置包
- 流程支持单步/多步执行

## 已完成改造

### 1) 执行映射与目录语义

- 已将执行映射重排为：
  - Step1 -> 主SOP生成与冻结
  - Step2 -> 澄清问题生成与确认
  - Step3 -> 全局规则与术语
- 已同步 `StepManager` 与 CLI `force-rerun` 的步骤目录映射，避免功能与目录命名不一致。

### 2) Step1（主SOP）对齐

- 主SOP节点约束已统一为 `4-6`（prompt、fallback、constraints 全部同步）。
- 新增 `main_sop.md`，用于人工确认与编辑。
- 新增 `step1_sop_confirmation.json`，记录确认状态：
  - `pending/yes/no/auto`（取决于 UI/CLI 交互环境）。

### 3) Step2（澄清）对齐

- `skip_clarification=true` 时不再生成澄清问题，直接落 `skipped` 状态。
- 输出文件改为按 `step_num` 动态命名，兼容流程重排后的 Step2。

### 4) Step3（全局 guideline）对齐

- 回读路径已兼容新旧产物位置（优先新语义路径）。
- 全局 guideline 数量加上限：超过 10 自动截断并记录 warning。

### 5) Step6/Step8/Step9 质量门控

- Step6 边缘场景数量统一约束 `1-3`（生成提示 + 运行时截断）。
- Step8（配置组装）新增 `step8_assembly_gate` 返工信号。
- Step9 新增边缘场景数量硬校验，并且：
  - 校验失败时强制回 Step1 返工
  - 仅 `passed=true` 时生成 `final_parlant_config`

### 6) 执行模式

- CLI 已支持 `--execution-mode single|pipeline`。
- `single` 模式自动将 `end_step=start_step`。

### 7) 输出目录优先级修正

- `StepManager` 输出目录优先级已改为：
  1. 运行时参数（CLI `--output-dir`）
  2. 配置文件 `output_base_dir`
- 当 `--output-dir` 传入相对路径时，现按“当前工作目录”解析，不再错误地按配置文件目录解析。
- 已做 mock 单步验证，产物已正确落到：
  - `out_cli_priority_test2/step1_objective_alignment_main_sop/...`

### 8) 人工可编辑落盘路径约定

- 为便于人工定位与修改，步骤输出目录已约定为：
  - Step1: `output/step1_objective_alignment_main_sop`
  - Step2: `output/step1_requirement_clarification`
- Step2 的澄清文件固定命名：
  - 问题文件：`step1_clarification_questions.md`
  - 结构化需求：`step1_structured_requirements.md`
  - 回答文件：`step1_clarification_answers.json`
- 兼容旧链路：仍同步写入 `step2_clarification_answers.json`（同内容），避免历史脚本读取失败。

## 配置项补充

已在系统配置模板补充并对齐：

- `step8_assembly_gate`
- `step8_quality_gate`
- `step8_auto_fix_json`
- 默认步骤范围说明更新为 `1-9`

## 目前剩余建议项

1. 增加最小回归测试（覆盖 Step8/Step9 返工 metadata）。
2. 做一次 `mock` 端到端 dry-run（至少 Step1->Step3）验证新链路产物命名与上下文传递。（已完成）
3. 视需要把 `main_sop.md` 的人工修改回写到 `main_sop_backbone.json`（当前为确认记录，不自动反写）。

## 下一步执行（本轮）

- 执行 `mock` 最小链路验证：`Step1 -> Step3`。
- 检查关键产物是否齐全：
  - `step1_objective_alignment_main_sop/main_sop_backbone.json`
  - `step1_objective_alignment_main_sop/main_sop.md`
  - `step2_requirement_clarification/step2_clarification_questions.md`（若未 skip）
  - `step3_global_rules_and_glossary/agent_guidelines.json`

## 本轮验证结果补充

- `mock` + `--force-rerun` 的 `Step1 -> Step3` 已跑通。
- Step3 在 mock 环境下出现“过滤后 guideline 为空”问题，已增加 fallback 兜底并复跑通过。
