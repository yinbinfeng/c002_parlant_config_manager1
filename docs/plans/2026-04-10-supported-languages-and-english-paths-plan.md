# Supported Languages + English-Only Paths 实施方案

## 背景

当前系统已支持通过 CLI 运行 8 步流程并输出 Parlant 配置包，但存在两个关键缺口：

1. 输出目录/文件名在部分步骤可能包含中文（尤其 Step7 基于 `node_name` 组装分支路径时）；
2. 产物内容语言仍存在默认中文硬编码（`zh-CN`），无法稳定按调用参数输出指定语言。

本方案用于统一解决以下目标：**文件名与目录名始终英文（ASCII）**，**文件内容按 `--supported-languages` 参数生成**。

## 目标

1. 新增 CLI 参数 `--supported-languages`，支持单语言或多语言输入；
2. 在全链路（Step2/3/5/7）统一使用 `context` 语言配置；
3. 所有输出路径（目录/文件名）强制 ASCII 英文 slug；
4. fallback 路径下也遵守目标语言，不回退为固定中文；
5. 提供可执行的回归验证步骤与验收标准。

## 非目标

- 不重构整套 prompt 架构；
- 不在本次中引入复杂 i18n 框架；
- 不改变现有步骤编排顺序与并发策略。

## 设计原则

1. **参数优先**：运行参数决定语言策略，不依赖业务描述语言猜测；
2. **默认兜底**：未传参数时默认 `zh-CN`，保持兼容；
3. **命名与内容解耦**：路径命名永远英文，内容文本按语言参数；
4. **最小侵入**：优先做增量改造，复用现有 `context` 机制；
5. **可校验**：增加路径 ASCII 校验与语言抽检。

## CLI 参数方案

### 新增参数

文件：`src/mining_agents/cli.py`

新增：

- `--supported-languages`
  - 类型：`str`
  - 示例：
    - `--supported-languages "en-US"`
    - `--supported-languages "zh-CN,en-US"`
    - `--supported-languages "中文,英文"`

### context 注入字段

在 `run_system(args)` 中写入：

- `supported_languages`: `List[str]`（标准码，去重保序）
- `primary_language`: `str`（取 `supported_languages[0]`）
- `context_supported_languages`: 原始字符串（用于审计）

## 语言工具模块

### 新文件

`src/mining_agents/utils/language_utils.py`

### 建议函数

1. `normalize_language_token(token) -> Optional[str]`
2. `parse_supported_languages(raw) -> List[str]`
3. `get_primary_language(langs) -> str`
4. `build_language_instruction(primary, supported) -> str`

### 建议映射

- 中文/zh/zh-cn/简体中文 -> `zh-CN`
- 英文/en/en-us -> `en-US`
- 日文/日语/ja/ja-jp -> `ja-JP`

未识别项忽略；最终为空时默认 `["zh-CN"]`。

## 路径英文命名策略（核心）

### 统一 slug 函数

建议在 Step7（或公共 util）增加：

- `to_ascii_slug(text, fallback="item", max_len=64)`
  - 仅保留 `[a-z0-9_]`
  - 非 ASCII 替换为 `_`
  - 压缩连续 `_`，去首尾 `_`
  - 空值回退 `fallback`

### 应用范围

文件：`src/mining_agents/steps/step7_config_assembly.py`

涉及目录/文件命名的场景全部改为 slug 化：

- `branch_<slug>`
- `step5_<slug>`
- `edge_<slug>`
- glossary 子文件名

禁止将中文 `node_name` 直接拼接到路径中。  
说明：JSON 内部显示字段（如 `sop_title`）允许使用目标语言文本。

## 各步骤改造清单

## 1) Step2

文件：`src/mining_agents/steps/step2_objective_alignment_main_sop.py`

改造点：

1. 从 `context` 读取 `primary_language/supported_languages`；
2. 在主 prompt 与 fallback prompt 末尾加入语言约束：
   - JSON key 必须英文；
   - JSON value（自然语言内容）使用 `primary_language`；
3. `_build_canned_responses` 的 `language` 字段改为动态，不再硬编码 `zh-CN`。

## 2) Step3

文件：`src/mining_agents/steps/step3_global_guidelines.py`

改造点：

1. fallback glossary 的 `language` 字段改为动态 `primary_language`；
2. `agent_ctx` / `glossary_ctx` 传入语言配置；
3. 写盘前对缺失 `language` 的结构做最小补全（可选，但推荐）。

## 3) Step5

文件：`src/mining_agents/steps/step5_branch_sop_parallel.py`

改造点：

1. `_build_local_guidelines` 中 canned responses 的 `language` 动态化；
2. 修复当前“非中文默认 ja-JP”的判定缺陷，避免英文误判为日文；
3. glossary language 优先采用 `primary_language`；
4. 相关 prompt 增加语言约束。

## 4) Step7

文件：`src/mining_agents/steps/step7_config_assembly.py`

改造点：

1. 路径命名统一 ASCII slug；
2. `agent_metadata.json` 改为：
   - `default_language = primary_language`
   - 新增 `supported_languages` 数组；
3. 增加路径 ASCII 校验函数（推荐）：
   - 检测 `parlant_agent_config` 下是否存在非 ASCII 相对路径；
   - 命中即抛错，阻断产物落地。

## 批处理脚本透传

文件：`run_batch_retry.ps1`

在 `$cliArgs` 增加：

- `--supported-languages`, `"en-US"`（按批次目标调整）

这样单跑与批跑行为一致，避免批处理绕过语言策略。

## 回归验证

1. **参数识别验证**：`--supported-languages` 不报 unknown，日志可见主语言；
2. **Step7 路径校验**：`output/parlant_agent_config` 下目录和文件名均为英文 ASCII；
3. **内容语言验证**：Step3/Step5 输出的文本与 `language` 字段符合 `primary_language`；
4. **fallback 验证**：触发 fallback 时仍按目标语言输出；
5. **batch 验证**：`run_batch_retry.ps1` 透传语言参数并生成一致结果。

## 验收标准

1. 当 `--supported-languages "en-US"` 时：
   - 产物路径全英文；
   - 主要文本内容为英文；
   - `default_language` 为 `en-US`。
2. 当 `--supported-languages "zh-CN,en-US"` 时：
   - 主内容按 `zh-CN` 生成（主语言优先）；
   - 元数据包含 `supported_languages` 完整列表。
3. 未传参数时行为兼容旧逻辑（默认 `zh-CN`）。

## 风险与注意事项

1. 仅靠字符级检测无法 100% 判断语言语义，建议结合抽检；
2. 历史产物目录可能包含中文，本次仅保障新产物；
3. 多语言“同时生成多份内容”不在本期范围，本期仅定义主语言输出策略；
4. 若同一 `agent-name` 重复运行并 `--force-rerun`，会覆盖既有目录，属预期行为。

## 推荐执行顺序

1. 先落地 `language_utils` 与 `cli.py` 参数透传；
2. 改 Step2/3/5 的语言动态化；
3. 改 Step7 的英文路径与元数据；
4. 更新 `run_batch_retry.ps1` 透传；
5. 执行回归与验收。

