# 在项目根目录下用 conda python3.11 **无缓冲** 跑 main.py，终端可实时看到 loguru 日志。
# 默认：完整重跑 Step1-9（含校验），--force-rerun。
# 用法（在仓库根目录）:
#   powershell -ExecutionPolicy Bypass -File egs/v0.1.0_minging_agents/scripts/run_with_realtime_log.ps1
# 追加参数示例:
#   .\egs\v0.1.0_minging_agents\scripts\run_with_realtime_log.ps1 -- --start-step 9 --end-step 9

param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $RemainingArgs = @()
)

$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..\..")
Set-Location $root

$env:PYTHONUNBUFFERED = "1"

# 使用单引号 here-string，避免行内引号/编码导致 PowerShell 解析失败
$BusinessDesc = @'
我是日本共荣保险的外呼营销客服，目标是在用户有挂断或拒绝倾向时进行一次合规挽留，挽留成功后继续介绍保险产品并推进后续转化，同时严格遵守日本保险营销合规要求，避免投诉与误导
'@

$BusinessScenario = @'
当前处于保险合同的续保期或犹豫期结束前。客户面临是否继续缴纳保费的决策节点。此时，客户可能因为对现有保障理解不足、对价格敏感或时间紧迫，产生了退保（Churn）或不续保的意图。你的角色是专业的保险继保顾问（AI Agent），核心目标是在严格遵守监管合规的前提下，通过价值重申和需求匹配，完成客户的留存（Retention）与转化（Conversion）。
'@

$argsList = @(
    "run", "-n", "python3.11", "python", "-u",
    "egs/v0.1.0_minging_agents/main.py",
    "--mode", "real",
    "--agent-name", "kyoroei_insurance_retention",
    "--supported-languages", "zh-CN",
    "--max-parallel", "2",
    "--skip-clarification",
    "--force-rerun",
    "--debug", "True",
    "--start-step", "1",
    "--end-step", "9",
    "--business-desc", $BusinessDesc.Trim(),
    "--business-scenario", $BusinessScenario.Trim()
)
if ($RemainingArgs -and $RemainingArgs.Count -gt 0) {
    $argsList += $RemainingArgs
}

& conda @argsList
exit $LASTEXITCODE
