# Glossary 防重执行清单（可复用）

**日期**：2026-04-13  
**用途**：在任意业务场景复用 Step5/Step7 术语防重策略  
**配套方案**：`docs/plans/2026-04-13-glossary-dedup-generation-plan.md`

---

## 0. 预检

- [ ] Step3 已产出 `step3_glossary_master.json`
- [ ] Step5 使用 `step5_branch_sop_parallel.py` 生成分支术语
- [ ] Step7 使用 `step7_config_assembly.py` 合并术语
- [ ] 当前运行参数包含 `--force-rerun`（避免历史残留干扰）

---

## 1. Step5（生成阶段）检查项

- [ ] 已实现主术语库名称加载函数（如 `_load_existing_glossary_names`）
- [ ] 在分支术语生成提示词中注入“已有术语黑名单”
- [ ] 分支术语数量约束为 `0-5`
- [ ] 允许并鼓励 `need_glossary=false`
- [ ] 明确禁止输出主术语库已有术语（含近似表达）
- [ ] 提示词不再要求“每个分支 15-20 条覆盖四类”

**验收信号：**
- 分支 `step5_glossary_*.json` 不再普遍出现同一批通用保险词；
- 节点无新增概念时可看到 `skipped_by_model` / 空术语返回。

---

## 2. Step7（组装阶段）检查项

- [ ] 合并逻辑不再仅按 `term_id` 去重
- [ ] 内容去重键至少包含 `name`（缺失时退化 `description`）
- [ ] 重复命中时执行同义词合并（去重后保序）
- [ ] 最终仍保持 `term_id` 唯一性

**验收信号：**
- `glossary_master.json` 同名术语不重复；
- 同名术语同义词被并入一条记录中。

---

## 3. 回归命令（标准）

```powershell
$env:PYTHONUNBUFFERED="1"
$env:PYTHONIOENCODING="utf-8"
& "C:\Users\40166\.conda\envs\python3.11\python.exe" -u "egs\v0.1.0_minging_agents\main.py" `
  --mode real `
  --agent-name kyoroei_insurance_retention `
  --supported-languages "zh-CN" `
  --max-parallel 2 `
  --skip-clarification `
  --force-rerun `
  --debug True `
  --start-step 1 `
  --end-step 9 `
  --business-desc "..." `
  --business-scenario "..."
```

---

## 4. 验证口径（必须）

- [ ] 进程退出码为 `0`
- [ ] Step1~Step9 全部 `completed`
- [ ] `output/step8_validation/result.json` 为 `passed: true`
- [ ] `glossary_master.json` 重复名称键数为 `0`

建议统计脚本（PowerShell）：

```powershell
$p = "output\final_parlant_config\agents\kyoroei_insurance_retention\00_agent_base\glossary\glossary_master.json"
$j = Get-Content -Raw -Encoding UTF8 $p | ConvertFrom-Json
$dup = $j.terms | Group-Object name | Where-Object { $_.Count -gt 1 }
"total_terms=$($j.terms.Count)"
"duplicate_name_keys=$($dup.Count)"
```

---

## 5. 常见异常与处理

### A. 仍大量重复
- 检查 Step5 提示词是否残留“15-20条覆盖四类”硬约束；
- 检查 Step7 是否仍在走旧分支（仅按 term_id 去重）。

### B. 术语过少（疑似过度抑制）
- 允许分支术语为 0 是设计目标；
- 若业务确需更多增量术语，建议上调上限到 8，但保持“禁止重复主术语库”。

### C. 同名不同义被合并
- 去重键从 `name` 升级为 `name+description`；
- 在 Step9 加“同名不同义检查”报告项。

---

## 6. 推广到其他 Agent 包

- [ ] 仅替换 `--agent-name` / 业务描述重跑
- [ ] 复用同一验证脚本统计重复
- [ ] 将统计结果写入 `changelog.md`（术语总数 + 重复键数）

---

## 7. 完成标准（DoD）

- [ ] 代码修改已落盘（Step5 + Step7）
- [ ] 文档方案已落盘（plan）
- [ ] 回归通过（1→9，exit code 0）
- [ ] 术语重复键为 0
- [ ] 变更已记录到 `changelog.md`
