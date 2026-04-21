# Parlant Agent 配置管理项目

## 项目概述

本项目实现了基于 Parlant 框架的多 Agent 配置管理系统，支持多个业务线 Agent 的完全隔离配置管理。

**Agent 业务语义清单**以同目录下的 `agent_definitions.seed.json` 为准：该文件列出全部 Agent 及其身份、运行态、旅程与能力要素（工具、检索器、话术、变量等），与下方 `agents/` 落盘目录配合使用——前者偏「目录与语义定义」，后者偏「可构建、可部署的 Parlant 配置树」。

## 目录结构

```
parlant_agent_config/
├── agent_definitions.seed.json     # Agent 列表与语义定义（Seed）
├── README.md
├── agents/                         # 所有独立 Agent 的存放目录
│   ├── medical_customer_service_agent/  # 医疗客服 Agent
│   │   ├── 00_agent_base/              # Agent 基础配置
│   │   ├── 01_agent_rules/             # Agent 全局规则
│   │   ├── 02_journeys/                # SOP 业务流程
│   │   └── 03_tools/                   # Agent 专属工具
│   └── airline_customer_service_agent/  # 航空客服 Agent
│       ├── 00_agent_base/
│       ├── 01_agent_rules/
│       ├── 02_journeys/
│       └── 03_tools/
└── automation/                     # 自动化构建脚本
    └── build_agent.py             # Agent 配置构建工具
```

## 快速开始

### 1. 构建单个 Agent

```bash
cd parlant_agent_config/automation
python build_agent.py --agent medical_customer_service_agent
```

### 2. 构建所有 Agent

```bash
cd parlant_agent_config/automation
python build_agent.py --all
```

### 3. 查看帮助

```bash
python build_agent.py --help
```

## Agent 定义清单（`agent_definitions.seed.json`）

JSON 顶层为对象，包含键 **`agents`**：Agent 对象数组。每个 Agent 包含以下字段（名称与 Seed 中一致）。

### JSON Schema 纲要（Draft 7）

