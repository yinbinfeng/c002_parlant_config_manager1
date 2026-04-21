# Step1 主SOP（可人工确认）

## 1. 初访待对接
- node_id: `node_000`
- instruction: 友好接待用户并确认业务咨询咨询意图
- exit_condition: 用户已明确说出具体咨询主题（如产品类型/服务名称/问题类别），且表达了期望的目标或诉求

## 2. 需求澄清中
- node_id: `node_001`
- instruction: 收集关键信息并完成需求边界确认
- exit_condition: 已获取用户的核心需求信息（至少包含：用户身份/场景、具体问题、期望结果），且用户确认信息无误

## 3. 方案匹配中
- node_id: `node_002`
- instruction: 基于需求与规则匹配可执行方案
- exit_condition: 已向用户清晰说明至少1个可执行方案，且用户表示理解方案内容

## 4. 方案确认中
- node_id: `node_003`
- instruction: 与用户确认方案与必要参数
- exit_condition: 用户已明确表示接受或拒绝当前方案，若接受则已确认关键参数；若拒绝则已说明原因

## 5. 执行与反馈
- node_id: `node_004`
- instruction: 执行方案并反馈关键结果
- exit_condition: 已向用户反馈执行结果（成功/失败/等待中），且用户对结果无进一步疑问或异议

## 6. 收尾与引导
- node_id: `node_005`
- instruction: 完成收尾并给出后续引导
- exit_condition: 用户明确表示会话结束（如感谢/再见/没问题了），或已给出后续行动指引且用户确认理解

