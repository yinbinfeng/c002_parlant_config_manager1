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


| 字段                   | 类型     | 必填  | 说明                                                                                        |
| -------------------- | ------ | --- | ----------------------------------------------------------------------------------------- |
| `taskId`             | string | 是   | 任务标识（调用方自定义）                                                                              |
| `agentName`          | string | 是   | Agent 标识                                                                                  |
| `agentScenario`      | string | 是   | `inbound`（客户呼入）或 `outbound`（Agent 外呼）；用于接口3按 SOP 证据生成变量，接口2原样回传 |
| `region`             | string | 否   | 地区（响应会回显）                                                                                 |
| `industry`           | string | 是   | 行业名称                                                                                      |
| `industryDesc`       | string | 是   | 行业描述                                                                                      |
| `useCase`            | string | 是   | 用例名称                                                                                      |
| `useCaseDesc`        | string | 是   | 场景描述                                                                                      |
| `supportedLanguages` | string | 是   | 语言参数（如 `zh-CN` / `en-US` / `ja-JP` / `ko-KR` / `es-MX`；支持逗号分隔，首个有效标签为主语言，如 `ja-JP,zh-CN`） |
| `sop`                | string | 是   | Step1 主流程文本（标准格式：`# Procedure` + SOP 纯文本，可选 `# Referance file:` 附加说明；兼容旧格式）               |

`agentScenario` 在接口2用于校验和回传；本期不改变 `questions` 或 `sopMarkdown` 的生成。调用接口3时须传同一场景。

接口2不识别或返回变量。变量由接口3依据原始 SOP 独立生成。




### 2.2 参数映射规则（重点）

服务内部映射为 Step2 核心输入：

- `business_desc = "{industry}。{industryDesc}"`
- `business_scenario = "{useCase}。{useCaseDesc}"`
- `step1_main_sop_file = sop`

`sop` 支持以下格式（自动识别，按优先级判定）：

1. **Procedure 文档（推荐，新契约）**：

```text
# Procedure
1. 坐席开场问候，确认客户身份与来电意图，告知通话将被录音。
2. 了解客户购车预算、意向车型与用车场景，按需推荐 2-3 款车型。
3. 介绍贷款方案与月供试算，询问客户贷款意向。

# Referance file:
主推车型：CS75 PLUS、UNI-V。贷款利率区间 3.5%-6.8%，最长 60 期。
```

- `# Procedure` 段：SOP 纯文本（非 markdown）。编号步骤、分行、整段散文均可。
  - **有层级标记**（如 `1.` / `1.2` / `一、`）：按层级确定性展开为节点（最多 64 步）。
  - **无层级长文**（散文/「节点：」叙述等，Procedure ≥80 字）：启用 **LLM+Prompt** 规划合理主流程骨架（阶段/分支/子步骤），落成标准节点 markdown；失败时回退确定性句读切分（最多 12 步）。
- `# Referance file:` 段（可选）：附加说明纯文本（产品、政策、话术边界等），不单独成流程节点；要点可并入阶段 body，并注入问题生成 prompt 的「SOP 参考资料」材料块，随归一化 markdown 传递给接口3。
- 接口2 与接口3 共用同一解析入口（含无格式 LLM 骨架规划），对同一 `sop` 在成功路径下节点骨架一致。

1. **Step1 结构化 markdown**（含 `- node_name:` / `- node_id:` 字段行）：原样使用。
2. `@` **分隔文本**（旧契约，兼容）：如 `首次接入欢迎@需求识别与车型推荐@…@`；不足 5 段时自动补第 5 收尾节点（旧行为保留）。
3. **其他自由文字**：整体按 Procedure 文本规则切分。

响应中的 `sopMarkdown` 字段即服务端归一化后的节点 markdown，调用方可据此核对 SOP 被理解成了哪些步骤。

### 2.3 请求示例

