# Codex 模型独立漏洞识别记录

日期：2026-12-10  
范围：当前本地工作区中的 Python 代码，重点是 `parlantmanagerapi/` 与 `src/mining_agents/tools/`。本地含尚未合并的 CodeQL 路径修复及其他既有未提交改动；本报告按文件和测试证据描述，不把结果归因于远端 `main` 的完整状态。

## 模型参与方式

当前 Codex 模型直接阅读 API 入口、请求模型、Agent 工具、文件操作和 CodeQL SARIF，独立提出下列候选。基线 CodeQL 的 7 条结果均为 `py/path-injection`，只涉及 `step3_service.py` 的持久化路径；下列 AI-001 和 AI-002 **不在那 7 条告警中**。模型输出是审查判断，行为验证由针对性测试完成。本轮没有调用额外的模型 API，也没有对线上服务发请求。

## AI-001：文件工具将路径拼入 Shell 命令

- **位置：**`src/mining_agents/tools/file_service.py` 的 `FileServiceManager.get_file_size` 和 `search_files`；底层 `MockToolkit.execute_shell` 使用 `subprocess.run(..., shell=True)`。
- **原路径：**调用方提供的 `file_path`、`dir_path` 或 `pattern` 被插入 `powershell`、`stat`、`dir`、`find`、`ls` 命令字符串，再送入 Shell。文件名中的引号或 Shell 元字符可改变命令语义。
- **验证：**[路径安全测试](../../tests/test_file_service_path_safety.py) 使用带引号和分号的真实临时文件名，并用假工具禁止 Shell 调用。修复前两项测试都因调用 `execute_shell` 失败；修复后两项通过，文件大小与递归/非递归搜索结果正确。测试没有执行注入命令。
- **结论：**命令构造缺陷已确认；仓库内未找到这两个方法的业务调用点，因此**当前 HTTP 接口可达性未证实**。它是工具层的潜在命令注入风险，不应表述为已发生的远程代码执行。
- **修复：**直接使用 `Path.stat()`、`Path.glob()` / `Path.rglob()`，去掉这两项操作对 Shell 的依赖；异步方法签名保持不变。

## AI-002：API 500 响应回传内部异常文本

- **位置：**`parlantmanagerapi/app.py` 的 `create_agent`、`sop_confirm` 和 `question_confirm` 异常处理。
- **原路径：**内部异常的类型和字符串被拼进 HTTP 500 `detail`。当下游 SDK 或文件操作的异常文本包含内部路径、服务信息或其他敏感内容时，调用方会看到它。
- **验证：**[异常脱敏测试](../../tests/test_api_error_redaction.py) 用合成标记模拟下游错误。修复前，`create_agent` 与 `question_confirm` 的 500 响应都包含标记；修复后标记不再返回。`sop_confirm` 依代码路径作同样修复，未单独构造其完整导入链测试。
- **结论：**内部异常文本可回传的行为已确认；真实敏感内容是否进入异常取决于下游错误。建议按信息暴露风险处理。
- **修复：**500 响应改为通用文本，服务端仅记录异常类型；已知的请求缺失字段返回明确的 422。原有 `sop-confirm` 特定质量错误和连接失败分支保留其专用响应。

## AI-003：API 鉴权边界需要部署核对

`parlantmanagerapi/app.py` 中的路由没有显式 `Depends` / `Security` 鉴权。该代码可能由网关、Ingress 或其他外围组件保护；本轮没有部署配置或网络暴露证据，因此**只列为待核对项，不计为已确认漏洞**。核对时应同时确认请求限流和 LLM 调用成本约束。

## 验证与限制

- 本机使用 Python 标准库运行路径安全 2 项、异常脱敏 3 项，均通过；修复前相应的安全断言失败。
- 测试执行目标函数的实际源码，避免当前仓库应用导入依赖不完整的问题；尚未完成 FastAPI 端到端测试，也未验证部署层鉴权。
- CodeQL 负责基线规则扫描；本报告的候选、归并与修复建议由 Codex 模型提出。最终 CI 及 CodeQL 复扫结果应以对应 PR 的运行记录为准。
