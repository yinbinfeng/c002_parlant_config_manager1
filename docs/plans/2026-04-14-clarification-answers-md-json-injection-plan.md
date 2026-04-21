# 澄清回答自动解析与 Step2+ 注入方案（方案 A）

## 背景

Step1 会生成 `step1_clarification_questions.md`，用户在「**您的回答**」对应的 fenced 代码块中填写内容。此前流水线仅把**澄清问题列表**注入后续提示词，未稳定消费用户填写的**回答文本**，续跑 Step2 时也无法依赖统一落盘格式。

## 目标

1. **自动解析**：从 `step1_clarification_questions.md` 提取 `question_id -> 回答正文`。
2. **落盘可追溯**：用户 CLI 确认 **yes** 且启用澄清注入时，写入 `step1_clarification_answers.json`（扁平 JSON），并与 `result`/全局 `context` 对齐，供 `step_manager` 合并。
3. **Step2 注入**：在 `use_clarification=true` 且存在澄清问题时，在辩论输入 `sr_for_debate` 中除「澄清问题」外，追加 **「## 澄清回答（用户填写）」**，与问题 `id` 对齐展示。
4. **续跑兼容**：`--start-step 2` 等场景优先读 `context["clarification_answers"]`，否则读 JSON，再否则回退解析 MD。

## 非目标

- 不改变 `--skip-clarification` / 非交互超时路径下的「不注入澄清」语义。
- 不在此方案中重写 RequirementAnalyst 的 MD 模板（沿用现有 `###` / `**您的回答**` / 围栏结构）。

## 数据契约

### Markdown 解析规则（与 Agent 生成格式一致）

- 按 `### ... (\d+)\s*:` 分段得到问题序号键（字符串 `"1"`, `"2"`, …）。
- 在每段内匹配 `**您的回答**` 后第一个 ` ``` ` 围栏内容为回答。
- 空串或短占位（如「请填写您的回答」「（请填写）」等）视为未填，不进入结果。

### `step1_clarification_answers.json`

- 顶层为扁平对象：`{ "1": "...", "2": "..." }`（与 `load_clarification_answers_with_fallback` 一致）。

### Step1 `result` / `context` 键

- `clarification_answers: dict[str, str]`
- `clarification_answers_file: str`（启用澄清且已写入时为 JSON 路径；否则可为空字符串）
- UI 模式与 skip 路径：`clarification_answers` 为空对象，`clarification_answers_file` 为空字符串。

## 实现清单（已落地）

| 组件 | 路径 | 职责 |
|------|------|------|
| 解析与回退加载 | `src/mining_agents/utils/clarification_answers_parser.py` | `parse_*`、`load_clarification_answers_with_fallback` |
| Step1 确认后写 JSON + context | `src/mining_agents/steps/requirement_clarification.py` | 仅交互且 `yes` 时解析并落盘 |
| Step1 目录解析 | `src/mining_agents/steps/step2_objective_alignment_main_sop.py` | `_step1_output_dir_from_context` + 注入块 |

## Step2 注入顺序

在 `structured_requirements` 文本后依次追加：

1. `## 澄清问题（注入，仅供参考）` + 问题列表  
2. 若有有效回答：`## 澄清回答（用户填写）` + 按 `clarification_questions` 的 `id` 匹配展示（支持 `id` 与纯数字键对齐）。

## 验收与自检命令

在项目根目录执行：

```powershell
python -m py_compile src/mining_agents/utils/clarification_answers_parser.py `
  src/mining_agents/steps/requirement_clarification.py `
  src/mining_agents/steps/step2_objective_alignment_main_sop.py
```

可选：对已有 Step1 输出试解析（需将 `src` 加入 `PYTHONPATH` 或按项目惯例安装可编辑包）：

```powershell
$env:PYTHONPATH="src"
python -c "from pathlib import Path; from mining_agents.utils.clarification_answers_parser import parse_clarification_answers_from_markdown_file; print(parse_clarification_answers_from_markdown_file(Path('output/step1_requirement_clarification/step1_clarification_questions.md')))"
```

若各题围栏内仍为「请填写您的回答」等占位，解析结果可能为空字典 `{}`，属占位过滤逻辑的预期行为。

## 修订记录

- 2026-04-14：初稿（方案 A 设计与实现对齐）。
