# ParlantManager Step3 API 文档

## 1. 服务启动

```bash
python -m uvicorn parlantmanagerapi.app:app --host 127.0.0.1 --port 8007
```

- 基础地址：`http://127.0.0.1:8007`
- 接口：`POST /parlantmanager/question-confirm`

---

## 2. Question-Confirm 接口

### 2.1 接口职责

该接口用于接收人工确认后的 Step1 主流程 `sop` 与 Step2 澄清问题 `questions`，并执行 Step3-Step9。

其中：

- Step3 会把 `business_desc`、`business_scenario`、`sop`、`questions` 一起注入大模型与 Deep Research；
- Step3 会基于这些信息重新生成满足业务场景的主 SOP；
- 新生成主 SOP 的节点数量应与传入的 `sop` 节点数量保持一致；
- Step4-Step9 暂时保持现有逻辑不变。

### 2.2 请求参数（QuestionConfirmRequest）

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `taskId` | string | 是 | 任务标识（调用方自定义） |
| `agentName` | string | 是 | Agent 标识 |
| `region` | string | 否 | 地区（响应会回显） |
| `industry` | string | 是 | 行业名称 |
| `industryDesc` | string | 是 | 行业描述 |
| `useCase` | string | 是 | 用例名称 |
| `useCaseDesc` | string | 是 | 场景描述 |
| `supportedLanguages` | string | 是 | 语言参数（如 `zh-CN` / `en-US`） |
| `sop` | string | 是 | Step1 人工确认后的主流程文本，推荐使用 `A@B@C@` 格式 |
| `questions` | array | 是 | Step2 人工确认后的澄清问题与答案列表 |
| `questions[].question` | string | 是 | 澄清问题内容 |
| `questions[].answer` | string | 是 | 人工填写答案 |

### 2.3 参数映射规则（重点）

服务内部映射为 Step3-Step9 核心输入：

- `agentName -> --agent-name`
- `supportedLanguages -> --supported-languages`
- `industry + industryDesc -> --business-desc`
- `useCase + useCaseDesc -> --business-scenario`
- `sop -> --step1-main-sop-file`
- `questions -> --questions`

默认执行参数：

- `--force-rerun`
- `--start-step 3`
- `--end-step 9`

其中业务参数拼接规则与 Step1/Step2 保持一致：

- `business_desc = "{industry}。{industryDesc}"`
- `business_scenario = "{useCase}。{useCaseDesc}"`

### 2.4 questions 参数格式（推荐）

`questions` 最适合使用 JSON 数组传参，不建议压缩为字符串。

推荐格式如下：

```json
{
  "questions": [
    {
      "question": "问题1",
      "answer": "答案1"
    },
    {
      "question": "问题2",
      "answer": "答案2"
    }
  ]
}
```

说明：

- 该格式最适合直接注入 Python / main 函数；
- 比 `@` 分隔字符串更稳定，便于后续扩展；
- 与 Step2 返回的 `questions` 结构保持一致。

### 2.5 请求示例

```json
{
  "taskId": "09c8a4b9-c4cc-4de5-9f95-8f45df06f7d2",
  "agentName": "changan_auto_new_user_mining",
  "region": "中国",
  "industry": "汽车行业",
  "industryDesc": "汽车新车销售",
  "useCase": "汽车行业用户贷款场景",
  "useCaseDesc": "汽车行业用户贷款场景",
  "supportedLanguages": "zh-CN",
  "sop": "完成用户首次接入的欢迎响应，并准确识别其购车咨询意图与初步需求方向@基于用户需求推荐适配车型，提供官方参数与核心卖点说明，避免贬低竞品@引导用户完成试驾预约，确认时间、地点及联系方式，推动线下转化@明确后续服务路径，设定合理预期，建立客户信任与持续沟通机制",
  "questions": [
    {
      "question": "在 node_001（首次接入欢迎）阶段，如何识别用户是否为‘新用户购车贷款咨询’场景的目标受众？是否有明确的触发条件或话术引导路径区分潜在贷款意向客户与普通咨询者？",
      "answer": "通过用户主动提及贷款、首付、月供、分期等关键词识别；若仅咨询车型则归为普通咨询者。"
    },
    {
      "question": "node_002（需求识别与车型推荐）中，车型推荐是否依赖用户贷款能力预判？若需要，该初步授信判断是否调用外部金融系统接口？输入数据包括哪些（如收入证明、征信授权等）？",
      "answer": "依赖，需要调用外部金融系统做初筛；输入包括收入、职业、征信授权、购车预算。"
    }
  ]
}
```

