# Step1-Step9 执行与人工介入说明（Windows/PowerShell）

## 1. 目标

本文档用于稳定复现以下流程：

1. 先单独执行 Step1，人工修改 Step1 产物；
2. 再单独执行 Step2，人工填写 Step2 答案；
3. 最后从 Step3 一次性执行到 Step9（中间不再人工介入）。

---

## 2. 执行前准备

- 工作目录：`E:\cursorworkspace\c002_parlant_config_manager1`
- Python：建议 conda 的 Python 3.11
- 命令统一使用（实时日志）：

```powershell
Set-Location "E:\cursorworkspace\c002_parlant_config_manager1"
python -u egs/v0.1.0_minging_agents/main.py ...
```

> 说明：如果需要强制重跑某一步，增加参数 `--force-rerun`。

---

## 3. 第一步（Step1）

### 3.1 执行命令

```powershell
Set-Location "E:\cursorworkspace\c002_parlant_config_manager1"
python -u egs/v0.1.0_minging_agents/main.py --start-step 1 --end-step 1 --business-desc "<你的业务描述>"
```

### 3.2 主要生成结果

目录：`output/step1_objective_alignment_main_sop`

关键文件（以当前实现为准）：

- `main_sop.md`（人工可读/可改）
- `main_sop_backbone.json`（机器结构）
- `step1_task_breakdown.json`
- `step1_task_breakdown.md`
- `step1_react_conversation_log.md`
- `step1_sop_confirmation.json`

### 3.3 需要人工修改的文件

- **必须人工确认/修改**：`output/step1_objective_alignment_main_sop/main_sop.md`

建议仅保留并维护这三个字段结构：

- `## N. <English Title>`
- `- node_name: <中文节点关键描述>`
- `- node_id: \`node_XXX\``

---

## 4. 第二步（Step2）

### 4.1 执行命令

```powershell
Set-Location "E:\cursorworkspace\c002_parlant_config_manager1"
python -u egs/v0.1.0_minging_agents/main.py --start-step 2 --end-step 2 --business-desc "<你的业务描述>"
```

### 4.2 主要生成结果

目录：`output/step2_requirement_clarification`

关键文件：

- `step2_questions.json`
- `step2_clarification_questions.md`
- `step2_clarification_answers.json`
- `step2_structured_requirements.md`
- `user_feedback.md`

### 4.3 需要人工修改的文件

- **必须人工填写答案**：`output/step2_requirement_clarification/step2_clarification_answers.json`

要求：

- 每个问题的 `answer` 字段必须填写有效内容；
- 不能保留占位符/空值，否则 Step3 注入时会被判定为“有效回答=0”。

---

## 5. 第三步到最后一步（Step3-Step9，一次性执行）

> 这一步必须在 Step1 的 `main_sop.md` 和 Step2 的 `step2_clarification_answers.json` 人工修改完成后执行。

### 5.1 一次性执行命令

```powershell
Set-Location "E:\cursorworkspace\c002_parlant_config_manager1"
python -u egs/v0.1.0_minging_agents/main.py --start-step 3 --end-step 9 --business-desc "<你的业务描述>"
```

### 5.2 会自动使用的人工输入

CLI 续跑注入会优先读取：

- Step1：`output/step1_objective_alignment_main_sop/main_sop.md`
- Step2：`output/step2_requirement_clarification/step2_clarification_answers.json`

---

## 6. Step3-Step9 关键产物速查

- Step3：`output/step3_global_rules_and_glossary`
  - `step3_refined_main_sop.md`
  - `step3_refined_main_sop.json`
  - 全局 guideline / glossary 相关文件
- Step4：`output/step4_user_profile`
- Step5：`output/step5_branch_sop_parallel`
- Step6：`output/step6_edge_cases`
- Step7（提取 canned/observations）：`output/step_extract_canned_obs`
- Step8（配置组装）：`output/step7_config_assembly`
- Step9（最终校验）：`output/step8_validation`
  - `step9_validation_report.md`
  - `step9_compliance_certificate.json`

最终可交付目录：

- `output/final_parlant_config`

---

## 7. 推荐执行顺序（可直接照抄）

```powershell
# 1) Step1
Set-Location "E:\cursorworkspace\c002_parlant_config_manager1"
python -u egs/v0.1.0_minging_agents/main.py --start-step 1 --end-step 1 --business-desc "<你的业务描述>"

# [人工编辑] output/step1_objective_alignment_main_sop/main_sop.md

# 2) Step2
python -u egs/v0.1.0_minging_agents/main.py --start-step 2 --end-step 2 --business-desc "<你的业务描述>"

# [人工编辑] output/step2_requirement_clarification/step2_clarification_answers.json

# 3) Step3-Step9 一次执行
python -u egs/v0.1.0_minging_agents/main.py --start-step 3 --end-step 9 --business-desc "<你的业务描述>"
```

---

## 8. 验收标准

检查文件：`output/step8_validation/result.json`

- `passed = true`
- `rework_required = false`
- `quality_score >= 通过阈值（建议 90+）`

并确认最终目录存在：

- `output/final_parlant_config`