```json
{
  "taskId": "verify_step2_param_link_v3",
  "agentName": "changan_auto_new_user_loan",
  "agentScenario": "outbound",
  "region": "CN",
  "industry": "汽车金融",
  "industryDesc": "长安汽车新车销售与金融服务",
  "useCase": "贷款意向识别",
  "useCaseDesc": "新用户购车贷款咨询与授信提额",
  "supportedLanguages": "zh-CN",
  "sop": "# Procedure\n1. 坐席开场问候，确认客户身份与来电意图，告知通话将被录音。\n2. 了解客户购车预算、意向车型与用车场景，按需推荐 2-3 款车型。\n3. 介绍贷款方案与月供试算，询问客户贷款意向。\n4. 客户有意向则收集姓名、联系方式、所在城市，预约到店试驾。\n5. 感谢客户，告知后续跟进安排，礼貌结束通话。\n\n# Referance file:\n主推车型：CS75 PLUS、UNI-V。贷款利率区间 3.5%-6.8%，最长 60 期。试驾需至少提前 1 天预约。"
}

{
  "taskId": "verify_step2_param_link_v4",
  "agentName": "Insurance Agent ",
  "agentScenario": "inbound",
  "region": "CN",
  "industry": "保险",
  "industryDesc": "医疗保险",
  "useCase": "重疾险理赔",
  "useCaseDesc": "重疾险理赔的咨询与受理与处理",
  "supportedLanguages": "zh-CN",
  "sop": "# Procedure\n1. 坐席开场问候，核实报案人身份与保单信息。\n2. 了解出险情况，确认就诊医院与诊断结果。\n3. 讲解重疾险理赔范围、所需材料与办理时限。\n4. 指导客户提交材料，告知审核进度查询方式。\n5. 确认客户无疑问后礼貌收尾，告知后续联系安排。\n\n# Referance file:\n理赔材料：诊断证明、病理报告、住院病历、费用清单、身份证与银行卡复印件。审核时限一般为材料齐全后 10 个工作日。"
}

```

---



## 3. 返回结果（SopConfirmResponse）



### 3.1 返回结构


| 字段                     | 类型     | 说明                                                                                                                                   |
| ---------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------ |
| `taskId`               | string | 输入回显                                                                                                                                 |
| `agentName`            | string | 输入回显                                                                                                                                 |
| `agentScenario`        | string | 输入回显；调用接口3时应传相同值 |
| `region`               | string | 输入回显                                                                                                                                 |
| `industry`             | string | 输入回显                                                                                                                                 |
| `industryDesc`         | string | 输入回显                                                                                                                                 |
| `useCase`              | string | 输入回显                                                                                                                                 |
| `useCaseDesc`          | string | 输入回显                                                                                                                                 |
| `supportedLanguages`   | string | 输入回显                                                                                                                                 |
| `sop`                  | string | 输入回显                                                                                                                                 |
| `questions`            | array  | 澄清问题列表                                                                                                                               |
| `questions[].question` | string | 澄清问题内容；返回前统一翻译为 `supportedLanguages` 中的首个主语言。                                                                                         |
| `questions[].answer`   | string | 优先使用 Procedure 或 SOP 参考资料中的来源接地答案；原文没有完整答案时生成可人工审核的建议，禁止编造内部金额、时限、系统名等硬指标；仍无法回答时返回包含具体问题的人工确认提示。不同问题的答案会经过重复/近似重复门禁。返回前与对应 question 成对翻译为主语言，并保持数字、百分比、产品名及变量引用。**接口3 直接消费** `answer`**，调用方应审核后再提交。** |
| `sopMarkdown`          | string | 服务端对 `sop` 入参的归一化解析结果（节点化 markdown，含 Referance 段），供调用方核对步骤理解；接口3 传同一 `sop` 时服务端解析结果与此一致                                              |




### 3.2 返回示例

