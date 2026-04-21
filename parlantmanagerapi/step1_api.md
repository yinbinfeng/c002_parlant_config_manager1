# ParlantManager Step1 API 文档

## 1. 服务启动

```bash
python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007
```

- 基础地址：`http://127.0.0.1:8007`
- 接口：`POST /parlantmanager/create-agent`

---

## 2. Create-Agent 接口

### 2.1 请求参数（CreateAgentRequest）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agentName` | string | 是 | Agent 标识 |
| `region` | string | 否 | 地区（会回显） |
| `industry` | string | 是 | 行业（会回显） |
| `industryDesc` | string | 是 | 行业描述（映射到 Step1 的 `business_desc`） |
| `useCase` | string | 是 | 用例名称（会回显） |
| `useCaseDesc` | string | 是 | 场景描述（映射到 Step1 的 `business_scenario`） |
| `supportedLanguages` | string | 是 | 语言参数（如 `zh-CN` 或 `zh-CN,en-US`） |

### 2.2 映射规则（重点）

服务内部会把 `industry` 与 `useCase` 一并拼入 Step1 输入：

- `business_desc = "{industry}。{industryDesc}"`
- `business_scenario = "{useCase}。{useCaseDesc}"`

示例：
- `industry = "金融"`, `industryDesc = "马上消费金融行业"`
  - `business_desc = "金融。马上消费金融行业"`
- `useCase = "客户贷款提示结清场景"`, `useCaseDesc = "客户贷款提示结清场景"`
  - `business_scenario = "客户贷款提示结清场景。客户贷款提示结清场景"`

### 2.3 请求示例

```json
{
  "agentName": "马上消费",
  "region": "中国",
  "industry": "金融消费贷款",
  "industryDesc": "马上消费金融消费贷款",
  "useCase": "客户贷款提前结清场景",
  "useCaseDesc": "客户贷款提前结清场景",
  "supportedLanguages": "zh-CN"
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
| `sop` | string[] | Step1 产出的 `node_key_info` 列表 |

### 3.2 返回示例

```json
{
  "taskId": "db78360c-a2cc-4aa5-b84d-559a2dce1324",
  "agentName": "msxf",
  "region": "中国",
  "industry": "金融",
  "industryDesc": "马上消费金融行业",
  "useCase": "客户贷款提示结清场景",
  "useCaseDesc": "客户贷款提示结清场景",
  "supportedLanguages": "zh-CN",
  "sop": [
    "完成用户身份核验，明确咨询意图，区分贷款申请、还款咨询或账户服务等业务类型",
    "收集用户收入、职业、负债等关键财务信息，用于资质预判和后续方案匹配，遵循最小必要原则",
    "根据用户资质推荐适配信贷产品，明确展示年化利率、还款方式等核心条款，确保信息披露符合监管要求",
    "确认用户对贷款合同条款的正式同意，完成电子签名或授权操作，确保签约行为合法且可追溯",
    "确认服务目标达成，告知后续流程及时间节点，提供自助查询路径与人工接入方式"
  ]
}
```

---

## 4. 调用示例

### 4.1 curl（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/create-agent" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"agentName\":\"msxf\",\"region\":\"中国\",\"industry\":\"金融\",\"industryDesc\":\"马上消费金融行业\",\"useCase\":\"客户贷款提示结清场景\",\"useCaseDesc\":\"客户贷款提示结清场景\",\"supportedLanguages\":\"zh-CN\"}" `
  -o "output/parlantmanager_msxf_zhCN_last_response.pretty.json"
```

### 4.2 Postman

- Method: `POST`
- URL: `http://127.0.0.1:8007/parlantmanager/create-agent`
- Header: `Content-Type: application/json`
- Body: 选择 `raw` + `JSON`，填入 2.3 的请求示例
# ParlantManager Step1 API 文档

## 1. 服务启动

```bash
python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007
```

- 基础地址：`http://127.0.0.1:8007`
- 接口：`POST /parlantmanager/create-agent`

---

## 2. Create-Agent 接口

### 2.1 请求参数（CreateAgentRequest）