---

## 3. 返回结果（QuestionConfirmResponse）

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
| `sop` | string | 输入回显，Step1 人工确认后的主流程 |
| `questions` | array | 输入回显，人工确认后的澄清问题与答案 |
| `final_sop` | object | Step3-Step9 最终输出的完整 SOP 配置 JSON |

### 3.2 final_sop 说明

`final_sop` 对应设计稿中的 `sopjsondict`。

其内容建议参考：

- `parlantconfigmanagerapi/exampleagent.json`

含义为：

- 将类似 `output/final_parlant_config/agents/<agent_package_name>` 目录下的全部产物，
- 以 JSON 对象形式整体返回给调用方。

### 3.3 返回示例

```json
{
  "taskId": "09c8a4b9-c4cc-4de5-9f95-8f45df06f7d2",
  "agentName": "changan_auto_new_user_mining",
  "region": "中国",
  "industry": "汽车行业",
  "industryDesc": "汽车新车销售",
  "useCase": "汽车行业用户贷款场景",
  "useCaseDesc": "汽车行业用户贷款场景",
  "supportedLanguages": "zh-CN",
  "sop": "完成用户首次接入的欢迎响应，并准确识别其购车咨询意图与初步需求方向@基于用户需求推荐适配车型，提供官方参数与核心卖点说明，避免贬低竞品@引导用户完成试驾预约，确认时间、地点及联系方式，推动线下转化@明确后续服务路径，设定合理预期，建立客户信任与持续沟通机制",
  "questions": [
    {
      "question": "问题1",
      "answer": "答案1"
    },
    {
      "question": "问题2",
      "answer": "答案2"
    }
  ],
  "final_sop": {
    "agentId": "xx",
    "fullAgent": {
      "kind": "local_agent_folder",
      "folderName": "changan_auto_new_user_mining",
      "files": {}
    }
  }
}
```

---

## 4. 执行机制说明（Step3-Step9）

### 4.1 对 main.py 的调用意图

该接口内部目标等价于执行：

```bash
python -u "egs/v0.1.0_minging_agents/main.py" \
  --mode real \
  --agent-name kyoroei_insurance_retention \
  --supported-languages "zh-CN" \
  --force-rerun \
  --max-parallel 1 \
  --output-dir "./output" \
  --start-step 3 \
  --end-step 9 \
  --business-desc "共荣保险" \
  --business-scenario "共荣保险营销新用户" \
  --step1-main-sop-file "主流程1@主流程2@主流程3@" \
  --questions jsonlist
```

其中：

- `--questions` 为本次新增逻辑；
- `jsonlist` 表示 JSON 数组格式的问题答案列表；
- 推荐由 API 内部接收标准 JSON，再转换为 `main.py` 所需参数，不建议让调用方手工拼命令行字符串。

### 4.2 Step3 的信息注入范围

Step3 建议同时利用以下信息：

- `business_desc`
- `business_scenario`
- `step1_main_sop_file`
- `questions`

用于：

- 注入大模型；
- 注入 Deep Research；
- 结合多模型辩论结果，重新生成满足业务场景的主 SOP。

### 4.3 节点数量约束

Step3 新生成的主 SOP，应满足：

- 节点数量与传入 `sop` 节点数量保持一致；
- 节点内容允许根据问题答案、Deep Research、模型推理结果进行优化修改。

---

## 5. 调用示例

### 5.1 curl（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/question-confirm" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"taskId\":\"09c8a4b9-c4cc-4de5-9f95-8f45df06f7d2\",\"agentName\":\"changan_auto_new_user_mining\",\"region\":\"中国\",\"industry\":\"汽车行业\",\"industryDesc\":\"汽车新车销售\",\"useCase\":\"汽车行业用户贷款场景\",\"useCaseDesc\":\"汽车行业用户贷款场景\",\"supportedLanguages\":\"zh-CN\",\"sop\":\"完成用户首次接入的欢迎响应@需求识别与车型推荐@试驾预约与推进转化@后续服务路径确认@\",\"questions\":[{\"question\":\"问题1\",\"answer\":\"答案1\"},{\"question\":\"问题2\",\"answer\":\"答案2\"}]}" `
  -o "output/parlantmanager_question_confirm_last_response.pretty.json"
