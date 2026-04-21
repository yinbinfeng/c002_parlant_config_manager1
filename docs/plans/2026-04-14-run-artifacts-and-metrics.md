# 2026-04-14 运行产物清单与指标（Step2 + Step3-9）

## 执行范围

- Step2：单步重跑验证（`--start-step 2 --end-step 2 --force-rerun`）
- Step3-9：全链路强制重跑（`--start-step 3 --end-step 9 --force-rerun`）
- 业务与参数：
  - `agent_name=kyoroei_insurance_retention`
  - `supported_languages=zh-CN`
  - `mode=real`
  - `private_knowledge_source=tests/fixtures/private_knowledge.from_image.json`

## 关键结论

1. Step2 已成功重跑，主干 SOP 重新冻结，节点数 5。
2. Step3-9 已成功强制重跑，7 个步骤全部完成，失败数 0。
3. Step9 校验通过（`passed=true`，质量分 `100`，无 schema/状态机/契约错误）。
4. 澄清回答文件已就位：`output/step1_requirement_clarification/step1_clarification_answers.json`（7 条）。
5. 私域知识已启用且被使用（28 条）。

## 产物路径（核心）

### Step1（澄清）

- `output/step1_requirement_clarification/step1_clarification_questions.md`
- `output/step1_requirement_clarification/step1_clarification_answers.json`

### Step2（目标对齐与主干）

- `output/step2_objective_alignment_main_sop/result.json`
- `output/step2_objective_alignment_main_sop/main_sop_backbone.json`
- `output/step2_objective_alignment_main_sop/debate_transcript.md`

### Step3-9（后续全链路）

- `output/step3_global_rules_and_glossary/result.json`
- `output/step4_user_profile/result.json`
- `output/step5_branch_sop_parallel/result.json`
- `output/step6_edge_cases/result.json`
- `output/step_extract_canned_obs/result.json`
- `output/step7_config_assembly/result.json`
- `output/step8_validation/result.json`

### 组装后的 Parlant 配置包

- `output/parlant_agent_config/agents/kyoroei_insurance_retention/`
- `output/final_parlant_config`

## 校验指标摘录

来源：`output/step8_validation/result.json`

- `passed`: true
- `json_files_checked`: 49
- `json_parse_errors`: 0
- `schema_errors`: 0
- `state_machine_issues`: 0
- `contract_issues`: 0
- `quality_score`: 100
- `rework_required`: false

## 性能指标摘录（Step3-9 强制重跑）

来源：`output/performance_report.json`

- 总耗时：`192.97s`
- Agent 调用：`7`
- LLM 调用：`17`
- Tavily 调用：`1`
- 步骤耗时：
  - Step3: `55.53s`
  - Step4: `41.62s`
  - Step5: `56.76s`
  - Step6: `37.53s`
  - Step7: `0.06s`
  - Step8: `0.17s`
  - Step9: `0.38s`

## 备注

- 若需再次验证 Step3-9，务必加 `--force-rerun`，否则会被状态文件判定为已完成并跳过。
- 当前配置包产物可直接用于下游评审或集成测试。