```json
{
  "taskId": "verify_step2_param_link_v3",
  "agentName": "changan_auto_new_user_loan",
  "agentScenario": "outbound",
  "region": "CN",
  "industry": "汽车金融",
  "industryDesc": "长安汽车新车销售与金融服务",
  "useCase": "贷款意向识别",
  "useCaseDesc": "新用户购车贷款咨询与授信提额",
  "supportedLanguages": "zh-CN",
  "sop": "# Procedure\n1. 坐席开场问候，确认客户身份与来电意图，告知通话将被录音。\n2. 了解客户购车预算、意向车型与用车场景，按需推荐 2-3 款车型。\n3. 介绍贷款方案与月供试算，询问客户贷款意向。\n4. 客户有意向则收集姓名、联系方式、所在城市，预约到店试驾。\n5. 感谢客户，告知后续跟进安排，礼貌结束通话。\n\n# Referance file:\n主推车型：CS75 PLUS、UNI-V。贷款利率区间 3.5%-6.8%，最长 60 期。试驾需至少提前 1 天预约。",
  "questions": [
    {
      "question": "开场欢迎并说明来意时，需要向客户披露哪些信息（如机构名称、通话录音告知）？",
      "answer": "需告知机构名称、来意目的，并明确说明通话将被录音（SOP 步骤1 已写明录音告知）。"
    },
    {
      "question": "试驾预约需要满足哪些前提，需要客户准备什么？",
      "answer": "需至少提前 1 天预约，客户试驾需携带驾驶证（来自 Referance file）。"
    },
    {
      "question": "评估贷款资格并收集资料时，哪些资料缺失必须中止流程、哪些可以后补？",
      "answer": ""
    },
    {
      "question": "讲解贷款方案并预约试驾时，客户明确拒绝或犹豫分别怎么跟进？",
      "answer": ""
    },
    {
      "question": "贷款利率与期数的可承诺范围是多少，超出时如何回应客户？",
      "answer": "利率区间 3.5%-6.8%、最长 60 期（来自 Referance file）；超出范围的诉求如何回应，SOP 未写明，仍需人工补充。"
    }
  ],
  "sopMarkdown": "# Step1 主SOP（API 注入文本解析）\n\n## 1. 坐席开场问候\n- node_name: 坐席开场问候，确认客户身份与来电意图，告知通话将被录音。\n- node_id: `node_001`\n\n## 2. 了解客户购车预算、意向车型与用车场景\n- node_name: 了解客户购车预算、意向车型与用车场景，按需推荐 2-3 款车型。\n- node_id: `node_002`\n\n## 3. 介绍贷款方案与月供试算\n- node_name: 介绍贷款方案与月供试算，询问客户贷款意向。\n- node_id: `node_003`\n\n## 4. 客户有意向则收集姓名、联系方式、所在城市\n- node_name: 客户有意向则收集姓名、联系方式、所在城市，预约到店试驾。\n- node_id: `node_004`\n\n## 5. 感谢客户，告知后续跟进安排\n- node_name: 感谢客户，告知后续跟进安排，礼貌结束通话。\n- node_id: `node_005`\n\n# Referance file:\n\n主推车型：CS75 PLUS、UNI-V。贷款利率区间 3.5%-6.8%，最长 60 期。试驾需至少提前 1 天预约。"
}
```

> 说明：问题由 LLM 基于业务描述、场景、SOP 节点与行业研究生成，每次调用内容会有差异（通常 5–8 条）。
> 问句一律**不含** `node_id` **/** `Node N` **/ 第 N 节点等内部节点指代**（生成规则约束 + 后置正则过滤双重保证），统一用业务动作描述（如「评估贷款资格并收集资料时」）。

---



## 4. 生成机制说明（LLM + 搜索）



### 4.1 是否使用 LLM+Prompt

是。Step2 的问题生成由 `RequirementAnalystAgent` 调用大模型完成（JSON-only 输出模式）。

补充说明：

- `supportedLanguages` 会参与问题生成时的语言约束；
- 若传入多个语言，当前以首个语言作为主语言约束；
- 例如 `ja-JP` 或 `ja-JP,zh-CN` 会优先要求生成日语问题文本；
- 在来源答案提取、缺口补答和答案去重完成后，接口会对所有 `question` 与 `answer` 执行一次最终成对翻译；漏译、错位、数字丢失或翻译后答案重复会触发重试，不会用删除源语言文本的方式伪造翻译结果；
- 所有语言的问句都禁止出现内部节点指代（`node_001`、`Node 2`、`第3节点` 等），命中后置过滤的问题会被剔除；
- 过滤后剩余不足 4 条、或未通过语言/质量门禁时，自动降级为与 SOP 节点对齐的确定性模板问题，保证可用输出（仅当连 SOP 节点都不存在时才返回 500）；
- 提问导向：只针对 SOP 原文未说清、而生成 Agent 技能包必须明确的点（完成/验收标准、分支与推进条件、异常处理、模糊术语与阈值、合规告知、角色与系统边界），原文已写明的不重复问；
- `answer` 生成规则：优先使用 Procedure / Referance file 中可直接定位的完整答案；没有完整证据时，模型结合 SOP、业务描述与常识生成可人工审核的建议，但不得补造内部金额、期限、次数、系统名等硬规则。仍无法回答时返回包含对应问题的人工确认提示。
- `answer` 一对一门禁：不同问题不得复用相同或高度相似的答案。命中重复后，仅重新补答冲突问题；模型返回的 `question` 必须与原问题完全一致，不再按数组顺序强行对齐。
- **注意**：`answer` 预填值未人工修改时会原样传入接口3 并参与技能包生成；需要人工把关时，请先核对/改写 `answer` 再调接口3。



