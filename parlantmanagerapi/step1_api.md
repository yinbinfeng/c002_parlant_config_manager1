# ParlantManager Step1 API 文档

## 1. 服务启动

```bash
python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007
```

- 基础地址：`http://127.0.0.1:8007`
- 接口：`POST /parlantmanager/create-agent`

---

## 2. Create-Agent 接口

### 2.1 接口职责

该接口用于执行 Step1，基于业务描述与业务场景生成主流程骨架，并返回主流程节点的 `node_key_info` 列表。

当前接口行为与后续 Step2 / Step3 的衔接约定如下：

- Step1 只返回主流程节点摘要列表 `sop`；
- `sop` 可直接作为 Step2 `sop-confirm` 的输入；
- `supportedLanguages` 会参与 Step1 的主流程生成语言约束；
- 当传入多个语言时，以首个语言作为本次主流程生成的主语言。

### 2.2 请求参数（CreateAgentRequest）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agentName` | string | 是 | Agent 标识 |
| `region` | string | 否 | 地区（响应会回显） |
| `industry` | string | 是 | 行业名称 |
| `industryDesc` | string | 是 | 行业描述 |
| `useCase` | string | 是 | 用例名称 |
| `useCaseDesc` | string | 是 | 场景描述 |
| `supportedLanguages` | string | 是 | 语言参数（如 `zh-CN` / `en-US` / `ja-JP`，支持单值或逗号分隔；首个语言作为 Step1 主流程生成的主语言） |

### 2.3 参数映射规则（重点）

服务内部会将请求参数映射为 Step1 输入：

- `industry + industryDesc -> business_desc`
- `useCase + useCaseDesc -> business_scenario`
- `supportedLanguages -> --supported-languages`
- `agentName -> --agent-name`

其中拼接规则为：

- `business_desc = "{industry}。{industryDesc}"`
- `business_scenario = "{useCase}。{useCaseDesc}"`

语言约定：

- `supportedLanguages` 会原样传入 `--supported-languages`；
- 当传入多个语言时，以首个语言作为本次 Step1 输出 `sop` 的主语言；
- 例如：`ja-JP` 或 `ja-JP,zh-CN` 都会优先要求 Step1 输出日语主流程节点摘要。

### 2.4 请求示例

```json
{
  "agentName": "kyoroei_insurance_retention",
  "region": "JP",
  "industry": "保险",
  "industryDesc": "日本保险外呼营销",
  "useCase": "续保挽留",
  "useCaseDesc": "客户出现挂断或拒绝倾向时的合规挽留",
  "supportedLanguages": "ja-JP"
}
```

---

## 3. 返回结果（CreateAgentResponse）

### 3.1 返回结构

| 字段 | 类型 | 说明 |
|---|---|---|
| `taskId` | string | 任务 ID |
| `agentName` | string | 输入回显 |
| `region` | string | 输入回显 |
| `industry` | string | 输入回显 |
| `industryDesc` | string | 输入回显 |
| `useCase` | string | 输入回显 |
| `useCaseDesc` | string | 输入回显 |
| `supportedLanguages` | string | 输入回显 |
| `sop` | string[] | Step1 产出的主流程节点 `node_key_info` 列表 |

### 3.2 返回说明

- `sop` 中的每个元素对应 Step1 主流程中的一个节点摘要；
- `sop` 的元素顺序就是后续主流程节点顺序；
- 返回的 `sop` 适合作为 Step2 `sop-confirm` 的输入；
- 当 `supportedLanguages` 首语言为 `ja-JP` 时，`sop` 应优先返回日语节点摘要。

### 3.3 返回示例

```json
{
  "taskId": "db78360c-a2cc-4aa5-b84d-559a2dce1324",
  "agentName": "kyoroei_insurance_retention",
  "region": "JP",
  "industry": "保险",
  "industryDesc": "日本保险外呼营销",
  "useCase": "续保挽留",
  "useCaseDesc": "客户出现挂断或拒绝倾向时的合规挽留",
  "supportedLanguages": "ja-JP",
  "sop": [
    "初回挨拶を行い、顧客の応対継続可否と基本意向を確認する",
    "顧客の拒否・保留・解約傾向を識別し、主な懸念を把握する",
    "コンプライアンスに沿って保障価値と重要事項を再案内する",
    "次回対応方針または今回の終了条件を確認し、会話を収束させる"
  ]
}
```

---

## 4. 执行机制说明（Step1）

### 4.1 对 main.py 的调用意图

该接口内部目标等价于执行：

```bash
python -u "egs/v0.1.0_minging_agents/main.py" \
  --mode real \
  --agent-name kyoroei_insurance_retention \
  --supported-languages "ja-JP" \
  --force-rerun \
  --max-parallel 1 \
  --output-dir "./output" \
  --start-step 1 \
  --end-step 1 \
  --business-desc "保险。日本保险外呼营销" \
  --business-scenario "续保挽留。客户出现挂断或拒绝倾向时的合规挽留"
```

### 4.2 语言生成机制

- Step1 的主流程生成由大模型完成；
- `supportedLanguages` 会参与主流程生成时的语言约束；
- 当前以 `supportedLanguages` 首个语言作为主语言；
- 因此 `ja-JP` 或 `ja-JP,zh-CN` 都应优先输出日语 `sop`。

---

## 5. 调用示例

### 5.1 curl（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/create-agent" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"agentName\":\"kyoroei_insurance_retention\",\"region\":\"JP\",\"industry\":\"保险\",\"industryDesc\":\"日本保险外呼营销\",\"useCase\":\"续保挽留\",\"useCaseDesc\":\"客户出现挂断或拒绝倾向时的合规挽留\",\"supportedLanguages\":\"ja-JP\"}" `
  -o "output/parlantmanager_create_agent_jaJP_last_response.pretty.json"
```

### 5.2 Postman

- Method: `POST`
- URL: `http://127.0.0.1:8007/parlantmanager/create-agent`
- Header: `Content-Type: application/json`
- Body: 选择 `raw` + `JSON`，填入 2.4 的请求示例

---

## 6. 联调建议

### 6.1 日语场景

当 `supportedLanguages="ja-JP"` 时，建议重点检查：

- `sop` 是否返回为日语节点摘要；
- 节点数量是否符合业务预期；
- 节点内容是否贴合 `industryDesc` 与 `useCaseDesc`；
- 是否避免输出中文或中日混杂内容。

### 6.2 与 Step2 的衔接

- Step1 返回的 `sop` 可直接拼接或转换后传给 Step2；
- 若后续要继续走 `sop-confirm` 与 `question-confirm`，建议保持同一组 `supportedLanguages`；
- 若 Step1 首语言为 `ja-JP`，后续 Step2 / Step3 也建议继续使用 `ja-JP` 作为首语言，以保证整条链路语言一致。
