# Agent 产物偏差修复 - 执行清单

## 说明

本清单基于：

- `docs/plans/2026-04-10-agent-output-gap-fix-plan.md`
- `docs/dev_docs/parlant_agent_config/README.md`
- `docs/dev_docs/design_docs/config_manager/parlant_agent_config_generate_design.md`

目标是把方案转为可直接执行的开发任务，按优先级落地。

## 里程碑

1. M1：补齐运行时必需字段（metadata + variables）
2. M2：补齐 retrievers 与工具实现占位
3. M3：语言一致性与字段规范化
4. M4：Step8 契约门禁与回归

---

## M1：运行时字段补齐（P0）

### T1.1 Step7 写入 metadata 必需业务字段

**文件**：`src/mining_agents/steps/step7_config_assembly.py`

**改动点**：

- 在 `metadata_payload` 组装处增加：
  - `target_market`
  - `primary_use_case`
  - `tone`
  - `variables`（数组）
- `variables` 最少 3 项，推荐 5 项。

**建议函数新增**：

- `_infer_target_market(context: Dict[str, Any]) -> str`
- `_infer_primary_use_case(context: Dict[str, Any]) -> str`
- `_build_runtime_variables(context: Dict[str, Any]) -> List[dict]`

**完成标准（DoD）**：

- `00_agent_base/agent_metadata.json` 包含上述字段；
- 字段非空且结构可 JSON 解析。

---

### T1.2 对 variables 做运行时优先落盘

**文件**：`src/mining_agents/steps/step7_config_assembly.py`

**改动点**：

- 确保 `variables` 至少存在于：
  - `agent_metadata.json.variables`
- 可选：同时输出 `00_agent_base/runtime_variables.json`，并在 metadata 中记录引用。

**完成标准（DoD）**：

- 不依赖 `agent_semantic.json` 也能读取变量定义；
- 变量项均包含 `title` 与 `description`。

---

## M2：retrievers 与工具落盘补齐（P0）

### T2.1 生成 retriever 定义（语义层 + 运行层）

**文件**：

- `src/mining_agents/steps/step7_config_assembly.py`
- （可选）`src/mining_agents/templates/domain_profiles.json`

**改动点**：

- 生成 `retrievers` 语义摘要（可落盘到 `agent_semantic.json`）；
- 至少生成一个 retriever 工具目录：
  - `03_tools/<retriever_id>/tool_meta.json`

**建议函数新增**：

- `_build_retrievers(context: Dict[str, Any]) -> List[dict]`
- `_write_retriever_tools(agent_root: Path, retrievers: List[dict]) -> List[str]`

**完成标准（DoD）**：

- `03_tools` 下存在 retriever 工具元数据；
- retriever 能从产物中被追溯。

---

### T2.2 工具实现占位文件补齐

**文件**：`src/mining_agents/steps/step7_config_assembly.py`

**改动点**：

- 对每个 `03_tools/<tool_id>/` 目录补充 `tool_impl.py`（最小可运行占位）。

**占位行为建议**：

- 返回结构化错误：`{"implemented": false, "reason": "placeholder"}`；
- 保持签名稳定，后续可替换真实实现。

**完成标准（DoD）**：

- 所有工具目录至少包含 `tool_meta.json` + `tool_impl.py`。

---

## M3：规范化与语言一致性（P1）

### T3.1 组装后字段规范化

**文件**：`src/mining_agents/steps/step7_config_assembly.py`

**改动点**：

- 对 Journey 关联字段统一：
  - 仅保留 `parent_state_id`（或团队约定的单一字段）
  - 移除重复语义字段（如 `parent_node_id`）

**建议函数新增**：

- `_normalize_journey_link_fields(sop_data: dict) -> dict`

**完成标准（DoD）**：

- 分支/边缘 SOP 关联字段不冲突、不重复。

---

### T3.2 语言一致性规范化

**文件**：

- `src/mining_agents/steps/step7_config_assembly.py`
- （可选）`src/mining_agents/utils/language_utils.py`

**改动点**：

- 在 `default_language=en-US` 时，对模板固定中文进行替换；
- 对关键字段做语言一致性检查（不满足时打标并进入 Step8 门禁）。

**完成标准（DoD）**：

- 关键文本字段与 `default_language` 一致；
- 明显中文残留被识别并阻断或返工。

---

## M4：Step8 契约门禁（P0/P1）

### T4.1 新增产物契约校验器

**文件（建议）**：

- `src/mining_agents/steps/step8_validation.py`（或现有 Step8 handler）

**校验项**：

1. 文件存在性：
   - `agent_metadata.json`
   - `agent_guidelines.json`
   - `02_journeys/*` 必需核心文件
   - `03_tools/*/tool_meta.json`
2. 字段完整性：
   - `target_market`、`primary_use_case`、`variables`
3. retrievers 可追溯性：
   - 语义层或运行层至少一处存在
4. 工具完整性：
   - 若策略要求，强制 `tool_impl.py`
5. fallback 门禁：
   - 若关键模块 fallback 且质量低于阈值，则失败

**完成标准（DoD）**：

- 不符合契约时 Step8 失败并输出可读报告；
- 符合契约时产物可稳定通过。

---

## 回归计划

### R1：最小静态校验

- `python -m py_compile` 覆盖改动文件；
- lints 无新增错误。

### R2：功能回归（mock）

- `step1-8` with `--supported-languages "en-US"`；
- 检查 metadata 字段补齐与工具文件完整性。

### R3：功能回归（real）

- `step1-8` with real model；
- 验证：
  - 关键字段存在
  - retrievers 可追溯
  - 语言一致性
  - Step8 门禁生效

### R4：中英对照回归

- 中文业务描述 + `zh-CN`
- 英文业务描述 + `en-US`
- 比较产物字段完整性与语言一致性。

---

## 建议工时（参考）

- M1：0.5 天
- M2：0.5 天
- M3：0.5 天
- M4：0.5 天
- 回归与修补：0.5 天

总计：2.5 天（单人）

---

## 交付验收清单（最终）

- [ ] `agent_metadata.json` 包含 `target_market` / `primary_use_case` / `variables`
- [ ] `variables` 运行时可读取，不仅在语义层
- [ ] retrievers 在语义层与运行层可追溯
- [ ] `03_tools/*` 满足 `tool_meta.json`（+ `tool_impl.py` 若启用强校验）
- [ ] Journey 关联字段规范统一
- [ ] `default_language` 与关键内容一致
- [ ] Step8 门禁可阻断不合规产物

