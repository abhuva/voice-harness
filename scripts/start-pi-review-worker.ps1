[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Bind,
    [Parameter(Mandatory)][string[]]$Client,
    [Parameter(Mandatory)][guid]$Node,
    [string]$KeyFile,
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'VoiceHarness/pi-review'),
    [string]$Python = 'python.exe',
    [int]$Port = 18773
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (!$KeyFile) { $KeyFile = Join-Path $InstallRoot 'worker.key' }
$bootstrap = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('voice_harness.review_server', run_name='__main__')"
$workerArgs = @('--install-root', $InstallRoot, '--bind', $Bind, '--port', $Port,
                '--key-file', $KeyFile, '--node', $Node.ToString())
foreach ($address in $Client) { $workerArgs += @('--client', $address) }
& $Python -c $bootstrap (Join-Path $root 'src') @workerArgs
exit $LASTEXITCODE
