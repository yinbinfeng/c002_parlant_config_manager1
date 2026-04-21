# ParlantManager Step2 API 文档

## 1. 服务启动

```bash
python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007
```

- 基础地址：`http://127.0.0.1:8007`
- 接口：`POST /parlantmanager/sop-confirm`

---

## 2. Sop-Confirm 接口

### 2.1 请求参数（SopConfirmRequest）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `taskId` | string | 是 | 任务标识（调用方自定义） |
| `agentName` | string | 是 | Agent 标识 |
| `region` | string | 否 | 地区（响应会回显） |
| `industry` | string | 是 | 行业名称 |
| `industryDesc` | string | 是 | 行业描述 |
| `useCase` | string | 是 | 用例名称 |
| `useCaseDesc` | string | 是 | 场景描述 |
| `supportedLanguages` | string | 是 | 语言参数（如 `zh-CN` / `zh-CN,en-US`） |
| `sop` | string | 是 | Step1 主流程文本（支持 `A@B@C@`） |

### 2.2 参数映射规则（重点）

服务内部映射为 Step2 核心输入：

- `business_desc = "{industry}。{industryDesc}"`
- `business_scenario = "{useCase}。{useCaseDesc}"`
- `step1_main_sop_file = sop`

其中 `sop` 支持两种格式：

- Markdown（包含 `##`/换行）
- `@` 分隔文本（例如：`首次接入欢迎@需求识别与车型推荐@贷款资格评估与资料收集@`）

当传 `@` 分隔文本时，后端会自动转换为结构化 markdown 节点并参与问题生成。

### 2.3 请求示例

```json
{
  "taskId": "verify_step2_param_link_v3",
  "agentName": "changan_auto_new_user_loan",
  "region": "CN",
  "industry": "汽车金融",
  "industryDesc": "长安汽车新车销售与金融服务",
  "useCase": "贷款意向识别",
  "useCaseDesc": "新用户购车贷款咨询与授信提额",
  "supportedLanguages": "zh-CN",
  "sop": "首次接入欢迎@需求识别与车型推荐@贷款资格评估与资料收集@方案讲解与试驾预约@后续跟进与转化@"
}

{
  "taskId": "verify_step2_param_link_v4",
  "agentName": "Insurance Agent ",
  "region": "CN",
  "industry": "保险",
  "industryDesc": "医疗保险",
  "useCase": "重疾险理赔",
  "useCaseDesc": "重疾险理赔的咨询与受理与处理",
  "supportedLanguages": "zh-CN",
  "sop": "首次接入欢迎@需求识别与理赔受理@理赔方案讲解@后续跟进与转化@"
}

```

---

## 3. 返回结果（SopConfirmResponse）

### 3.1 返回结构

| 字段 | 类型 | 说明 |
|---|---|---|
| `taskId` | string | 输入回显 |
| `agentName` | string | 输入回显 |
| `region` | string | 输入回显 |
| `industry` | string | 输入回显 |
| `industryDesc` | string | 输入回显 |
| `useCase` | string | 输入回显 |
| `useCaseDesc` | string | 输入回显 |
| `supportedLanguages` | string | 输入回显 |
| `sop` | string | 输入回显 |
| `questions` | array | 澄清问题列表 |
| `questions[].question` | string | 澄清问题内容 |
| `questions[].answer` | string | 默认空字符串，供人工填写 |

### 3.2 返回示例

```json
{
  "taskId": "verify_step2_param_link_v3",
  "agentName": "changan_auto_new_user_loan",
  "region": "CN",
  "industry": "汽车金融",
  "industryDesc": "长安汽车新车销售与金融服务",
  "useCase": "贷款意向识别",
  "useCaseDesc": "新用户购车贷款咨询与授信提额",
  "supportedLanguages": "zh-CN",
  "sop": "首次接入欢迎@需求识别与车型推荐@贷款资格评估与资料收集@方案讲解与试驾预约@后续跟进与转化@",
  "questions": [
    {
      "question": "在 node_001（首次接入欢迎）阶段，如何识别用户是否为‘新用户购车贷款咨询’场景的目标受众？是否有明确的触发条件或话术引导路径区分潜在贷款意向客户与普通咨询者？",
      "answer": ""
    },
    {
      "question": "node_002（需求识别与车型推荐）中，车型推荐是否依赖用户贷款能力预判？若需要，该初步授信判断是否调用外部金融系统接口？输入数据包括哪些（如收入证明、征信授权等）？",
      "answer": ""
    }
  ]
}
```

---

## 4. 生成机制说明（LLM + 搜索）

### 4.1 是否使用 LLM+Prompt

是。Step2 的问题生成由 `RequirementAnalystAgent` 调用大模型完成（JSON-only 输出模式）。

### 4.2 是否使用 Tavily 搜索

是。Step2 会通过 `deep_research` 工具调用 Tavily（REAL 模式）补充行业检索信息，再与业务参数和 SOP 节点共同生成问题。

### 4.3 模型名优先级（已统一）

模型名优先级如下：

1. `.env` 中 `QWEN_MODEL_NAME`
2. agent yaml 中 `model_name`
3. 默认值 `Qwen/Qwen3.5-27B`

服务日志会打印来源：

- `Model initialized: <model_name> (source=env|yaml|default)`

---

## 5. 调用示例

### 5.1 curl（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/sop-confirm" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"taskId\":\"verify_step2_param_link_v3\",\"agentName\":\"changan_auto_new_user_loan\",\"region\":\"CN\",\"industry\":\"汽车金融\",\"industryDesc\":\"长安汽车新车销售与金融服务\",\"useCase\":\"贷款意向识别\",\"useCaseDesc\":\"新用户购车贷款咨询与授信提额\",\"supportedLanguages\":\"zh-CN\",\"sop\":\"首次接入欢迎@需求识别与车型推荐@贷款资格评估与资料收集@方案讲解与试驾预约@后续跟进与转化@\"}" `
  -o "output/parlantmanager_sop_confirm_last_response.pretty.json"
```

### 5.2 Postman

- Method: `POST`
- URL: `http://127.0.0.1:8007/parlantmanager/sop-confirm`
- Header: `Content-Type: application/json`
- Body: 选择 `raw` + `JSON`，填入 2.3 的请求示例