```

### 5.2 Postman

- Method: `POST`
- URL: `http://127.0.0.1:8007/parlantmanager/question-confirm`
- Header: `Content-Type: application/json`
- Body: 选择 `raw` + `JSON`，填入 2.5 的请求示例

---

## 6. 联调示例

### 6.1 保险理赔场景

请求示例：

```json
{
  "taskId": "verify_step3_insurance_claim_v1",
  "agentName": "insurance_claim_agent",
  "region": "CN",
  "industry": "保险",
  "industryDesc": "医疗保险",
  "useCase": "重疾险理赔",
  "useCaseDesc": "重疾险理赔的咨询、受理与处理",
  "supportedLanguages": "zh-CN",
  "sop": "首次接入欢迎@需求识别与理赔受理@理赔方案讲解@后续跟进与转化@",
  "questions": [
    {
      "question": "在 node_001（首次接入欢迎）阶段，保险客服如何合规地进行信息披露？是否需要主动提示健康告知或不可抗辩条款？",
      "answer": "首次接入阶段需要说明客服身份、理赔服务目的，并提示最终理赔结论以合同条款和审核结果为准；不要求在开场完整展开不可抗辩条款，但在涉及争议时应明确提示。"
    },
    {
      "question": "node_002（需求识别与理赔受理）中，客户提交的医疗诊断材料需达到何种标准才可进入正式理赔流程？",
      "answer": "至少需包含二级及以上医院出具的诊断证明、出院小结、病理或影像报告；若为重疾定义相关病种，需补充符合合同定义的专项证明。"
    },
    {
      "question": "在 node_003（理赔方案讲解）环节，是否存在禁止使用的承诺性表述？",
      "answer": "禁止使用保证赔付、100%通过、快速到账无风险等表述；只能说明理赔流程、材料要求和审核时效预期，不得提前承诺结果。"
    }
  ]
}
```

适用说明：

- 适合验证 Step3 是否会依据理赔问题答案，重写主 SOP 节点；
- 重点观察 `final_sop` 中是否强化了材料校验、理赔解释、合规披露、拒赔/补件分流等结构。

### 6.2 汽车贷款场景

请求示例：

```json
{
  "taskId": "verify_step3_auto_loan_v1",
  "agentName": "changan_auto_new_user_mining",
  "region": "中国",
  "industry": "汽车行业",
  "industryDesc": "汽车新车销售",
  "useCase": "汽车行业用户贷款场景",
  "useCaseDesc": "新用户购车贷款咨询与授信提额",
  "supportedLanguages": "zh-CN",
  "sop": "完成用户首次接入的欢迎响应，并准确识别其购车咨询意图与初步需求方向@基于用户需求推荐适配车型，提供官方参数与核心卖点说明，避免贬低竞品@引导用户完成试驾预约，确认时间、地点及联系方式，推动线下转化@明确后续服务路径，设定合理预期，建立客户信任与持续沟通机制",
  "questions": [
    {
      "question": "在 node_001（首次接入欢迎）阶段，如何识别用户是否为贷款意向客户？",
      "answer": "通过用户主动提及贷款、首付、月供、分期、金融方案等关键词识别；若仅咨询车型或配置，则暂不进入贷款流程。"
    },
    {
      "question": "node_002（需求识别与车型推荐）中，车型推荐是否依赖用户贷款能力预判？",
      "answer": "依赖，需要结合预算、首付比例、期望月供做初步筛选；若进入贷款咨询，则需调用金融系统做授信前初筛。"
    },
    {
      "question": "在 node_003（贷款资格评估与资料收集）中，资料收集范围是什么？",
      "answer": "包括身份证、职业信息、收入证明、征信授权、联系方式；涉及敏感信息时须提示用途、授权范围及存储合规要求。"
    }
  ]
}
```

适用说明：

- 适合验证 Step3 是否会在主 SOP 中引入贷款预审、资料收集、系统授信校验等节点内逻辑；
- 重点观察 `final_sop` 是否保留与 Step1 相同节点数量，同时让节点内容更贴近汽车金融场景。

### 6.3 结果验收建议

拿到 `final_sop` 后，建议重点检查：

- 节点数量是否与输入 `sop` 一致；
- 节点内容是否显式吸收了 `questions.answer` 中的人为约束；
- 是否引入了场景需要的 Deep Research / 合规边界；
- 是否避免回退成过于泛化的通用客服 SOP。