### 4.1.1 主语言为 `en-US` / `es-MX` 但业务描述为中文时

- 问题模板会优先使用英文/西语文句骨架；**业务占位** `domain` 在无法从拉丁字母抽词、且描述中含中文时，会回落为固定短语（`en-US` → `this business scenario`，`es-MX` → `este escenario de negocio`），避免在句首出现 `For 保险。保险…` 这类中英硬拼。
- **确定性兜底**（LLM 输出未过语言门禁或质量门禁时）的问句**同样不含** `node_id`：
  - 节点名不含中文时，直接引用节点名（如 `"Identity verification at call start"`）；
  - 节点名为中文时，用通用业务短语指代环节（如 `the first critical milestone in the journey you described`），避免把中文节点标题塞进英文问句；
  - 节点中文标题仍以 Step1 SOP 正文为准人工对照。



### 4.2 是否使用 Tavily 搜索

是。Step2 会通过 `deep_research` 工具调用 Tavily（REAL 模式）补充行业检索信息，再与业务参数和 SOP 节点共同生成问题。

补充说明：

- 检索查询由业务描述/场景中的行业与场景关键词动态拼装（保险/银行/汽车金融/理赔/外呼等），无行业硬编码；
- 默认执行 1 条查询以控制耗时，可通过 `system_config.yaml` 的 `deep_research.step1_query_count` 调整（键名为 Step1 历史遗留，对 Step2 同样生效）；
- 检索失败不会中断接口，仅记录 warning，问题生成回退为仅基于业务参数与 SOP。



### 4.3 模型名优先级（已统一）

模型名优先级如下：

1. `.env` 中 `QWEN_MODEL_NAME`
2. agent yaml 中 `model_name`
3. 默认值 `Qwen/Qwen3.5-27B`

服务日志会打印来源：

- `Model initialized: <model_name> (source=env|yaml|default)`



### 4.4 问题生成 Prompt 全文（zh-CN 版）

问题生成 prompt 在代码内组装：`RequirementAnalystAgent._build_clarification_questions_prompt`（`src/mining_agents/agents/requirement_analyst_agent.py` L361-532，纯函数，便于预览/单测/人工调优），按主语言分 zh/ja/ko/en/es 五套。以下为 zh-CN 版完整结构，动态占位用 `〈〉`标出：

**① lang_policy**（语言一致性约束，由 `build_language_instruction(primary, supported_list)` 生成）

**② core_intro**（L397-405）：

```text
字段 id、category、priority 用英文；question、rationale 用 zh-CN。
请**优先**依据下列 1–5 块材料生成 〈target_q_count〉 条待澄清问题：业务描述、业务场景、主流程节点、行业研究、SOP 参考资料。
目标是为后续自动生成 Agent 技能包补齐缺失信息：**只针对 SOP 原文未说清、而技能包生成又必须明确的点提问**
（如：步骤完成/验收标准、分支与推进条件、异常与失败处理、模糊术语与阈值、合规告知义务、角色与系统/工具边界）；
原文已写明的内容不要重复问。
分工说明：question 只指向原文缺口；answer 仅在 Procedure 或 SOP 参考资料存在可直接定位的答案时预填，禁止依据行业研究推断内部政策。
问句应覆盖不同业务环节上的真实疑点，避免泛泛的「里程碑/交接」套话。
```

**③ 材料块 1–6**（L503-530）：