> 已按最新约定调整：
> - `businessDesc` 改为 `industryDesc`
> - `businessScenario` 改为 `useCaseDesc`
> - 新增并要求传入 `industry`、`useCase`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agentName` | string | 是 | Agent 标识 |
| `region` | string | 否 | 地区（会回显） |
| `industry` | string | 是 | 行业（会回显） |
| `industryDesc` | string | 是 | 行业描述（映射为 Step1 的 `business_desc`） |
| `useCase` | string | 是 | 用例名称（会回显） |
| `useCaseDesc` | string | 是 | 场景描述（映射为 Step1 的 `business_scenario`） |
| `supportedLanguages` | string | 是 | 语言参数（例如 `zh-CN` 或 `zh-CN,en-US`） |

### 2.2 请求示例

```json
{
  "agentName": "msxf",
  "region": "中国",
  "industry": "金融",
  "industryDesc": "马上消费金融行业",
  "useCase": "客户贷款提示结清场景",
  "useCaseDesc": "客户贷款提示结清场景",
  "supportedLanguages": "zh-CN"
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
| `sop` | string[] | Step1 产出的 `node_key_info` 列表 |

### 3.2 返回示例

```json
{
  "taskId": "db78360c-a2cc-4aa5-b84d-559a2dce1324",
  "agentName": "msxf",
  "region": "中国",
  "industry": "金融",
  "industryDesc": "马上消费金融行业",
  "useCase": "客户贷款提示结清场景",
  "useCaseDesc": "客户贷款提示结清场景",
  "supportedLanguages": "zh-CN",
  "sop": [
    "完成用户身份核验，明确咨询意图，区分贷款申请、还款咨询或账户服务等业务类型",
    "收集用户收入、职业、负债等关键财务信息，用于资质预判和后续方案匹配，遵循最小必要原则",
    "根据用户资质推荐适配信贷产品，明确展示年化利率、还款方式等核心条款，确保信息披露符合监管要求",
    "确认用户对贷款合同条款的正式同意，完成电子签名或授权操作，确保签约行为合法且可追溯",
    "确认服务目标达成，告知后续流程及时间节点，提供自助查询路径与人工接入方式"
  ]
}
```

---

## 4. 调用示例

### 4.1 curl（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/create-agent" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"agentName\":\"msxf\",\"region\":\"中国\",\"industry\":\"金融\",\"industryDesc\":\"马上消费金融行业\",\"useCase\":\"客户贷款提示结清场景\",\"useCaseDesc\":\"客户贷款提示结清场景\",\"supportedLanguages\":\"zh-CN\"}" `
  -o "output/parlantmanager_msxf_zhCN_last_response.pretty.json"
```

### 4.2 Postman

- Method: `POST`
- URL: `http://127.0.0.1:8007/parlantmanager/create-agent`
- Header: `Content-Type: application/json`
- Body: 选择 `raw` + `JSON`，填入 2.2 的请求示例
# ParlantManager Step1 API 文档

## 1. 服务启动

在项目根目录执行：

```bash
python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007
```

说明：
- 接口基础地址：`http://127.0.0.1:8007`
- 主要接口：`POST /parlantmanager/create-agent`

---

## 2. Create API

### 2.1 接口信息

- 方法：`POST`
- 路径：`/parlantmanager/create-agent`
- 完整地址：`http://127.0.0.1:8007/parlantmanager/create-agent`
- `Content-Type`：`application/json`

### 2.2 请求参数

当前请求模型为 `CreateAgentRequest`，字段如下：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `agentName` | string | 是 | Agent 包名/标识 |
| `businessDesc` | string \| null | 否 | 方案A直传业务描述，传入时优先使用 |
| `businessScenario` | string \| null | 否 | 方案A直传业务场景 |
| `region` | string | 否 | 兼容旧字段（未传直传字段时用于拼接） |
| `industry` | string | 否 | 兼容旧字段 |
| `industryDesc` | string | 否 | 兼容旧字段 |
| `useCase` | string | 否 | 兼容旧字段 |
| `useCaseDesc` | string | 否 | 兼容旧字段 |
| `supportedLanguages` | string | 是 | 支持语言（可传单值或逗号分隔，如 `zh-CN`、`zh-CN,en-US`） |

参数优先级：
- 如果传了 `businessDesc` 或 `businessScenario`，接口优先走直传模式；
- 直传模式下 `businessDesc` 不能为空；
- 若未传直传字段，则使用兼容字段拼接出 `business_desc` 与 `business_scenario`。

---

## 3. 请求示例

```json
{
  "agentName": "changan_auto_new_user_mining",
  "businessDesc": "长安汽车销售",
  "businessScenario": "新用户挖掘",
  "supportedLanguages": "zh-CN"
}

```

---

## 4. 返回结果

### 4.1 返回结构（CreateAgentResponse）

| 字段 | 类型 | 说明 |
|---|---|---|
| `taskId` | string | 本次任务 ID |
| `agentName` | string | 透传请求中的 agentName |
| `region` | string | 兼容字段回显 |
| `industry` | string | 兼容字段回显 |
| `industryDesc` | string | 兼容字段回显 |
| `useCase` | string | 兼容字段回显 |
| `useCaseDesc` | string | 兼容字段回显 |
| `supportedLanguages` | string | 实际使用的语言参数 |
| `sop` | string[] | Step1 提取出的 `node_key_info` 列表 |

### 4.2 返回 JSON 示例

```json
{
  "taskId": "09c8a4b9-c4cc-4de5-9f95-8f45df06f7d2",
  "agentName": "changan_auto_new_user_mining",
  "region": "",
  "industry": "",
  "industryDesc": "",
  "useCase": "",
  "useCaseDesc": "",
  "supportedLanguages": "zh-CN",
  "sop": [
    "完成用户首次接入的欢迎响应，并准确识别其购车咨询意图与初步需求方向",
    "基于用户需求推荐适配车型，提供官方参数与核心卖点说明，避免贬低竞品",
    "引导用户完成试驾预约，确认时间、地点及联系方式，推动线下转化",
    "明确后续服务路径，设定合理预期，建立客户信任与持续沟通机制"
  ]
}
```

---

## 5. 常见错误

- `500 + businessDesc must be provided when using direct mapping`
  - 原因：触发了直传模式，但 `businessDesc` 为空。
- `500 + ValidationError (sop type mismatch)`
  - 原因：响应模型与返回结构不一致（当前契约是 `sop: string[]`）。

---

## 6. 调用示例（curl / Postman）

### 6.1 curl 示例（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/create-agent" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"agentName\":\"changan_auto_new_user_mining\",\"businessDesc\":\"长安汽车销售\",\"businessScenario\":\"新用户挖掘\",\"supportedLanguages\":\"zh-CN\"}" `
  -o "output/parlantmanager_changan_zhCN_last_response.pretty.json"
```

说明：
- `-o` 用于将响应写入文件，便于人工验收；
- 若想直接在终端查看响应，可去掉 `-o` 参数。

### 6.2 curl 示例（Linux / macOS）

```bash
curl -s -X POST "http://127.0.0.1:8007/parlantmanager/create-agent" \
  -H "Content-Type: application/json; charset=utf-8" \
  -d '{
    "agentName": "changan_auto_new_user_mining",
    "businessDesc": "长安汽车销售",
    "businessScenario": "新用户挖掘",
    "supportedLanguages": "zh-CN"
  }'
