# 私域知识可选注入方案（Optional Private Knowledge Injection）

## 背景
当前系统已具备私域相关配置入口：
- `system_config.yaml` 中存在 `private_data`
- CLI 存在 `--excel-file` 参数

但现有主链路中，私域知识尚未形成稳定的数据通道与步骤注入机制，表现为：
- `context` 未统一携带 `private_knowledge`
- Step2/Step5 等关键步骤未按开关条件注入私域信息

目标是实现“私域知识**可选**注入”：默认关闭，不影响现有流程；显式开启时生效，并可追踪。

## 目标与原则
1. **默认兼容**：不开启私域时，行为与当前版本保持一致。
2. **显式开启**：仅在用户或配置明确开启时注入私域知识。
3. **可观测可追溯**：每步产物可确认是否启用/使用私域知识。
4. **失败策略可配置**：缺失私域文件时可选择“自动跳过”或“直接失败”。

## 行为真值表
定义：
- `E` = `private_data.enabled`
- `P` = 私域路径可用（CLI `--excel-file` 或配置 `excel_file_path`）
- `F` = 文件存在
- `S` = `auto_skip_if_missing`

| E | P | F | S | 注入私域 | 流程结果 | 说明 |
|---|---|---|---|---|---|---|
| false | * | * | * | 否 | 继续 | 完全走现有逻辑 |
| true | false | * | true | 否 | 继续 | warning：启用私域但未提供路径，自动跳过 |
| true | false | * | false | 否 | 失败 | error：启用私域但未提供路径 |
| true | true | true | * | 是 | 继续 | 加载并注入 |
| true | true | false | true | 否 | 继续 | warning：路径不存在，自动跳过 |
| true | true | false | false | 否 | 失败 | error：路径不存在且不允许跳过 |

## 范围与非目标
### 范围
- 私域知识加载与标准化
- context 注入开关
- Step2 / Step5 条件注入
- 元数据记录与可观测性

### 非目标（本期不做）
- 完整 RAG/向量检索系统
- 复杂冲突消解引擎（仅实现优先级策略）
- 全步骤全面重构（先覆盖高收益步骤）

## 实施方案

### 阶段1：数据通道打通（最小可用）
#### 1) 新增私域加载器
新增文件：
- `src/mining_agents/utils/private_knowledge_loader.py`

建议接口：
- `load_private_knowledge(excel_path: str) -> dict`
- 返回标准化结构：
```json
{
  "version": "2026-04-08",
  "source": "excel",
  "glossary": [],
  "objections": [],
  "compliance_rules": [],
  "journey_hints": [],
  "canned_response_hints": []
}
```

#### 2) CLI 中央判定
修改：
- `src/mining_agents/cli.py`

新增逻辑：
- 合并 `private_data` 配置与 `--excel-file`（CLI 优先）
- 按真值表判定是否加载
- 将结果注入 `context`：
  - `private_knowledge_enabled: bool`
  - `private_knowledge: dict | None`
  - `private_knowledge_source: str`
  - `private_knowledge_reason: str`（用于 skip/error 说明）

### 阶段2：关键步骤条件注入（高收益）
#### 3) Step2 注入（主干与目标更贴业务）
修改：
- `src/mining_agents/steps/step2_objective_alignment_main_sop.py`

规则：
- 当 `private_knowledge_enabled=true` 时，在 DeepResearch brief 与主SOP生成提示中附加：
  - 私域术语（glossary）
  - 私域高频拒绝/异议模式（objections）
  - 私域合规要点（compliance_rules）
- 当 `false` 时，不追加任何私域段落。

#### 4) Step5 注入（二级域挖掘提升）
修改：
- `src/mining_agents/steps/step5_branch_sop_parallel.py`

规则：
- 当 `private_knowledge_enabled=true` 时，在分支任务提示中附加：
  - `journey_hints`
  - `objections`
  - `canned_response_hints`
- 注入后仍保留现有“与全局 guideline 去重”流程，不改变既有去重策略。

### 阶段3：可观测性与回归
#### 5) 元数据记录
在 Step2/Step5 返回 `metadata` 中增加：
- `private_knowledge_enabled`
- `private_knowledge_used`
- `private_knowledge_items_count`

#### 6) 验证建议
- Case A：`enabled=false`，产物与基线一致（允许轻微随机波动）
- Case B：`enabled=true` + 文件存在，产物出现私域术语/分支提示
- Case C：`enabled=true` + 文件缺失 + `auto_skip=true`，流程继续且有 warning
- Case D：`enabled=true` + 文件缺失 + `auto_skip=false`，流程报错终止

## 配置与参数约定
沿用并强化以下字段语义：
- `private_data.enabled`：总开关（默认 `false`）
- `private_data.excel_file_path`：配置侧路径（可为空）
- `private_data.auto_skip_if_missing`：缺失是否自动跳过（默认 `true`）

CLI 优先级建议：
1. `--excel-file`
2. `private_data.excel_file_path`

## 冲突策略
当信息冲突时采用：
1. 监管/法律硬约束 > 私域经验
2. 私域经验 > 公域泛化结论
3. 对冲突项打标 `needs_manual_review`（后续可扩展）

## 风险与缓解
- 风险：私域数据质量不稳定  
  缓解：加载器做字段校验与空值过滤，必要时降级为“未启用私域”。
- 风险：提示词过长导致效果下降  
  缓解：对私域注入内容进行 Top-K 截断与摘要。
- 风险：误以为已注入但实际未生效  
  缓解：metadata 固定记录 `private_knowledge_used`。

## 里程碑
- M1（0.5天）：CLI 判定 + context 注入 + loader 框架
- M2（0.5天）：Step2/Step5 条件注入
- M3（0.5天）：metadata 与回归验证

## 验收标准
1. 默认不开启时，对既有流程零破坏。
2. 开启且私域文件可用时，Step2/Step5 产物可见私域影响。
3. 缺失文件时行为符合真值表。
4. 日志与结果元数据可追溯私域注入状态。
