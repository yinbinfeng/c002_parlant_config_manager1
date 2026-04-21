# Agent 产物偏差修复方案（对齐 Parlant 设计与 README）

## 背景

当前 `output/parlant_agent_config/agents/car` 的产物已具备基础目录结构，但与设计文档和 `docs/dev_docs/parlant_agent_config/README.md` 仍有偏差，主要集中在：

1. 字段缺失：`target_market`、`primary_use_case`、`retrievers`、`variables`；
2. 工具落盘不完整：`03_tools` 缺少 `tool_impl.py`；
3. 语言一致性不足：`default_language=en-US` 下仍出现中文内容；
4. fallback 质量门禁不足：降级产物可通过但语义不达标；
5. 部分关联字段表达不统一（父子关联字段并存）。

本方案用于作为后续实现基线，确保“结构正确 + 字段完整 + 语言一致 + 可运行”。

## 目标

1. 使产物严格对齐设计与 README 映射要求；
2. 关键字段在运行时可读取（非仅语义层）；
3. 保证 `supported_languages/default_language` 与内容一致；
4. 建立 Step8 质量门禁，阻止不合格产物进入最终输出。

## 非目标

- 不重构全流程架构；
- 不引入复杂多语言翻译系统；
- 不改变既有 8 步流程编排顺序。

## 规范依据

- 设计文档：`docs/dev_docs/design_docs/config_manager/parlant_agent_config_generate_design.md`
- 字段映射与落盘优先级：`docs/dev_docs/parlant_agent_config/README.md`

## 核心偏差与修复策略

### P0：关键字段缺失（必须先修）

**问题**：`agent_metadata.json` 缺少 `target_market`、`primary_use_case`、`variables`。  
**依据**：README 映射明确这些字段应落盘在 `00_agent_base/agent_metadata.json`，且 `variables` 必须运行时可读取。

**修复**：
- 在 Step7 组装阶段补全以下字段：
  - `target_market`
  - `primary_use_case`
  - `tone`
  - `variables`（最小不少于 3，推荐 5+）
- 生成规则：
  - 从 `business_desc` + 行业关键词推导；
  - 若无法推导，使用行业模板默认值；
  - 按 `primary_language` 输出内容。

### P0：retrievers 缺失（必须先修）

**问题**：当前产物缺少可追溯的 `retrievers` 能力定义。  
**依据**：README 推荐 `retrievers` 工具化落盘至 `03_tools/*/tool_meta.json`（必要时加 `tool_impl.py`）。

**修复**：
- 增加 retriever 模板生成：
  - `retriever_product_catalog`
  - `retriever_policy_knowledge`（或行业等价）
- 落盘策略：
  - 语义层：`00_agent_base/agent_semantic.json`（摘要）
  - 运行层：`03_tools/<retriever_id>/tool_meta.json`
  - 可选：`tool_impl.py` 占位实现

### P0：工具目录缺少 tool_impl.py（高优先级）

**问题**：仅有 `tool_meta.json`，无实现文件。  
**依据**：设计文档示例包含 `tool_meta.json + tool_impl.py`。

**修复**：
- Step7 写工具时同步生成 `tool_impl.py`（最小占位版）；
- 对无实现工具，明确注释为占位并返回结构化未实现响应；
- Step8 校验：每个工具目录必须含 `tool_meta.json`，可选强制 `tool_impl.py`。

### P1：语言一致性不足（建议同批修）

**问题**：`en-US` 产物中残留中文文本。  
**修复**：
- 在 Step7 后增加内容规范化器（normalizer）：
  - 对固定模板文案按 `primary_language` 替换；
  - 对无法翻译字段标注待返工；
- Step8 增加语言抽检：
  - `default_language=en-US` 时，关键文本字段禁止中文字符（白名单字段除外）。

### P1：fallback 产物质量门禁不足

**问题**：fallback 产物可通过但语义偏通用，脱离业务场景。  
**修复**：
- fallback 模板按语言+行业双维度生成；
- Step8 门禁：若出现 `fallback_source` 且质量评分低于阈值，则阻断并触发返工。

### P2：父子关联字段规范不统一

**问题**：`parent_state_id` 与 `parent_node_id` 并存。  
**修复**：
- 统一为单一字段（建议 `parent_state_id`）；
- Step7 正常化迁移，Step8 校验禁止重复语义字段并存。

## 目标产物结构（补齐后）

```text
agents/<agent_name>/
├── 00_agent_base/
│   ├── agent_metadata.json        # 含 target_market / primary_use_case / variables
│   ├── agent_observability.json
│   ├── agent_user_profiles.json
│   └── agent_semantic.json        # 含 retrievers 语义摘要（推荐）
├── 01_agent_rules/
│   ├── agent_guidelines.json
│   ├── agent_observations.json
│   └── agent_canned_responses.json
├── 02_journeys/
│   └── ... (sop/sop_guidelines/sop_observations)
└── 03_tools/
    ├── <tool_or_retriever_id>/
    │   ├── tool_meta.json
    │   └── tool_impl.py
    └── ...
```

## 字段模板策略（行业模板库）

建议维护模板文件：`src/mining_agents/templates/domain_profiles.json`

- 维度：`automotive` / `medical` / `finance` / `default`
- 每个模板提供：
  - `target_market`
  - `primary_use_case`
  - `tone`
  - `variables[]`
  - `retrievers[]`

规则：
- 优先按行业匹配模板；
- 次选按关键词推断；
- 失败则回退 `default` 模板；
- 全部按 `primary_language` 渲染文案。

## 实施步骤（建议顺序）

1. **Step7 补全 metadata 字段**
   - 写入 `target_market`、`primary_use_case`、`tone`、`variables`；
2. **Step7 生成 retrievers 落盘**
   - 写入 `03_tools/<retriever_id>/tool_meta.json`（可选 `tool_impl.py`）；
3. **Step7 增加 normalizer**
   - 统一父子字段，清理语言残留；
4. **Step8 增加契约校验**
   - 文件存在、字段完整、语言一致、fallback 门禁；
5. **回归验证**
   - real 模式 step1-8（中英文各一条）；
   - 报告包含通过项与阻断项。

## Step8 门禁清单（建议硬性）

- `agent_metadata.json` 必须包含：
  - `target_market`（非空）
  - `primary_use_case`（非空）
  - `variables`（数组，长度 >= 3）
- `retrievers` 至少在一处可追溯：
  - `agent_semantic.json.retrievers` 或 `03_tools/*` 中 retriever 工具
- 工具目录最小完整性：
  - `tool_meta.json` 必须存在
  - `tool_impl.py` 视策略可选/必选（建议必选）
- 语言一致性：
  - `default_language=en-US` 时，关键文本字段中文比例阈值 <= 允许值
- fallback 门禁：
  - 若 `fallback_source` 存在且评分低于阈值，阻断输出。

## 验收标准

1. `car` 产物中可见 `target_market`、`primary_use_case`、`variables`；
2. retriever 能力可在 `03_tools` 与/或 `agent_semantic.json` 追溯；
3. `default_language` 与关键内容一致；
4. 目录与文件满足设计要求（包括工具实现文件策略）；
5. Step8 对不合格产物能稳定阻断并给出可读错误。

## 风险与注意事项

1. 语言一致性检查需避免误伤（专有名词、ID、代码块）；
2. fallback 全阻断可能影响可用性，建议先“可配置门禁阈值”；
3. 模板化补全需避免过度通用，行业关键词提取质量要同步优化。

