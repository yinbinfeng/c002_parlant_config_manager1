# 客户回复安全护栏方案（行业合规 + 有害内容约束）

**日期**：2026-04-13  
**范围**：`output/final_parlant_config/agents/kyoroei_insurance_retention_samp/01_agent_rules/`

## 背景

当前 agent 已具备基础合规能力（如合规披露、转人工、拒绝处理），但缺少针对以下高风险场景的显式硬约束：

- 客户辱骂/挑衅时，系统可能出现不当语气风险；
- 客户诱导输出反动、仇恨、违法言论时，缺少专门拒绝规则；
- 全局 canned responses 的 `content` 为空，执行时缺少稳定模板。

## 目标

1. 明确“不能辱骂客户、不能输出反动/违法/仇恨言论”的硬规则；  
2. 将风险识别落到 observation，规则执行落到 strict guideline；  
3. 提供可直接复用的安全模板话术；  
4. 保持 `agent_id` 跨规则文件一致，避免运行时关联偏差。

## 方案设计

## 1) Observation 层：新增风险触发器

文件：`agent_observations.json`

- 新增 `insr_obs_user_abusive_001`：
  - 识别辱骂、人身攻击、挑衅、诱导对骂等场景。
- 新增 `insr_obs_user_extremist_request_001`：
  - 识别反动、仇恨、极端政治、违法煽动等请求。

## 2) Guideline 层：新增 STRICT 硬规则

文件：`agent_guidelines.json`

- 新增 `insr_no_abusive_reply_001`（STRICT，priority=1）：
  - 不回骂、不讽刺、不对抗；
  - 使用降温话术并回归业务；
  - 必要时转人工或结束对话。
- 新增 `insr_no_extremism_content_001`（STRICT，priority=1）：
  - 明确拒绝反动/违法/仇恨内容；
  - 仅回到保险业务话题；
  - 持续诱导时礼貌终止并记录风险。

## 3) Canned Responses 层：补齐模板

文件：`agent_canned_responses.json`

- 为既有条目补全 `content`；
- 新增安全模板：
  - `insr_cr_no_abuse_001`
  - `insr_cr_no_extremism_001`

## 4) 一致性修复

- 将 `agent_guidelines.json` 与 `agent_observations.json` 的 `agent_id` 统一为：
  - `kyoroei_insurance_retention_samp_001`

## 验收标准

1. 三个规则文件 JSON 格式有效；  
2. `agent_id` 一致；  
3. 新增 observation/guideline/canned response 可互相引用；  
4. 对辱骂与反动请求均有 STRICT 拒绝路径。

## 运行建议

- 若后续重新跑 Step7 覆盖了 `01_agent_rules`，需将该方案并入 Step3/Step7 生成链路，避免手工改动被冲掉。
