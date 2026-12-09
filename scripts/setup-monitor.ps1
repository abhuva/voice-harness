[CmdletBinding()]
param([string]$Root, [string]$Python, [switch]$IfNeeded)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'monitor-runtime.ps1')
if (!$Root) { $Root = Split-Path -Parent $PSScriptRoot }
$root = (Resolve-Path -LiteralPath $Root).Path
$runtime = Join-Path $root 'var/monitor-runtime'
$monitorPython = Join-Path $runtime 'Scripts/python.exe'

[IO.Directory]::CreateDirectory((Split-Path -Parent $runtime)) | Out-Null
$lockPath = Join-Path $root 'var/monitor-runtime.setup.lock'
$deadline = [DateTime]::UtcNow.AddSeconds(60)
$lock = $null
$waiting = $false
while (!$lock) {
    try {
        $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::Write, [IO.FileShare]::None)
    } catch [IO.IOException] {
        if (($_.Exception.GetBaseException().HResult -band 0xffff) -notin @(32, 33)) { throw }
        if ([DateTime]::UtcNow -ge $deadline) {
            throw 'Another Monitor launch is still preparing the runtime. Try again after setup finishes.'
        }
        if (!$waiting) {
            Write-Host 'Waiting for Monitor setup already in progress.'
            $waiting = $true
        }
        Start-Sleep -Milliseconds 500
    }
}
try {
    $runtimeReady = Test-MonitorRuntime $runtime
    if ($IfNeeded -and $runtimeReady) { return }
    $uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue
    if (!$uv) { throw 'Monitor setup requires uv. Make uv available on PATH, then launch Monitor again.' }
    if (!$runtimeReady -and (Test-MonitorRuntime $runtime -CoreOnly)) {
        & $uv.Source pip install --python $monitorPython --only-binary :all: --reinstall-package PyYAML `
            --reinstall-package regex 'PyYAML>=6,<7' 'regex>=2024.11.6' 'Pillow>=11.3,<14'
        if ($LASTEXITCODE -or !(Test-MonitorRuntime $runtime)) {
            throw 'Could not install the Bases dependencies. Launch Monitor again to retry setup.'
        }
        return
    }
    $installOptions = @()
    if ($runtimeReady -or (Test-MonitorRuntime $runtime -InterpreterOnly)) {
        if (!$runtimeReady) { $installOptions += '--reinstall' }
    } else {
        if (!$Python) {
            $bundled = Join-Path $root 'var/voice/runtime/python.exe'
            $Python = if (Test-Path -LiteralPath $bundled -PathType Leaf) { $bundled } else { '3.13' }
        }
        & $uv.Source venv --allow-existing --python $Python $runtime
        if ($LASTEXITCODE) { throw 'Could not create the Monitor environment. Launch Monitor again to retry setup.' }
    }
    & $uv.Source pip install --python $monitorPython @installOptions --only-binary :all: 'PyQt6>=6.8,<7' 'PyQt6-WebEngine>=6.8,<7'
    if ($LASTEXITCODE) { throw 'Could not install Qt WebEngine for Monitor. Launch Monitor again to retry setup.' }
    & $uv.Source pip install --python $monitorPython @installOptions `
        'supernotelib==0.7.3' 'PyYAML>=6,<7' 'regex>=2024.11.6' 'Pillow>=11.3,<14'
    if ($LASTEXITCODE) { throw 'Could not install the Supernote and Bases dependencies. Launch Monitor again to retry setup.' }
    if (!(Test-MonitorRuntime $runtime)) {
        throw 'The Monitor environment could not load Qt WebEngine, Qt Multimedia, Supernote or the Bases dependencies. Launch Monitor again to retry setup.'
    }
} finally {
    $lock.Dispose()
}