```

### 6.3 Postman 配置示例

1. 新建请求：
   - Method: `POST`
   - URL: `http://127.0.0.1:8007/parlantmanager/create-agent`
2. Headers：
   - `Content-Type: application/json`
3. Body：
   - 选择 `raw`
   - 选择 `JSON`
   - 填入：

```json
{
  "agentName": "changan_auto_new_user_mining",
  "region": "中国",
  "industry": "汽车",
  "industryDesc":"长安汽车销售行业",
  "useCase": "长安汽车新用户需求挖掘",
  "useCaseDesc": "长安汽车新用户需求挖掘，促进新用户的转化",
  "supportedLanguages": "zh-CN"
}

接口参数据修改
修改两个参数
businessDesc 改成 industryDesc
businessScenario 改成useCaseDesc

增加industry,useCase两个参数

同时返回的内容





{
  "agentName": "msxf",
  "region": "中国",
  "industry": "金融",
  "industryDesc":"马上消费金融行业",
  "useCase": "客户贷款提示结清场景",
  "useCaseDesc": "客户贷款提示结清场景",
  "supportedLanguages": "zh-CN"
}

```

4. 点击 `Send`，查看 `Response` 的 JSON Body。

### 6.4 Postman Collection（可导入）

将以下内容保存为 `parlantmanager_step1.postman_collection.json` 后导入 Postman：

```json
{
  "info": {
    "name": "ParlantManager Step1 API",
    "_postman_id": "b58bff72-e53d-4e2a-b5f8-f9f2b67618ef",
    "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
  },
  "item": [
    {
      "name": "Create Agent (Step1)",
      "request": {
        "method": "POST",
        "header": [
          {
            "key": "Content-Type",
            "value": "application/json"
          }
        ],
        "body": {
          "mode": "raw",
          "raw": "{\n  \"agentName\": \"changan_auto_new_user_mining\",\n  \"businessDesc\": \"长安汽车销售\",\n  \"businessScenario\": \"新用户挖掘\",\n  \"supportedLanguages\": \"zh-CN\"\n}"
        },
        "url": {
          "raw": "http://127.0.0.1:8007/parlantmanager/create-agent",
          "protocol": "http",
          "host": ["127", "0", "0", "1"],
          "port": "8007",
          "path": ["parlantmanager", "create-agent"]
        }
      },
      "response": []
    }
  ]
}
```
