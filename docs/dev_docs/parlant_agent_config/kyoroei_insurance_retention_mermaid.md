# Mermaid diagrams extracted from kyoroei_insurance_retention zip

## Global flowchart
```mermaid
flowchart TD
    R[Agent Root
kyoroei_insurance_retention]
    A[00_agent_base]
    B[01_agent_rules]
    C[02_journeys]
    D[03_tools]
    R --> A
    R --> B
    R --> C
    R --> D
    A1[agent_metadata.json
lang zh-CN
priority 5
timeout 3600]
    A2[agent_observability.json
metrics 3
response_time resolution_rate fallback_rate]
    A3[agent_user_profiles.json
segments 3
personas 2]
    A4[glossary_master.json
terms 114]
    A5[step glossaries
6 files linked to main nodes]
    A --> A1
    A --> A2
    A --> A3
    A --> A4
    A --> A5
    B1[agent_guidelines.json
guidelines 4
main sop references this file]
    B2[agent_canned_responses.json
global canned responses 4]
    B3[agent_observations.json
global observations 3]
    B --> B1
    B --> B2
    B --> B3
    C0[main sop
6 main nodes]
    C --> C0
    NODE_001[node_001
Initial Contact and Verification]
    NODE_002[node_002
Intent Recognition and State Detection]
    NODE_003[node_003
Compliance-based Retention Attempt]
    NODE_004[node_004
Product Presentation and Needs Alignment]
    NODE_005[node_005
Intent Confirmation and Conversion Guidance]
    NODE_006[node_006
Closing and Follow-up Arrangement]
    C0 --> NODE_001 --> NODE_002 --> NODE_003 --> NODE_004 --> NODE_005 --> NODE_006
    J_branch_Initial_Contact_and_Verification_node_001[branch
branch_Initial_Contact_and_Verification_node_001]
    NODE_001 -.-> J_branch_Initial_Contact_and_Verification_node_001
    J_edge_node_001_user_hesitation_001[edge
edge_node_001_user_hesitation_001]
    NODE_001 -.-> J_edge_node_001_user_hesitation_001
    J_edge_node_001_user_complaint_002[edge
edge_node_001_user_complaint_002]
    NODE_001 -.-> J_edge_node_001_user_complaint_002
    J_edge_node_001_direct_refusal_003[edge
edge_node_001_direct_refusal_003]
    NODE_001 -.-> J_edge_node_001_direct_refusal_003
    J_branch_Intent_Recognition_and_State_Detection_node_002[branch
branch_Intent_Recognition_and_State_Detection_node_002]
    NODE_002 -.-> J_branch_Intent_Recognition_and_State_Detection_node_002
    J_edge_node_002_user_hesitation_001[edge
edge_node_002_user_hesitation_001]
    NODE_002 -.-> J_edge_node_002_user_hesitation_001
    J_edge_node_002_user_complaint_002[edge
edge_node_002_user_complaint_002]
    NODE_002 -.-> J_edge_node_002_user_complaint_002
    J_edge_node_002_value_inquiry_003[edge
edge_node_002_value_inquiry_003]
    NODE_002 -.-> J_edge_node_002_value_inquiry_003
    J_branch_Compliance_based_Retention_Attempt_node_003[branch
branch_Compliance_based_Retention_Attempt_node_003]
    NODE_003 -.-> J_branch_Compliance_based_Retention_Attempt_node_003
    J_branch_Product_Presentation_and_Needs_Alignment_node_004[branch
branch_Product_Presentation_and_Needs_Alignment_node_004]
    NODE_004 -.-> J_branch_Product_Presentation_and_Needs_Alignment_node_004
    J_branch_Intent_Confirmation_and_Conversion_Guidance_node_005[branch
branch_Intent_Confirmation_and_Conversion_Guidance_node_005]
    NODE_005 -.-> J_branch_Intent_Confirmation_and_Conversion_Guidance_node_005
    J_branch_Closing_and_Follow_up_Arrangement_node_006[branch
branch_Closing_and_Follow_up_Arrangement_node_006]
    NODE_006 -.-> J_branch_Closing_and_Follow_up_Arrangement_node_006
    T_NODE_001[tool_meta
send_official_material
input topic output sent]
    NODE_001 --> T_NODE_001
    T_NODE_002[tool_meta
send_official_material
input topic output sent]
    NODE_002 --> T_NODE_002
    T_NODE_003[tool_meta
send_official_material
input topic output sent]
    NODE_003 --> T_NODE_003
    T_NODE_004[tool_meta
send_official_material
input topic output sent]
    NODE_004 --> T_NODE_004
    T_NODE_005[tool_meta
send_official_material
input topic output sent]
    NODE_005 --> T_NODE_005
    T_NODE_006[tool_meta
send_official_material
input topic output sent]
    NODE_006 --> T_NODE_006
    C0 -.global_ref.-> B1
    A5 -.node scoped terms.-> C0
```

