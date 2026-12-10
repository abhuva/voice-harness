[CmdletBinding()]
param(
    [string]$Root,
    [string]$Python,
    [ValidateRange(1,65535)][int]$AppPort = 8789,
    [ValidateRange(1,65535)][int]$OperatorPort = 8790
)

$ErrorActionPreference = 'Stop'
$code = Split-Path -Parent $PSScriptRoot
if (!$Root) { $Root = $code }
$root = (Resolve-Path -LiteralPath $Root).Path
$state = Join-Path $root 'var'
$credentials = Join-Path $state 'hannah-tasks-credentials'
$previousAppToken = $env:HANNAH_TASKS_TOKEN
$previousOperatorToken = $env:HANNAH_TASKS_OPERATOR_TOKEN
$pythonArgs = @()
if (!$Python) {
    $Python = (Get-Command py.exe -ErrorAction SilentlyContinue).Source
    if ($Python) { $pythonArgs = @('-3') }
    else { $Python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
}
if (!$Python) { throw 'Hannah Tasks requires Python 3.11 or newer.' }
$bootstrap = "import sys; sys.version_info >= (3, 11) or sys.exit('Hannah Tasks requires Python 3.11 or newer.'); import runpy; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('voice_harness.hannah_tasks_http', run_name='__main__')"
try {
    if (!$env:HANNAH_TASKS_TOKEN) {
        $env:HANNAH_TASKS_TOKEN = [IO.File]::ReadAllText((Join-Path $credentials 'app.key')).Trim()
    }
    if (!$env:HANNAH_TASKS_OPERATOR_TOKEN) {
        $env:HANNAH_TASKS_OPERATOR_TOKEN = [IO.File]::ReadAllText((Join-Path $credentials 'operator.key')).Trim()
    }
    & $Python @pythonArgs -c $bootstrap (Join-Path $code 'src') --state $state --port $AppPort --operator-port $OperatorPort
    if ($LASTEXITCODE) { throw 'Hannah Tasks did not start or close normally.' }
} finally {
    $env:HANNAH_TASKS_TOKEN = $previousAppToken
    $env:HANNAH_TASKS_OPERATOR_TOKEN = $previousOperatorToken
}
