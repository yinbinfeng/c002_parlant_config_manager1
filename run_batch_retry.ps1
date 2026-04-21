# -*- coding: utf-8 -*-
$ErrorActionPreference = "Continue"
if (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}

$ProjectRoot = "E:\cursorworkspace\c002_parlant_config_manager1"
Set-Location $ProjectRoot

$PythonExe = "C:\Users\40166\.conda\envs\python3.11\python.exe"
$ScenarioFile = Join-Path $ProjectRoot "batch_scenarios.json"

$TmpBase = Join-Path $ProjectRoot "tmp_batch"
$OutBase = Join-Path $ProjectRoot "out"
$LogBase = Join-Path $OutBase "logs"
$RunReportPath = Join-Path $OutBase "run_report.csv"
$FailedFilePath = Join-Path $OutBase "failed_scenarios.txt"
$RunLockPath = Join-Path $OutBase ".run_batch_retry.lock"

$MaxRetries = 2

[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"

function To-Slug([string]$s) {
    if ([string]::IsNullOrWhiteSpace($s)) { throw "empty scenario name" }
    $slug = $s.ToLower()
    $slug = [regex]::Replace($slug, "[^a-z0-9]+", "_")
    $slug = [regex]::Replace($slug, "_+", "_").Trim("_")
    if ([string]::IsNullOrWhiteSpace($slug)) { throw "empty slug: $s" }
    return $slug
}

function Ensure-AgentScope {
    & $PythonExe -c "import agentscope" 2>$null
    if ($LASTEXITCODE -eq 0) { return }

    & $PythonExe -m pip install agentscope -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
    if ($LASTEXITCODE -eq 0) { return }

    & $PythonExe -m pip install agentscope -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn
    if ($LASTEXITCODE -ne 0) { throw "agentscope install failed twice" }
}

function Strip-AnsiToFile([string]$path) {
    if (!(Test-Path $path)) { return }
    $raw = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
    $clean = [regex]::Replace($raw, "\x1B\][^\x07]*\x07", "")
    $clean = [regex]::Replace($clean, "\x1B\[[0-9;?]*[A-Za-z]", "")
    $clean = [regex]::Replace($clean, "\x1B", "")
    $clean = [regex]::Replace($clean, "(?<![A-Za-z0-9_])\[[0-9;]{1,8}[A-Za-z](?![A-Za-z0-9_])", "")
    $clean = [regex]::Replace($clean, "(?m)^\s*\+?\s*CategoryInfo\s*:.*$\r?\n?", "")
    $clean = [regex]::Replace($clean, "(?m)^\s*\+?\s*FullyQualifiedErrorId\s*:.*$\r?\n?", "")
    [System.IO.File]::WriteAllText($path, $clean, [System.Text.Encoding]::UTF8)
}

function Read-TextAutoEncoding([string]$path) {
    if (!(Test-Path $path)) { return "" }
    $reader = New-Object System.IO.StreamReader($path, $true)
    try {
        return $reader.ReadToEnd()
    } finally {
        $reader.Dispose()
    }
}

if (!(Test-Path $ScenarioFile)) { throw "missing scenario file: $ScenarioFile" }

New-Item -ItemType Directory -Force -Path $OutBase | Out-Null
New-Item -ItemType Directory -Force -Path $LogBase | Out-Null
New-Item -ItemType Directory -Force -Path $TmpBase | Out-Null

if (Test-Path $RunLockPath) {
    $lockPid = Get-Content $RunLockPath -Raw -ErrorAction SilentlyContinue
    if ($lockPid -and (Get-Process -Id ([int]$lockPid) -ErrorAction SilentlyContinue)) {
        throw "run_batch_retry.ps1 is already running (PID=$lockPid)"
    }
    Remove-Item $RunLockPath -Force -ErrorAction SilentlyContinue
}
Set-Content -Path $RunLockPath -Value $PID -Encoding UTF8

Ensure-AgentScope
$scenariosObj = Get-Content $ScenarioFile -Raw | ConvertFrom-Json

$records = @()
$failed = @()
if (Test-Path $RunReportPath) { Remove-Item $RunReportPath -Force }
if (Test-Path $FailedFilePath) { Remove-Item $FailedFilePath -Force }

foreach ($prop in $scenariosObj.PSObject.Properties) {
    $key = [string]$prop.Name
    $bizDesc = [string]$prop.Value
    $slug = To-Slug $key

    $tmpOutDir = Join-Path $TmpBase $slug
    $finalOutDir = Join-Path $OutBase $slug
    $sceneLog = Join-Path $LogBase "$slug.log"

    if (Test-Path $tmpOutDir) { Remove-Item $tmpOutDir -Recurse -Force }
    if (Test-Path $finalOutDir) { Remove-Item $finalOutDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $tmpOutDir | Out-Null
    New-Item -ItemType Directory -Force -Path $finalOutDir | Out-Null
    if (Test-Path $sceneLog) {
        Remove-Item $sceneLog -Force -ErrorAction SilentlyContinue
    }

    $ok = $false
    $attempt = 0
    $exitCode = -1
    $startAt = Get-Date
    $errMsg = ""

    while (($attempt -lt $MaxRetries) -and (-not $ok)) {
        $attempt++
        $cliArgs = @(
            "egs\v0.1.0_minging_agents\main.py",
            "--mode", "real",
            "--agent-name", $slug,
            "--max-parallel", "2",
            "--skip-clarification",
            "--force-rerun",
            "--debug", "False",
            "--start-step", "1",
            "--end-step", "8",
            "--supported-languages", "en-US",
            "--output-dir", $tmpOutDir,
            "--business-desc", $bizDesc
        )

        $tmpStdOut = Join-Path $tmpOutDir ("attempt_{0}.stdout.log" -f $attempt)
        $tmpStdErr = Join-Path $tmpOutDir ("attempt_{0}.stderr.log" -f $attempt)

        & $PythonExe @cliArgs 1> $tmpStdOut 2> $tmpStdErr
        $exitCode = $LASTEXITCODE

        $stdoutText = if (Test-Path $tmpStdOut) { Read-TextAutoEncoding $tmpStdOut } else { "" }
        $stderrText = if (Test-Path $tmpStdErr) { Read-TextAutoEncoding $tmpStdErr } else { "" }

        Write-Host ("`n===== [{0}] attempt {1}/{2} | exit={3} =====" -f $slug, $attempt, $MaxRetries, $exitCode)
        if ($stdoutText) { Write-Output $stdoutText }
        if ($stderrText) { Write-Output $stderrText }

        if ($stdoutText) { $stdoutText | Add-Content -Path $sceneLog -Encoding UTF8 }
        if ($stderrText) { $stderrText | Add-Content -Path $sceneLog -Encoding UTF8 }
        Strip-AnsiToFile $sceneLog

        $agentResultDir = Join-Path $tmpOutDir "parlant_agent_config\agents\$slug"
        $agentResultDirAlt = Join-Path $ProjectRoot "output\parlant_agent_config\agents\$slug"

        $resultSource = $null
        if (Test-Path $agentResultDir) { $resultSource = $agentResultDir }
        elseif (Test-Path $agentResultDirAlt) { $resultSource = $agentResultDirAlt }

        if (($exitCode -eq 0) -and $resultSource) {
            Copy-Item $resultSource -Destination $finalOutDir -Recurse -Force
            $ok = $true
        } else {
            $errMsg = "exit=$exitCode or missing result dir: $agentResultDir / $agentResultDirAlt"
        }
    }

    if (Test-Path $tmpOutDir) { Remove-Item $tmpOutDir -Recurse -Force }

    $durationSec = [math]::Round((New-TimeSpan -Start $startAt -End (Get-Date)).TotalSeconds, 2)
    if (-not $ok) { $failed += "$key`t$slug`t$errMsg" }

    $latestRecord = [PSCustomObject]@{
        scenario_key = $key
        slug = $slug
        success = $ok
        attempts = $attempt
        exit_code = $exitCode
        duration_sec = $durationSec
        output_dir = $finalOutDir
        log_file = $sceneLog
    }

    if (!(Test-Path $RunReportPath)) {
        $latestRecord | Export-Csv -Path $RunReportPath -NoTypeInformation -Encoding UTF8
    } else {
        $latestRecord | ConvertTo-Csv -NoTypeInformation | Select-Object -Skip 1 | Add-Content -Path $RunReportPath -Encoding UTF8
    }
}

if ($failed.Count -gt 0) {
    $failed | Set-Content -Path $FailedFilePath -Encoding UTF8
} else {
    "ALL_SUCCESS" | Set-Content -Path $FailedFilePath -Encoding UTF8
}
if (Test-Path $RunLockPath) { Remove-Item $RunLockPath -Force -ErrorAction SilentlyContinue }