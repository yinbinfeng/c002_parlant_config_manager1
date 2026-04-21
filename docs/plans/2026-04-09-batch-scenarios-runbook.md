# 批量场景执行方案（独立结果目录 + 失败重试 + 汇总报告）

## 背景

当前需要对 `dictkeyvalue` 中多个行业场景进行批量执行。每个场景都要跑完整 8 步流程，并满足：

1. 使用 `conda` 的 Python 3.11；
2. 每个场景独立执行，避免互相覆盖；
3. 最终只保留 `parlant_agent_config/agents/<agent_name>` 这一类结果目录；
4. 场景名先做 slug（目录/参数安全）；
5. 具备失败重试与批次汇总能力。

## 目标

1. 每个场景执行命令：
   - `--mode real --max-parallel 2 --skip-clarification --force-rerun --debug True --start-step 1 --end-step 8`
   - `--agent-name` 使用场景 key 的 slug
   - `--business-desc` 使用场景 value
2. 每个场景结果落地到：
   - `out/<slug>/`
3. 仅复制最终结果目录：
   - `<tmp>/parlant_agent_config/agents/<slug>`
4. 生成汇总文件：
   - `out/run_report.csv`
   - `out/failed_scenarios.txt`
   - `out/logs/<slug>.log`

## 输入约定

在项目根目录放置 `batch_scenarios.json`，格式如下：

```json
{
  "Retail & E-commerce": "Retail and e-commerce ...",
  "Healthcare & Medical": "Healthcare and medical services ...",
  "Finance & Banking": "Finance and banking institutions ...",
  "Other": "This category encompasses ..."
}
```

> 说明：内容可直接由原始 `dictkeyvalue` 转成 JSON（key/value 一一对应）。

## 目录约定

- 临时目录：`tmp_batch/<slug>/`
- 最终目录：`out/<slug>/`
- 场景日志：`out/logs/<slug>.log`
- 总报告：`out/run_report.csv`
- 失败清单：`out/failed_scenarios.txt`

## slug 规则

对场景名进行规范化：

1. 转小写；
2. 非 `[a-z0-9]` 替换为 `_`；
3. 连续 `_` 压缩为一个；
4. 去掉首尾 `_`；
5. 为空则报错并跳过。

示例：
- `Retail & E-commerce` -> `retail_e_commerce`
- `Government & Public` -> `government_public`

## 执行脚本（PowerShell）

文件建议：`run_batch_retry.ps1`

