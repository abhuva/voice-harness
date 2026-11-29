[CmdletBinding()]
param(
    [string]$Task,
    [string[]]$File = @(),
    [string]$Revision = 'HEAD',
    [string]$Repo = (Get-Location).Path,
    [string]$Config,
    [string]$Assets,
    [switch]$Status
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (!$Config) { $Config = Join-Path $root 'var/pi-review/client.json' }
if (!$Assets) {
    $Assets = Join-Path $root 'var'
    if (!(Test-Path -LiteralPath (Join-Path $Assets 'voice/runtime/python.exe'))) {
        $Assets = Join-Path (Split-Path -Parent $root) 'kindroid/var'
    }
}
$python = Join-Path $Assets 'voice/runtime/python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Restore the Windows speech bundle or supply -Assets.' }
$bootstrap = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('voice_harness.review_cli', run_name='__main__')"
$reviewArgs = @('--config', $Config, '--repo', $Repo, '--revision', $Revision)
if ($Status) {
    $reviewArgs += '--status'
} else {
    if (!$Task -or !$File) { throw 'Supply -Task and at least one -File.' }
    $reviewArgs += @('--task', $Task)
    foreach ($path in $File) { $reviewArgs += @('--file', $path) }
}
$previousEncoding = $env:PYTHONIOENCODING
try {
    $env:PYTHONIOENCODING = 'utf-8'
    & $python -c $bootstrap (Join-Path $root 'src') @reviewArgs
    exit $LASTEXITCODE
} finally {
    $env:PYTHONIOENCODING = $previousEncoding
}
