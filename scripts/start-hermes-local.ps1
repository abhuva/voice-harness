[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$homePath = Join-Path $root 'var/hermes-local'
$keyPath = Join-Path $homePath 'api.key'
$configPath = Join-Path $homePath 'config.yaml'
$origin = 'http://127.0.0.1:8642'
$inference = 'http://127.0.0.1:18770/v1'
$model = 'lfm3-local'
$hermes = Join-Path $env:LOCALAPPDATA 'hermes/bin/hermes.exe'
if (!(Test-Path -LiteralPath $hermes -PathType Leaf)) {
    throw 'Install the native Hermes Agent CLI before starting the local gateway.'
}

New-Item -ItemType Directory -Force -Path $homePath | Out-Null
if (!(Test-Path -LiteralPath $keyPath)) {
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $bytes = New-Object byte[] 32
        $random.GetBytes($bytes)
        $key = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
        $file = [IO.File]::Open($keyPath, 'CreateNew', 'Write', 'None')
        try {
            $encoded = [Text.Encoding]::ASCII.GetBytes($key)
            $file.Write($encoded, 0, $encoded.Length)
        } finally { $file.Dispose() }
    } finally { $random.Dispose() }
} else {
    $key = [IO.File]::ReadAllText($keyPath).Trim()
}
if ($key -cnotmatch '^[0-9a-f]{64}$') { throw 'The dedicated Hermes gateway key is invalid.' }

if (!(Test-Path -LiteralPath $configPath)) {
    @"
model:
  provider: custom
  default: $model
  base_url: $inference
  context_length: 65536
local_runtime:
  enabled: false
platform_toolsets:
  api_server: [web, browser, file, memory]
memory:
  memory_enabled: true
  user_profile_enabled: true
  write_approval: true
auxiliary:
  background_review:
    enabled: false
"@ | Set-Content -LiteralPath $configPath -Encoding Ascii
}

$headers = @{ Authorization = "Bearer $key" }
function Test-Gateway {
    try {
        $api = Invoke-RestMethod -UseBasicParsing -TimeoutSec 2 -Uri "$origin/v1/capabilities" -Headers $headers
        return $api.object -eq 'hermes.api_server.capabilities' -and $api.auth.required -eq $true -and
            $api.endpoints.runs.path -eq '/v1/runs'
    } catch { return $false }
}

& (Join-Path $PSScriptRoot 'start-lfm3-server.ps1') -Context 65536 | Out-Null
if ($model -notin @((Invoke-RestMethod -UseBasicParsing -TimeoutSec 3 -Uri "$inference/models").data.id)) {
    throw 'The local inference server does not advertise lfm3-local.'
}
$props = Invoke-RestMethod -UseBasicParsing -TimeoutSec 15 -Uri "http://127.0.0.1:18770/props?model=$model"
if ($props.default_generation_settings.n_ctx -lt 65536) {
    throw 'The LFM3 endpoint needs a 65,536-token window for this Hermes profile.'
}
if (Get-NetTCPConnection -LocalPort 8642 -State Listen -ErrorAction SilentlyContinue) {
    if (!(Test-Gateway)) { throw 'Port 8642 is in use by a different server.' }
    Write-Output "Hermes is ready at $origin."
    return
}

$variables = @{
    HERMES_HOME = $homePath
    API_SERVER_ENABLED = 'true'
    API_SERVER_HOST = '127.0.0.1'
    API_SERVER_PORT = '8642'
    API_SERVER_KEY = $key
}
$previous = @{}
try {
    foreach ($name in $variables.Keys) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $variables[$name], 'Process')
    }
    $gateway = Start-Process -FilePath $hermes -ArgumentList 'gateway', 'run' -WorkingDirectory $homePath `
        -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $homePath 'gateway-out.txt') `
        -RedirectStandardError (Join-Path $homePath 'gateway-err.txt')
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
$deadline = (Get-Date).AddSeconds(55)
do {
    if (Test-Gateway) {
        Write-Output "Hermes is ready at $origin."
        return
    }
    if ($gateway.HasExited) { break }
    Start-Sleep -Milliseconds 400
} while ((Get-Date) -lt $deadline)
throw 'Hermes did not become ready. Check var/hermes-local/gateway-err.txt.'
