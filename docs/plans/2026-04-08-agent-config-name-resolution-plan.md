# 动态 Agent 实例名导致模型配置不生效 - 实施方案

## 背景

在真实回归中观察到：

- `system_config.yaml` 与 `coordinator_agent.yaml` 已将模型切换到 `Qwen/Qwen3-235B-A22B`；
- 但运行日志中仍多次出现 `Model initialized: Qwen/Qwen3.5-27B`；
- 同时伴随日志：`Config file not found for agent: MainSOPGenerator/BranchSOPGenerator/GlossaryGenerator/EdgeCaseGenerator`。

根因是配置加载当前按 `agent_name`（运行时实例名）查找 YAML，而部分步骤使用的是动态实例名，不存在同名配置文件，最终触发默认模型兜底（27B）。

## 目标

1. 动态实例名（如 `MainSOPGenerator`）应复用其 `agent_type` 对应配置（如 `CoordinatorAgent`）。
2. 保持运行时实例名不变（便于日志与上下文追踪）。
3. 避免“找不到配置 -> 回退默认 27B”的隐式降级。
4. 在不改业务流程的前提下最小化改动范围。

## 非目标

- 不调整 step 流程编排逻辑；
- 不新增大量“按实例名命名”的 YAML 文件；
- 不改变现有 prompt 内容与工具链路。

## 方案总览

### A. BaseAgent 增加 `config_name` 机制（主改动）

文件：`src/mining_agents/agents/base_agent.py`

实现要点：

- 在 `BaseAgent.__init__` 增加可选参数：`config_name: Optional[str] = None`；
- 配置加载从 `load_agent_config(name)` 改为：
  - `effective_config_name = config_name or name`
  - `self.config = config_loader.load_agent_config(effective_config_name)`

收益：

- 运行时实例名与配置查找名解耦；
- 对现有调用保持向后兼容（未传 `config_name` 时行为不变）。

### B. AgentOrchestrator 初始化时传入 `config_name=agent_type`（主改动）

文件：`src/mining_agents/managers/agent_orchestrator.py`

实现要点：

- 在 `initialize_agent(...)` 中实例化 Agent 时传入：
  - `name=agent_name`
  - `config_name=agent_type`

示例语义：

- `agent_type="CoordinatorAgent", agent_name="MainSOPGenerator"`
  - 运行时名字仍是 `MainSOPGenerator`
  - 读取配置改为 `CoordinatorAgent` 对应 YAML（`coordinator_agent.yaml`）

### C. ConfigLoader 默认模型兜底与系统配置对齐（可选增强）

文件：`src/mining_agents/utils/config_loader.py`

当前问题：

- `_get_default_config()` 将模型写死为 `Qwen/Qwen3.5-27B`。

增强建议：

1. 先读取 `load_system_config().openai.model_name`；
2. 若不可用，再回退 27B；
3. 记录 warning，标明“使用默认配置且回退来源”。

价值：

- 即使极端场景进入默认配置，仍尽量跟随系统主模型。

## 兼容性与风险评估

### 兼容性

- 对已有“实例名=配置名”的 Agent 无影响；
- 对动态实例名场景修复明显；
- 不影响步骤调用参数与上下文字段。

### 风险

1. 少量依赖“实例名查配置名”的隐式行为可能改变；
2. 某些 agent_type 若未在 `config/agents` 下配置，将更早暴露配置缺失问题。

缓解措施：

- 保留 `config_name or name` 兜底；
- 保留 ConfigLoader 的默认配置 fallback；
- 增加初始化日志：打印 `agent_name / agent_type / effective_config_name`。

## 验证计划

执行命令（示例）：

`python egs/v0.1.0_minging_agents/main.py --mode real --max-parallel 2 --skip-clarification --force-rerun --debug True --start-step 1 --end-step 8 --business-desc "..."`

验收点：

1. `output/logs/mining_agents.log` 中不再出现：
   - `Config file not found for agent: MainSOPGenerator`
   - `Config file not found for agent: BranchSOPGenerator`
   - `Config file not found for agent: GlossaryGenerator`
   - `Config file not found for agent: EdgeCaseGenerator`
2. 上述动态实例对应 `Model initialized` 应与其类型配置一致（例如 Coordinator 系列统一为 235B）。
3. 业务产物结构、步骤完成数、性能统计与改动前保持同量级，无新增阻断。

## 回滚方案

若出现不兼容：

1. 回滚 `BaseAgent` 的 `config_name` 改动；
2. 回滚 `AgentOrchestrator` 传参逻辑；
3. 保留现状并短期采用“补齐实例名 YAML”规避。

## 里程碑

1. **M1（代码实现）**：完成 A+B（必要改动）；
2. **M2（稳定性增强）**：按需完成 C（默认模型与系统配置对齐）；
3. **M3（回归验证）**：完成 real 模式 step1~8 验证并归档日志结论。

