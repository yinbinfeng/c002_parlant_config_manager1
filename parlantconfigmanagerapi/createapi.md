请使用fastapi,创建接口1,请求的参数如下
1、创建接口-》执行step1
URL：/parlantconfigmanager/create-agent
{
  "agentName": "string",
  "region": "string",
  "industry": "string",
  "industryDesc": "string",
  "useCase": "string",
  "useCaseDesc": "string"
  "supportedLanguages":"zh-CN"/"en-US"
}

响应参数
{
    "taskId": "string",
    "agentName": "string",
    "region": "string",
    "industry": "string",
    "industryDesc": "string",
    "useCase": "string",
    "useCaseDesc": "string"
    "supportedLanguages":"zh-CN"/"en-US"
    "sop": ""
}

sop的内容，格式为如下：
"main_sop_nodes": [
    {
      "node_id": "node_001",
      "node_order": "1",
      "node_name": "Call Initiation and Identity Disclosure",
      "node_key_info": "呼叫 发起 与 身份 披露"
    },
    {
      "node_id": "node_002",
      "node_order": "2",
      "node_name": "Product Introduction and Engagement",
      "node_key_info": "产品 介绍 与 参与"
    },
    {
      "node_id": "node_003",
      "node_order": "3",
      "node_name": "Compliance Retention Attempt",
      "node_key_info": "合规 挽留 尝试"
    },
    {
      "node_id": "node_004",
      "node_order": "4",
      "node_name": "Post-Retention Conversion Path",
      "node_key_info": "后续 - 挽留 转化 Path"
    },
    {
      "node_id": "node_005",
      "node_order": "5",
      "node_name": "Call Closure and Compliance Wrap-up",
      "node_key_info": "呼叫 收尾 与 合规 Wrap - up"
    }
  ]


2、确认Sop->执行step2
/parlantconfigmanager/sop-confirm
请求参数：
{
    "taskId": "string",
    "sop": "类似 身份确认与沟通建立,流失意图识别与合规挽留触发,犹豫期权益告知与转化路径引导,方案透明呈现与附加特约说明, 一个markdown格式内容,4个步骤描述,修改后的markdown格式内容"  // 用户调整过之后的内容
}

响应参数：
{
    "taskId": "string",
    "clarifying_questions": [
         {
                "question": "question1",
          },
          {
                "question": "question2",
          }
    ],
}
3、确认Question，最终的生成->执行step3-step9
/parlantconfigmanager/question-confirm
请求参数：
{
    "taskId": "string",
    "clarifying_questions": [
            {
                "question": "question1",
                "answer": "answer1",
            },
            {
                "question": "question2",
                "answer": "answer2",
            },
        ],
}
返回结果：
{
    "taskId": "string",
    "agent": "一个json格式的agent内容 ,参E:\cursorworkspace\c002_parlant_config_manager1\parlantconfigmanagerapi\exampleagent.json"
}

#切换到项目目录下，启动服务
python -m uvicorn parlantconfigmanagerapi.app:app --reload --port 8000

4、执行模式接口（支持单步与多步）
URL: /parlantconfigmanager/execute

请求参数（单步执行）:
{
  "taskId": "string", // 可选；为空则创建新任务
  "mode": "single",
  "step": "step1", // step1~step9
  "input": {
    "agentName": "string",
    "region": "string",
    "industry": "string",
    "industryDesc": "string",
    "useCase": "string",
    "useCaseDesc": "string",
    "supportedLanguages": "zh-CN"
  }
}

请求参数（多步执行）:
{
  "taskId": "string", // 可选；为空则创建新任务
  "mode": "pipeline",
  "fromStep": "step1",
  "toStep": "step9",
  "input": {
    "agentName": "string",
    "region": "string",
    "industry": "string",
    "industryDesc": "string",
    "useCase": "string",
    "useCaseDesc": "string",
    "supportedLanguages": "zh-CN"
  }
}

响应参数（统一）:
{
  "taskId": "string",
  "mode": "single/pipeline",
  "currentStep": "step1~step9",
  "status": "RUNNING/WAIT_HUMAN/FAILED/COMPLETED",
  "nextAction": "string", // 如: sop-confirm / answer_questions / none
  "message": "string"
}

5、继续执行（用于人工确认后续跑）
URL: /parlantconfigmanager/resume
请求参数:
{
  "taskId": "string",
  "fromStep": "step2", // 从当前或指定步骤继续
  "toStep": "step9"
}

响应参数:
{
  "taskId": "string",
  "currentStep": "stepX",
  "status": "RUNNING/WAIT_HUMAN/FAILED/COMPLETED",
  "nextAction": "string",
  "message": "string"
}

校验规则:
1) mode=single 时必须传 step
2) mode=pipeline 时必须传 fromStep 和 toStep，且 fromStep <= toStep
3) step6 边缘场景 journey 数量限制为 1~3 个
4) 执行范围包含人工确认节点（step1/step2）时，状态可返回 WAIT_HUMAN