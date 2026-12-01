[CmdletBinding()]
param([string]$Root, [string]$Python)

$ErrorActionPreference = 'Stop'
if (!$Root) { $Root = Split-Path -Parent $PSScriptRoot }
$root = (Resolve-Path -LiteralPath $Root).Path
$runtime = Join-Path $root 'var/monitor-runtime'
$monitorPython = Join-Path $runtime 'Scripts/python.exe'
if (!(Test-Path -LiteralPath $monitorPython -PathType Leaf)) {
    if (!$Python) {
        $bundled = Join-Path $root 'var/voice/runtime/python.exe'
        $Python = if (Test-Path -LiteralPath $bundled -PathType Leaf) { $bundled } else { '3.13' }
    }
    & uv venv --python $Python $runtime
    if ($LASTEXITCODE) { throw 'Could not create the Monitor environment.' }
}
& uv pip install --python $monitorPython --only-binary :all: 'PyQt6>=6.8,<7' 'PyQt6-WebEngine>=6.8,<7'
if ($LASTEXITCODE) { throw 'Could not install Qt WebEngine for Monitor.' }
& $monitorPython -c 'from PyQt6.QtWebEngineWidgets import QWebEngineView'
if ($LASTEXITCODE) { throw 'Qt WebEngine could not load in the Monitor environment.' }
