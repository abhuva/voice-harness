[CmdletBinding()]
param(
    [string]$Root,
    [string]$Assets,
    [switch]$Phone,
    [switch]$Headless,
    [switch]$Monitor,
    [switch]$ClassicMonitor,
    [string]$PhoneOrigin,
    [int]$PhonePort = 8768,
    [string]$PhoneIceAddress,
    [switch]$SoftwareRendering
)

$ErrorActionPreference = 'Stop'
$code = Split-Path -Parent $PSScriptRoot
if (!$Root) { $Root = $code }
$root = (Resolve-Path -LiteralPath $Root).Path
$explicitPhone = $Phone -or (!$PSBoundParameters.ContainsKey('Phone') -and (
    $PSBoundParameters.ContainsKey('PhonePort') -or $PSBoundParameters.ContainsKey('PhoneOrigin') -or
    $PSBoundParameters.ContainsKey('PhoneIceAddress')))
if (!$ClassicMonitor -and !$explicitPhone -and ($Monitor -or !$Headless)) {
    . (Join-Path $PSScriptRoot 'monitor-runtime.ps1')
    $runtimeRoot = Resolve-MonitorRuntimeRoot $root
    $runtime = Join-Path $runtimeRoot 'var/monitor-runtime'
    if (!(Test-MonitorRuntime $runtime)) {
        if ($runtimeRoot -ne $root -and (Test-Path -LiteralPath $runtime -PathType Container) -and
            !(Test-MonitorRuntime $runtime -CoreOnly)) {
            # A partial shared install can contain files held open by another Monitor.
            $runtimeRoot = $root
            $runtime = Join-Path $runtimeRoot 'var/monitor-runtime'
        }
        Write-Host 'Preparing Voice Harness Monitor. The first launch may download its dependencies.'
        $setup = Join-Path $PSScriptRoot 'setup-monitor.ps1'
        try {
            & $setup -Root $runtimeRoot -IfNeeded
        } catch {
            if ($runtimeRoot -eq $root) { throw }
            Write-Warning 'Shared Monitor setup failed. Preparing a runtime in this checkout.'
            $runtime = Join-Path $root 'var/monitor-runtime'
            & $setup -Root $root -IfNeeded
        }
    }
    $launch = New-Object System.Diagnostics.ProcessStartInfo
    $launch.FileName = Join-Path $runtime 'Scripts/pythonw.exe'
    $launch.UseShellExecute = $false
    $launch.CreateNoWindow = $true
    $launch.EnvironmentVariables.Remove('VOICE_HARNESS_TAILNET_TOKEN')
    $bootstrap = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module('voice_harness.workspace_app', run_name='__main__')"
    $launch.Arguments = '-c "{0}" "{1}" --root "{2}"' -f $bootstrap, (Join-Path $code 'src'), (Join-Path $root '.')
    if ($Assets) { $launch.Arguments += ' --assets "{0}"' -f (Join-Path (Resolve-Path -LiteralPath $Assets).Path '.') }
    if ($SoftwareRendering) { $launch.Arguments += ' --software-rendering' }
    $process = [System.Diagnostics.Process]::Start($launch)
    if (!$process) { throw 'Voice Harness Monitor did not start.' }
    $process.Dispose()
    return
}
if (!$Assets) {
    $Assets = Join-Path $root 'var'
    if (!(Test-Path -LiteralPath (Join-Path $Assets 'voice/runtime/python.exe'))) {
        $Assets = Join-Path (Split-Path -Parent $root) 'kindroid/var'
    }
}
$Assets = (Resolve-Path -LiteralPath $Assets).Path
$python = Join-Path $Assets 'voice/runtime/python.exe'
if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Restore the Windows voice bundle or supply its directory with -Assets.'
}
if ($ClassicMonitor) {
    $module = 'voice_harness.monitor_app'
    $bootstrap = "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module(sys.argv.pop(1), run_name='__main__')"
    & $python -c $bootstrap (Join-Path $code 'src') $module --root $root
    if ($LASTEXITCODE) { throw 'Voice Harness Monitor did not start or close normally.' }
    return
}
$phoneConfig = Join-Path $root 'var/phone-launch.json'
if (!$PSBoundParameters.ContainsKey('Phone') -and (Test-Path -LiteralPath $phoneConfig -PathType Leaf)) {
    $localPhone = Get-Content -LiteralPath $phoneConfig -Raw | ConvertFrom-Json
    $Phone = $true
    if (!$PSBoundParameters.ContainsKey('PhoneOrigin')) { $PhoneOrigin = $localPhone.origin }
    if (!$PSBoundParameters.ContainsKey('PhoneIceAddress')) { $PhoneIceAddress = $localPhone.iceAddress }
}
if ($explicitPhone) { $Phone = $true }
. (Join-Path $PSScriptRoot 'bases-runtime.ps1')
$basesPath = Initialize-BasesRuntime -Root $root -Python $python
$bootstrap = "import runpy, sys; sys.path[:0] = [sys.argv.pop(1), sys.argv.pop(1), sys.argv.pop(1)]; phone_path = sys.argv.pop(1); sys.path[:0] = [phone_path] if '--phone' in sys.argv else []; runpy.run_module('voice_harness', run_name='__main__')"
$appArgs = @('--root', $root, '--assets', $Assets)
if ($Phone) {
    $appArgs += @('--phone', '--phone-port', $PhonePort)
    if ($PhoneOrigin) {
        $appArgs += @('--phone-origin', $PhoneOrigin)
        if (!$PhoneIceAddress -and (Get-Command tailscale -ErrorAction SilentlyContinue)) {
            $detected = & tailscale ip -4 2>$null
            if (!$LASTEXITCODE -and $detected) { $PhoneIceAddress = @($detected)[0] }
        }
    }
    if ($PhoneIceAddress) { $appArgs += @('--phone-ice-address', $PhoneIceAddress) }
}
if ($Headless) { $appArgs += '--headless' }
$phonePath = Join-Path $root 'var/phone-runtime'
& $python -c $bootstrap (Join-Path $code 'src') (Join-Path $root 'var/webrtc-audio-0.2.0') $basesPath $phonePath @appArgs
if ($LASTEXITCODE) { throw 'Voice Harness did not start or close normally.' }