```text
## 1. 业务描述（business_desc）
〈"{industry}。{industryDesc}"〉

## 2. 业务场景（business_scenario）
〈"{useCase}。{useCaseDesc}"〉

## 3. 主流程步骤概要（按顺序，勿在问句里写步骤编号）
〈sop 解析后的节点大纲，纯文本名称，不含 node_id〉

## 4. 行业研究结果（research_results）
〈deep_research/Tavily 检索结论；失败或禁用时为"(未提供)"〉

## 5. SOP 参考资料（Referance file，随 SOP 附加的说明原文）
〈sop_reference_text，截断至 1500 字；无则为"(未提供)"〉

## 补充参考：Data Agent 分析（如有）
〈data_agent_results JSON，截断至 2000 字；无则整块省略〉
```

**④ req_tail**（L406-414）+ 问句规则常量 `_PLAIN_QUESTION_RULE_ZH`（L177-181）：

```text
要求：紧扣 1–5 块中的场景与流程，一句一问。
问句须直白口语（像同事当面追问），一句一问、好答；禁止 Node 1/2、node_001、第几步/上一节点 等内部指代，
改用业务动作描述（如「开场说明外呼目的时」「回顾现有保单时」）；避免公文腔套话。
只输出 JSON 数组（以 [ 开头、] 结尾），元素字段：id, question, category, priority, rationale, answer；
priority 取 high/medium/low。
answer：仅当 Procedure 或 SOP 参考资料（Referance file）中有可逐字定位的直接答案时预填；
不得依据行业研究、常识或部分线索补全内部规则。没有直接证据必须返回空字符串。
```

**关键参数与后置门禁**：


| 项             | 值                                                     | 位置         |
| ------------- | ----------------------------------------------------- | ---------- |
| 问题数           | `min(8, max(5, 节点数+2))`（5–8 条自适应）                     | L389       |
| 参考资料截断        | 1500 字                                                | L381       |
| Data Agent 截断 | 2000 字                                                | L521       |
| 门禁 1          | 去内部节点引用（正则过滤）；剩余 <4 条降级为 SOP 对齐模板问题                   | L1254-1276 |
| 门禁 2          | 非中文主语言：question/rationale/answer 字段语言合规检查，不达标批量剔除或降级  | L1281-1318 |
| 门禁 3          | 相关性/质量门禁（业务词命中）；不达标降级确定性模板问题                          | L1320+     |
| 多语言           | ja/ko/en/es 同构五套（同函数 elif 分支），en/es 另加"禁止粘贴 CJK 原文"约束 | L415-501   |


---



## 5. 调用示例



### 5.1 curl（Windows PowerShell）

```powershell
curl.exe -s -X POST "http://127.0.0.1:8007/parlantmanager/sop-confirm" `
  -H "Content-Type: application/json; charset=utf-8" `
  -d "{\"taskId\":\"verify_step2_param_link_v3\",\"agentName\":\"changan_auto_new_user_loan\",\"agentScenario\":\"outbound\",\"region\":\"CN\",\"industry\":\"汽车金融\",\"industryDesc\":\"长安汽车新车销售与金融服务\",\"useCase\":\"贷款意向识别\",\"useCaseDesc\":\"新用户购车贷款咨询与授信提额\",\"supportedLanguages\":\"zh-CN\",\"sop\":\"# Procedure\n1. 坐席开场问候，确认客户身份与来电意图，告知通话将被录音。\n2. 了解客户购车预算、意向车型与用车场景，按需推荐 2-3 款车型。\n3. 介绍贷款方案与月供试算，询问客户贷款意向。\n4. 客户有意向则收集姓名、联系方式、所在城市，预约到店试驾。\n5. 感谢客户，告知后续跟进安排，礼貌结束通话。\n\n# Referance file:\n主推车型：CS75 PLUS、UNI-V。贷款利率区间 3.5%-6.8%，最长 60 期。试驾需至少提前 1 天预约。\"}" `
  -o "output/parlantmanager_sop_confirm_last_response.pretty.json"
```



### 5.2 Postman

- Method: `POST`
- URL: `http://127.0.0.1:8007/parlantmanager/sop-confirm`
- Header: `Content-Type: application/json`
- Body: 选择 `raw` + `JSON`，填入 2.3 的请求示例

