[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Bind,
    [Parameter(Mandatory)][string[]]$Client,
    [Parameter(Mandatory)][string]$KeyFile,
    [string]$Root,
    [string]$Assets,
    [string]$CudaPython,
    [string]$SttVulkanDevice,
    [string[]]$TtsSettingsClient,
    [string[]]$SstSettingsClient,
    [string[]]$JevosSettingsClient,
    [int]$Port = 18771,
    [ValidateSet('stt', 'tts', 'decision', 'completion')][string[]]$Capability = @('stt', 'tts', 'decision', 'completion')
)

$ErrorActionPreference = 'Stop'
$code = Split-Path -Parent $PSScriptRoot
if (!$Root) { $Root = $code }
if (!$Assets) {
    $Assets = Join-Path $Root 'var'
    if (!(Test-Path -LiteralPath (Join-Path $Assets 'voice/runtime/python.exe'))) {
        $Assets = Join-Path (Split-Path -Parent $Root) 'kindroid/var'
    }
}
$python = Join-Path $Assets 'voice/runtime/python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Restore the Windows speech bundle or supply -Assets.' }
$bootstrap = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('voice_harness.node_worker', run_name='__main__')"
$workerArgs = @('--root', $Root, '--assets', $Assets, '--bind', $Bind, '--port', $Port, '--token-file', $KeyFile)
foreach ($address in $Client) { $workerArgs += @('--client', $address) }
foreach ($address in $TtsSettingsClient) { $workerArgs += @('--tts-settings-client', $address) }
foreach ($address in $SstSettingsClient) { $workerArgs += @('--sst-settings-client', $address) }
foreach ($address in $JevosSettingsClient) { $workerArgs += @('--jevos-settings-client', $address) }
foreach ($item in $Capability) { $workerArgs += @('--capability', $item) }
if ($CudaPython) { $workerArgs += @('--cuda-python', $CudaPython) }
if ($SttVulkanDevice) { $workerArgs += @('--stt-vulkan-device', $SttVulkanDevice) }
& $python -c $bootstrap (Join-Path $code 'src') @workerArgs
exit $LASTEXITCODE