## Mindmap
```mermaid
mindmap
  root((kyoroei_insurance_retention))
    00_agent_base
      agent_metadata.json
        agent_id kyoroei_insurance_retention_001
        default_language zh-CN
        timeout 3600
      agent_observability.json
        enabled true
        metric response_time
        metric resolution_rate
        metric fallback_rate
        log_level INFO
      agent_user_profiles.json
        segment 保险认知不足型
        segment 时间敏感型
        segment 价格敏感型
        persona 保守型用户
        persona 高效型用户
      glossary
        glossary_master.json terms 114
        step5_Closing_and_Follow_up_Arrangement_node_006.json terms 20
        step5_Compliance_based_Retention_Attempt_node_003.json terms 16
        step5_Initial_Contact_and_Verification_node_001.json terms 18
        step5_Intent_Confirmation_and_Conversion_Guidance_node_005.json terms 16
        step5_Intent_Recognition_and_State_Detection_node_002.json terms 20
        step5_Product_Presentation_and_Needs_Alignment_node_004.json terms 17
    01_agent_rules
      agent_guidelines.json guidelines 4
        healthcare_greet_001
        healthcare_privacy_001
        healthcare_symptom_001
        healthcare_transfer_001
      agent_canned_responses.json canned_responses 4
        healthcare_cr_greet_001
        healthcare_cr_privacy_001
        healthcare_cr_symptom_001
        healthcare_cr_transfer_001
      agent_observations.json observations 3
        healthcare_obs_high_risk_001
        healthcare_obs_privacy_data_001
        healthcare_obs_symptom_detail_001
    02_journeys
      kyoroei_insurance_retention_main
        node_001 Initial Contact and Verification
          branch branch_Initial_Contact_and_Verification_node_001
          edge edge_node_001_user_hesitation_001
          edge edge_node_001_user_complaint_002
          edge edge_node_001_direct_refusal_003
        node_002 Intent Recognition and State Detection
          branch branch_Intent_Recognition_and_State_Detection_node_002
          edge edge_node_002_user_hesitation_001
          edge edge_node_002_user_complaint_002
          edge edge_node_002_value_inquiry_003
        node_003 Compliance-based Retention Attempt
          branch branch_Compliance_based_Retention_Attempt_node_003
        node_004 Product Presentation and Needs Alignment
          branch branch_Product_Presentation_and_Needs_Alignment_node_004
        node_005 Intent Confirmation and Conversion Guidance
          branch branch_Intent_Confirmation_and_Conversion_Guidance_node_005
        node_006 Closing and Follow-up Arrangement
          branch branch_Closing_and_Follow_up_Arrangement_node_006
      branch_Closing_and_Follow_up_Arrangement_node_006
        branch_state_000 branch_state_000 拒绝信号识别
        branch_state_001 branch_state_001 合规挽留启动
        branch_state_002 branch_state_002 价值主张重申
        branch_state_003 branch_state_003 异议处理
        branch_state_004 branch_state_004 主流程回归
      branch_Compliance_based_Retention_Attempt_node_003
        branch_state_000 branch_state_010 拒绝信号确认
        branch_state_001 branch_state_011 合规话术执行
        branch_state_002 branch_state_012 价值重申
        branch_state_003 branch_state_013 异议处理
        branch_state_004 branch_state_014 流程回归
      branch_Initial_Contact_and_Verification_node_001
        branch_state_000 branch_state_000 拒绝信号识别
        branch_state_001 branch_state_001 合规挽留启动
        branch_state_002 branch_state_002 身份验证流程
        branch_state_003 branch_state_003 异议处理
        branch_state_004 branch_state_004 流程回归
      branch_Intent_Confirmation_and_Conversion_Guidance_node_005
        branch_state_000 branch_state_005 意图探测
        branch_state_001 branch_state_006 合规澄清
        branch_state_002 branch_state_007 价值传递
        branch_state_003 branch_state_008 障碍消除
        branch_state_004 branch_state_009 转化推进
        branch_state_005 branch_state_010 流程闭环
      branch_Intent_Recognition_and_State_Detection_node_002
        branch_state_000 拒绝信号检测
        branch_state_001 合规挽留启动
        branch_state_002 核心诉求回应
        branch_state_003 二次确认引导
        branch_state_004 流程回归决策
      branch_Product_Presentation_and_Needs_Alignment_node_004
        branch_state_000 branch_state_000 产品价值阐述
        branch_state_001 branch_state_001 需求探索
        branch_state_002 branch_state_002 方案匹配
        branch_state_003 branch_state_003 异议处理
        branch_state_004 branch_state_004 转化推进
        branch_state_005 branch_state_005 流程收尾
      edge_node_001_direct_refusal_003
        edge_node_001_direct_refusal_003_state_000 边缘场景处理
      edge_node_001_user_complaint_002
        edge_node_001_user_complaint_002_state_000 边缘场景处理
      edge_node_001_user_hesitation_001
        edge_node_001_user_hesitation_001_state_000 边缘场景处理
      edge_node_002_user_complaint_002
        edge_node_002_user_complaint_002_state_000 边缘场景处理
      edge_node_002_user_hesitation_001
        edge_node_002_user_hesitation_001_state_000 边缘场景处理
      edge_node_002_value_inquiry_003
        edge_node_002_value_inquiry_003_state_000 边缘场景处理
    03_tools
      step5_Closing_and_Follow_up_Arrangement_node_006
        send_official_material
          input topic
          output sent
      step5_Compliance_based_Retention_Attempt_node_003
        send_official_material
          input topic
          output sent
      step5_Initial_Contact_and_Verification_node_001
        send_official_material
          input topic
          output sent
      step5_Intent_Confirmation_and_Conversion_Guidance_node_005
        send_official_material
          input topic
          output sent
      step5_Intent_Recognition_and_State_Detection_node_002
        send_official_material
          input topic
          output sent
      step5_Product_Presentation_and_Needs_Alignment_node_004
        send_official_material
          input topic
          output sent
```