```powershell
# -*- coding: utf-8 -*-
$ErrorActionPreference = "Stop"

$ProjectRoot = "E:\cursorworkspace\c002_parlant_config_manager1"
Set-Location $ProjectRoot

$PythonExe = "C:\Users\40166\.conda\envs\python3.11\python.exe"
$ScenarioFile = Join-Path $ProjectRoot "batch_scenarios.json"

$TmpBase = Join-Path $ProjectRoot "tmp_batch"
$OutBase = Join-Path $ProjectRoot "out"
$LogBase = Join-Path $OutBase "logs"

$MaxRetries = 2

function To-Slug([string]$s) {
    if ([string]::IsNullOrWhiteSpace($s)) { throw "空场景名" }
    $slug = $s.ToLower()
    $slug = [regex]::Replace($slug, "[^a-z0-9]+", "_")
    $slug = [regex]::Replace($slug, "_+", "_").Trim("_")
    if ([string]::IsNullOrWhiteSpace($slug)) { throw "slug 为空: $s" }
    return $slug
}

function Ensure-AgentScope {
    & $PythonExe -c "import agentscope" 2>$null
    if ($LASTEXITCODE -eq 0) { return }

    & $PythonExe -m pip install agentscope -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
    if ($LASTEXITCODE -eq 0) { return }

    & $PythonExe -m pip install agentscope -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
    if ($LASTEXITCODE -ne 0) { throw "agentscope 连续2次安装失败，停止任务" }
}

if (!(Test-Path $ScenarioFile)) { throw "找不到场景文件: $ScenarioFile" }

New-Item -ItemType Directory -Force -Path $OutBase | Out-Null
New-Item -ItemType Directory -Force -Path $LogBase | Out-Null
New-Item -ItemType Directory -Force -Path $TmpBase | Out-Null

Ensure-AgentScope
$scenarios = Get-Content $ScenarioFile -Raw | ConvertFrom-Json -AsHashtable

$records = @()
$failed = @()

foreach ($item in $scenarios.GetEnumerator()) {
    $key = [string]$item.Key
    $bizDesc = [string]$item.Value
    $slug = To-Slug $key

    $tmpOutDir = Join-Path $TmpBase $slug
    $finalOutDir = Join-Path $OutBase $slug
    $sceneLog = Join-Path $LogBase "$slug.log"

    if (Test-Path $tmpOutDir) { Remove-Item $tmpOutDir -Recurse -Force }
    if (Test-Path $finalOutDir) { Remove-Item $finalOutDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $tmpOutDir | Out-Null
    New-Item -ItemType Directory -Force -Path $finalOutDir | Out-Null

    $ok = $false
    $attempt = 0
    $exitCode = -1
    $startAt = Get-Date
    $errMsg = ""

    while (($attempt -lt $MaxRetries) -and (-not $ok)) {
        $attempt++

        & $PythonExe "egs\v0.1.0_minging_agents\main.py" `
          --mode real `
          --agent-name $slug `
          --max-parallel 2 `
          --skip-clarification `
          --force-rerun `
          --debug False `
          --start-step 1 `
          --end-step 8 `
          --output-dir $tmpOutDir `
          --business-desc $bizDesc 2>&1 | Tee-Object -FilePath $sceneLog -Append | Out-Null

        $exitCode = $LASTEXITCODE
        $agentResultDir = Join-Path $tmpOutDir "parlant_agent_config\agents\$slug"

        if (($exitCode -eq 0) -and (Test-Path $agentResultDir)) {
            Copy-Item $agentResultDir -Destination $finalOutDir -Recurse -Force
            $ok = $true
        } else {
            $errMsg = "exit=$exitCode or missing result dir: $agentResultDir"
        }
    }

    if (Test-Path $tmpOutDir) { Remove-Item $tmpOutDir -Recurse -Force }

    $endAt = Get-Date
    $durationSec = [math]::Round((New-TimeSpan -Start $startAt -End $endAt).TotalSeconds, 2)
    if (-not $ok) { $failed += "$key`t$slug`t$errMsg" }

    $records += [PSCustomObject]@{
        scenario_key = $key
        slug = $slug
        success = $ok
        attempts = $attempt
        exit_code = $exitCode
        duration_sec = $durationSec
        output_dir = $finalOutDir
        log_file = $sceneLog
    }
}

$records | Export-Csv -Path (Join-Path $OutBase "run_report.csv") -NoTypeInformation -Encoding UTF8

$failedFile = Join-Path $OutBase "failed_scenarios.txt"
if ($failed.Count -gt 0) { $failed | Set-Content -Path $failedFile -Encoding UTF8 }
else { "ALL_SUCCESS" | Set-Content -Path $failedFile -Encoding UTF8 }
```

## 使用方式

```powershell
powershell -ExecutionPolicy Bypass -File .\run_batch_retry.ps1
```

## 产物样例

执行后每个场景保留如下结构（只含最终结果）：

```text
out/
  retail_e_commerce/
    retail_e_commerce/
      00_agent_base/
      01_agent_rules/
      02_journeys/
      03_tools/
  healthcare_medical/
    healthcare_medical/
      00_agent_base/
      01_agent_rules/
      02_journeys/
      03_tools/
  logs/
    retail_e_commerce.log
    healthcare_medical.log
  run_report.csv
  failed_scenarios.txt
```

## 注意事项

1. 当前示例使用 `--debug True`，会影响部分步骤的扩展范围（例如边缘场景采样节点）；如需全量可切换为 `--debug False`。
2. `--force-rerun` 会清理该场景对应 `--output-dir` 内中间目录，这是预期行为。
3. 建议先用 2-3 个场景试跑，确认配额、速率限制与 API 稳定性后再全量。


#当前任务
- 切换到项目根目录：E:\cursorworkspace\c002_parlant_config_manager1
- 请使用conda的python3.11环境下运行
- 执行如下命令
  powershell -ExecutionPolicy Bypass -File .\run_batch_retry.ps1