下列纲要用于校验或代码生成时对齐结构；**非**仓库内已生成的 `.schema.json` 文件，若与真实 Seed 有出入，以 `agent_definitions.seed.json` 为准。

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "$id": "https://example.local/schemas/agent_definitions.seed.json",
  "title": "AgentDefinitionsSeed",
  "type": "object",
  "required": ["agents"],
  "additionalProperties": false,
  "properties": {
    "agents": {
      "type": "array",
      "items": { "$ref": "#/definitions/agent" }
    }
  },
  "definitions": {
    "titledDescription": {
      "type": "object",
      "required": ["title", "description"],
      "additionalProperties": false,
      "properties": {
        "title": { "type": "string" },
        "description": { "type": "string" }
      }
    },
    "journeyStage": {
      "type": "object",
      "additionalProperties": true,
      "properties": {
        "id": { "type": "string" },
        "label": { "type": "string" },
        "goal": { "type": "string" },
        "trigger": { "type": "string" },
        "output": { "type": "string" }
      }
    },
    "agent": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "id": { "type": "string" },
        "status": { "type": "string" },
        "runtime_enabled": { "type": "boolean" },
        "runtime_binding_name": { "type": "string" },
        "name": { "type": "string" },
        "description": { "type": "string" },
        "target_market": { "type": "string" },
        "primary_use_case": { "type": "string" },
        "tone": { "type": "string" },
        "supported_languages": {
          "type": "array",
          "items": { "type": "string" }
        },
        "journey": {
          "type": "object",
          "additionalProperties": false,
          "properties": {
            "title": { "type": "string" },
            "description": { "type": "string" },
            "stages": {
              "type": "array",
              "items": { "$ref": "#/definitions/journeyStage" }
            }
          }
        },
        "guidelines": {
          "type": "object",
          "additionalProperties": false,
          "properties": {
            "global": {
              "type": "array",
              "items": { "$ref": "#/definitions/titledDescription" }
            },
            "objection": {
              "type": "array",
              "items": { "$ref": "#/definitions/titledDescription" }
            },
            "long_tail": {
              "type": "array",
              "items": { "$ref": "#/definitions/titledDescription" }
            }
          }
        },
        "glossary": {
          "type": "array",
          "items": { "$ref": "#/definitions/titledDescription" }
        },
        "tools": {
          "type": "array",
          "items": { "$ref": "#/definitions/titledDescription" }
        },
        "retrievers": {
          "type": "array",
          "items": { "$ref": "#/definitions/titledDescription" }
        },
        "canned_responses": {
          "type": "array",
          "items": { "$ref": "#/definitions/titledDescription" }
        },
        "variables": {
          "type": "array",
          "items": { "$ref": "#/definitions/titledDescription" }
        }
      }
    }
  }
}
```

说明：`additionalProperties: false` 仅约束「仅出现文档列出的键」；若后续 Seed 增加字段，需同步放宽或扩展 `definitions.agent.properties`。

### 最小示例（节选）

```json
{
  "agents": [
    {
      "id": "example-agent",
      "status": "runtime-ready",
      "runtime_enabled": true,
      "runtime_binding_name": "Example Agent",
      "name": "Example Agent",
      "description": "能力概述。",
      "target_market": "目标客群或区域。",
      "primary_use_case": "主要解决的问题或场景。",
      "tone": "语气与风格约束。",
      "supported_languages": ["English", "中文"],
      "journey": {
        "title": "旅程标题",
        "description": "旅程说明。",
        "stages": [
          {
            "id": "opening",
            "label": "开场",
            "goal": "阶段目标。",
            "trigger": "进入条件。",
            "output": "阶段产出。"
          }
        ]
      },
      "guidelines": {
        "global": [
          { "title": "合规开场", "description": "简述要求。" }
        ],
        "objection": [],
        "long_tail": []
      },
      "glossary": [
        { "title": "术语 A", "description": "释义。" }
      ],
      "tools": [
        { "title": "tool_example", "description": "工具用途。" }
      ],
      "retrievers": [],
      "canned_responses": [],
      "variables": []
    }
  ]
}
```

### 标识与运行态

| 字段 | 说明 |
|------|------|
| `id` | Agent 唯一标识符。 |
| `status` | 生命周期或就绪状态（如是否已可用于运行时）。 |
| `runtime_enabled` | 是否启用运行时绑定（布尔值）。 |
| `runtime_binding_name` | 运行时绑定或对外展示用的名称（可与 `name` 一致或用于区分绑定键）。 |

### 业务描述

| 字段 | 说明 |
|------|------|
| `name` | 展示名称。 |
| `description` | 能力概述与边界说明。 |
| `target_market` | 目标市场或客群描述。 |
| `primary_use_case` | 主要使用场景与价值。 |
| `tone` | 语气与沟通风格要求。 |
| `supported_languages` | 支持的语言列表（字符串数组）。 |

### 旅程 `journey`

对象，描述端到端业务流程语义（非落盘 SOP 文件本身，而是设计层摘要）。

| 字段 | 说明 |
|------|------|
| `title` | 旅程标题。 |
| `description` | 旅程整体说明。 |
| `stages` | 阶段数组；每阶段通常包含 `id`、`label`、`goal`、`trigger`、`output`（阶段目标、进入条件与产出）。 |

### 指南 `guidelines`

对象，按场景分组；每组为 **`title` + `description`** 的条目数组。

| 分组键 | 典型含义 |
|--------|----------|
| `global` | 全局行为与合规类指南。 |
| `objection` | 异议处理类。 |
| `long_tail` | 长尾或复杂场景补充。 |

### 术语 `glossary`

`{ "title": "…", "description": "…" }` 数组：领域术语名与释义。

### 工具与检索

| 字段 | 说明 |
|------|------|
| `tools` | 工具能力列表；每项为 `title`（工具名或标识）与 `description`（用途说明）。 |
| `retrievers` | 检索器列表；结构同 `tools`，用于知识检索类能力。 |

### 话术与变量

| 字段 | 说明 |
|------|------|
| `canned_responses` | 模板话术条目；每项 `title` + `description`。 |
| `variables` | 会话或业务变量；每项 `title` + `description`（变量语义与用途）。 |

以上 Seed 字段与 `agents/` 下 `00_agent_base`、`01_agent_rules`、`02_journeys`、`03_tools` 等落盘内容在职责上对应：Seed 做**统一目录与语义摘要**，目录树承载**具体 JSON/Python 实现**。

## Agent 配置落盘映射（字段 -> 目录/文件）

本节将 `agent_definitions.seed.json` 的字段，明确映射到 `agents/<agent_name>/` 下的目录与文件，避免“知道字段但不知道落在哪里”。

### 一、字段总映射（推荐）

| Seed 字段 | 推荐落盘目录 | 推荐文件 | 说明 |
|------|------|------|------|
| `id` / `status` / `runtime_enabled` / `runtime_binding_name` | `00_agent_base` | `agent_metadata.json` | 运行态与绑定信息，构建器优先读取。 |
| `name` / `description` / `target_market` / `primary_use_case` / `tone` / `supported_languages` | `00_agent_base` | `agent_metadata.json` | Agent 基础业务画像。 |
| `journey` | `02_journeys` | `<journey>/sop.json`（主流程） | 语义摘要要展开为状态机。 |
| `guidelines.global` | `01_agent_rules` | `agent_guidelines.json` | 全局规则（含排除/依赖）。 |
| `guidelines.objection` / `guidelines.long_tail` | `01_agent_rules` 或 `02_journeys` | `agent_guidelines.json` / `sop_guidelines.json` | 视适用范围决定放全局或 SOP 局部。 |
| `glossary` | `00_agent_base/glossary` | `*.json`（如 `medical_terms.json`） | 领域术语建议按主题拆分。 |
| `tools` | `03_tools/<tool_id>` | `tool_meta.json` + `tool_impl.py` | 工具声明与实现分离。 |
| `retrievers` | `03_tools/<retriever_id>` 或 `01_agent_rules` | `tool_meta.json`（若实现为工具）/ 规则文件（若仅策略） | 推荐工具化，统一调用接口。 |
| `canned_responses` | `01_agent_rules` | `agent_canned_responses.json` | 全局模板话术。 |
| `variables` | `00_agent_base` | `agent_metadata.json`（运行时必需） + `agent_semantic.json`（语义补充） | 若参与 Agent 生成，必须进入运行时可读取文件；语义层仅做说明与注释。 |

> 优先级约定：凡是“生成 Agent 必需字段”（尤其 `variables`），以运行时可消费配置为准（`agent_metadata.json` 或专用运行时变量文件）；`agent_semantic.json` 只做语义汇总，不作为唯一来源。

### 二、目录与文件职责（优化版）

#### `00_agent_base/`（身份与语义基线）

- `agent_metadata.json`
  - 必填建议：`id`、`status`、`runtime_enabled`、`runtime_binding_name`、`agent_id`、`agent_name`、`agent_description`、`target_market`、`primary_use_case`、`tone`、`supported_languages`。
  - 若 `variables` 参与构建/生成，请放在 `agent_metadata.json`（或本目录下独立运行时文件，如 `runtime_variables.json`），并在构建器中显式加载。
  - 运行参数：`default_language`、`default_priority`、`conversation_timeout`、`playground_port`。
- `agent_semantic.json`（推荐）
  - 汇总 `journey`、`guidelines`、`glossary`、`tools`、`retrievers`、`canned_responses`、`variables` 的语义摘要。
  - 不应成为运行时必需字段（如 `variables`）的唯一来源。
- `agent_observability.json`
  - 日志级别、追踪、指标与调试开关。
- `glossary/*.json`
  - 术语实体（`term_id`/`name`/`description`/`synonyms`/`language`）。

#### `01_agent_rules/`（全局行为层）

- `agent_observations.json`：全局观测条件。
- `agent_guidelines.json`：全局规则，支持 `exclusions` 与 `dependencies`。
- `agent_canned_responses.json`：全局模板话术。

#### `02_journeys/`（流程执行层）

每个流程一个目录：`02_journeys/<journey_name>/`

- `sop.json`：主状态机（`sop_states`、`transitions`、`bind_tool_id`）。
- `sop_guidelines.json`：流程内局部规则。
- `sop_observations.json`：流程内局部观测。

#### `03_tools/`（能力实现层）

每个工具一个目录：`03_tools/<tool_id>/`

- `tool_meta.json`：输入输出、超时、场景、实现文件。
- `tool_impl.py`：异步实现（可配单元测试）。

### 三、关键配置规范（精简）

#### 0) `variables` 落盘与优先级

- 当 `variables` 参与 Agent 生成时，必须在运行时配置中可直接读取。
- 推荐两种方式（二选一，团队内保持一致）：
  - 方式 A：放入 `00_agent_base/agent_metadata.json` 的 `variables` 字段。
  - 方式 B：放入 `00_agent_base/runtime_variables.json`，并在 `agent_metadata.json` 记录引用路径。
- `agent_semantic.json` 中允许保留同名变量定义，但仅作语义解释；若冲突，以运行时配置为准。

#### 1) Guideline 排除 / 依赖

```json
{
  "guideline_id": "medical_soothe_001",
  "exclusions": ["medical_greet_001"],
  "dependencies": ["medical_obs_user_angry_001"]
}
```

#### 2) SOP 状态机（Chat / Tool）

```json
{
  "state_type": "chat",
  "transitions": [
    {
      "target_state_id": "state_001",
      "condition": "用户已明确选择具体科室"
    }
  ]
}
```

```json
{
  "state_type": "tool",
  "bind_tool_id": "medical_tool_get_upcoming_slots",
  "transitions": [
    {
      "target_state_id": "state_002",
      "condition": "工具返回可预约医生与时段信息后"
    }
  ]
}
```

#### 3) 工具定义

```json
{
  "tool_id": "medical_tool_get_upcoming_slots",
  "input_params": [
    {
      "param_name": "department",
      "param_type": "string",
      "required": true,
      "description": "科室名称"
    }
  ],
  "output_params": [
    {
      "field_name": "doctors",
      "field_type": "array",
      "description": "可预约医生数组"
    }
  ]
}
```

### 四、新增/修改 Agent 的最小改动路径

1. 在 `agent_definitions.seed.json` 的 `agents[]` 中新增或更新条目。
2. 同步 `00_agent_base/agent_metadata.json`（运行态与基础画像）。
3. 同步运行时变量配置（`agent_metadata.json.variables` 或 `runtime_variables.json`）。
4. 同步 `00_agent_base/agent_semantic.json`（语义摘要，推荐）。
5. 同步 `01_agent_rules/`（全局观测、规则、话术）。
6. 同步 `02_journeys/`（至少一个主流程 SOP）。
7. 同步 `03_tools/`（流程绑定的工具必须存在）。
8. 执行：`python build_agent.py --agent <agent_name>`。

### 五、自检清单（建议每次提交前）

- `metadata.id` 与语义/运行绑定一致。
- 运行时 `variables` 已定义且可被构建器加载（非仅存在于 `agent_semantic.json`）。
- `sop.json` 中每个 `bind_tool_id` 都能在 `03_tools` 找到对应 `tool_meta.json`。
- `agent_guidelines.json` 的 `dependencies` 必须在 observations 中可解析。
- `canned_response` 引用 ID 必须存在。
- `glossary` 中高频术语覆盖业务关键表达。

## 多业务线隔离特性

### ✅ 完全隔离

- 每个 Agent 拥有独立文件夹，配置互不干扰。
- 不同业务线术语、规则、SOP、工具完全独立。
- 无共享配置文件，避免跨 Agent 影响。

### ✅ 内聚设计

- 单个 Agent 的配置全部内聚在其目录内。
- 修改单个文件仅影响对应能力模块。
- 便于按业务线快速扩展新 Agent。

### ✅ 合规适配

- 支持不同行业的合规边界与审计要求。
- 数据、配置、流程逻辑物理隔离。
- 适合金融、医疗等强监管行业。

## 扩展新 Agent

### 步骤 1: 复制目录结构

```bash
cp -r medical_customer_service_agent new_business_agent
```

### 步骤 2: 修改配置文件

- 在 `agent_definitions.seed.json` 的 `agents` 数组新增或更新该 Agent 条目。
- 更新 `00_agent_base/agent_metadata.json`（运行态字段 + 基础画像）。
- 更新 `00_agent_base/agent_semantic.json`（语义摘要，推荐）。
- 替换 `glossary/` 中术语。
- 调整 `01_agent_rules/` 的全局规则与话术。
- 设计 `02_journeys/` 的流程与状态机。
- 实现 `03_tools/` 的工具元数据与代码。

### 步骤 3: 运行构建脚本

```bash
python build_agent.py --agent new_business_agent
```

## 技术栈

- **框架**: Parlant (Agent 开发框架)
- **语言**: Python 3.8+
- **配置格式**: JSON
- **工具实现**: Python async/await

## 最佳实践

### 1. 命名规范

- `agent_id`: `{business}_customer_service_agent_{version}`
- `guideline_id`: `{business}_{function}_{seq}`
- `tool_id`: `{business}_tool_{function}`
- `sop_id`: `{business_action}_{seq}`

### 2. 优先级设置

- 全局问候：priority=3
- SOP 引导：priority=4-6
- 情绪安抚：priority=8
- 转人工：priority=10
- 合规红线：priority=12

### 3. 状态机设计

- 每个 SOP 控制在 5-8 个状态
- 使用 `is_end_state: true` 标记终止状态
- 提供回退路径（如修改信息返回上一步）

### 4. 工具超时设置

- 简单查询：timeout=3s
- 复杂操作：timeout=5s
- 外部接口：根据实际响应时间调整

## 常见问题

### Q1: 如何调试 Agent 配置？

A: 运行构建脚本时会输出详细的配置加载信息和验证结果。

### Q2: 如何实现 Agent 之间的配置共享？

A: 本设计采用完全隔离模式，不建议共享。如需复用，可通过代码生成或模板复制。

### Q3: 如何测试工具实现？

A: 在 `tool_impl.py` 中编写单元测试，或使用 Parlant 框架提供的测试工具。

## 许可证

MIT License

## 联系方式

如有问题，请联系项目维护者。
