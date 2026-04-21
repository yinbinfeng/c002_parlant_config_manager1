# CLI 显式 Agent 包目录名参数 - 实施方案

## 背景

Step7 组装 Parlant 配置时，`output/parlant_agent_config/agents/<agent_name>/` 中的 `<agent_name>` 由 `_derive_agent_id(business_desc)` 启发式生成（见 `src/mining_agents/steps/step7_config_assembly.py`）。

当业务描述未命中既有中文/英文关键词（例如保险、日本共荣、挽留等）时，会退化为 `parlant_agent` + 业务描述 SHA1 前 8 位，例如 `parlant_agent_4354e293`。该名称对人工检索、脚本固定路径、多次重跑复现均不友好。

## 目标

1. 支持通过 **命令行显式指定** Agent 配置包目录名（即 `agents/` 下的一级文件夹名），与 `business_desc` 解耦。
2. **未指定时**保持现有 `_derive_agent_id` 行为，保证向后兼容。
3. 对名称做 **规范化与校验**（与现有 slug 规则一致），避免非法路径与跨平台问题。

## 非目标

- 不强制要求每次运行都必须传新参数；
- 不在本方案中一次性重写所有 Step 的命名策略（如 branch 目录名），仅明确 **顶层 `agents/<name>/` 的确定规则**；
- 不将「主 journey 目录名」与「agent 包名」强制合并为一（若需对齐，见下文可选扩展）。

## 方案总览

### A. CLI 增加参数（主改动）

文件：`src/mining_agents/cli.py`

建议参数名（择一或同时支持别名，实现时二选一即可）：

- `--agent-name`：用户面向的命名；
- 或 `--package-slug`：强调「目录 slug」语义。

行为：

- 解析后写入运行上下文（如 `context["agent_package_name"]` 或与现有 `business_desc` 并列的字段），供 Step7 消费。

### B. Step7 消费优先级（主改动）

文件：`src/mining_agents/steps/step7_config_assembly.py`

确定 `agent_name` 的逻辑：

1. 若 `context` 中存在显式名称且非空 → **规范化后**作为 `agent_name`；
2. 否则 → `_derive_agent_id(context.get("business_desc", ""))`。

规范化规则建议与 `_derive_agent_id` 末尾一致：

- 仅保留 `[a-z0-9_]`，转小写，压缩重复下划线，去首尾下划线；
- 长度上限与现有一致（例如 32 字符），超长截断或报错（实现时二选一，**推荐非法/空时明确报错**便于 CI）。

### C. 文档与示例（配套）

- `README.md`：补充参数说明与示例命令；
- `docs/dev_docs/design_process_log/auto_mining_refine.md` 或同类运行说明：示例中增加 `--agent-name lantu_auto_outbound` 等；
- `changelog.md`：记录本次能力（要点即可）。

## 可选扩展（后续迭代，非本方案必做）

1. **主 journey 文件夹名**：当前 `main_journey_name` 仍可由 `_derive_main_journey_name` 或 Step2 产物决定；若需与 `agent_name` 语义一致，可单独开任务约定「仅顶层目录用显式名，主 journey 名不变」或「从 Step2 读取稳定字段」。
2. **配置文件**：若 `system_config.yaml` 需支持默认 `agent_package_name`，可作为后续增强。

## 验收标准

1. 传入 `--agent-name my_agent` 时，产物路径为 `output/.../parlant_agent_config/agents/my_agent/`（在输出根目录约定不变的前提下）。
2. 不传参时，行为与改动前一致（仍可能产生 `parlant_agent_<hash>`）。
3. 传入含非法字符的名称时，行为符合实现选择（清洗或报错），且文档有说明。

## 风险与注意

- 同一 `--agent-name` 与 `--force-rerun` 组合会覆盖该目录下旧产物，需在文档中提示。
- 名称冲突（不同业务共用一名）由使用者负责，可选未来增加「冲突检测」警告。

## 实施状态（2026-04-09）

已实现：

- CLI：`--agent-name`，写入 `context["agent_package_name"]`。
- Step7：`_normalize_agent_package_slug`、`_resolve_agent_directory_name`；返回元数据含 `agent_name_explicit`。
- 测试：`tests/test_step7_agent_package_name.py`。
- 文档：`README.md` 参数表与示例；`changelog.md` 记录。
