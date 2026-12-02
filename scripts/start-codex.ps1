[CmdletBinding()]
param(
    [string]$Root,
    [string]$Python,
    [string]$Codex,
    [switch]$Remote
)

$ErrorActionPreference = 'Stop'
$code = Split-Path -Parent $PSScriptRoot
if (!$Root) { $Root = $code }
$root = (Resolve-Path -LiteralPath $Root).Path
$pythonArgs = @()
if (!$Python) {
    $Python = (Get-Command py.exe -ErrorAction SilentlyContinue).Source
    if ($Python) { $pythonArgs = @('-3') }
    else { $Python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
}
if (!$Python) { throw 'The Codex service requires Python 3.11 or newer.' }
$appArgs = @('--root', $root)
if ($Codex) { $appArgs += @('--codex', (Resolve-Path -LiteralPath $Codex).Path) }
if ($Remote) { $appArgs += '--remote' }
$bootstrap = "import sys; sys.version_info >= (3, 11) or sys.exit('The Codex service requires Python 3.11 or newer.'); import runpy; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('voice_harness.codex_service', run_name='__main__')"
& $Python @pythonArgs -c $bootstrap (Join-Path $code 'src') @appArgs
if ($LASTEXITCODE) { throw 'Codex service did not start or close normally.' }
