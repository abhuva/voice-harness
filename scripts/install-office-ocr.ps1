[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z0-9][a-zA-Z0-9.-]{0,253}$')]
    [string]$Office = 'office-pc',
    [string]$Nextcloud = (Join-Path $env:USERPROFILE 'Nextcloud'),
    [string]$OfficeNextcloud
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$localFolder = Get-Item -LiteralPath $Nextcloud
if (!$localFolder.PSIsContainer) { throw 'Select the local Nextcloud folder.' }
$config = Join-Path $root 'var/ocr-office.json'
$install = @'
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$bundle = Join-Path $env:USERPROFILE 'BUNDLE_NAME'
try {
    $settings = [IO.File]::ReadAllText($bundle) | ConvertFrom-Json
} finally {
    Remove-Item -LiteralPath $bundle -ErrorAction SilentlyContinue
}
$folder = $settings.nextcloud
if (!$folder) { $folder = Join-Path $env:USERPROFILE 'Nextcloud' }
$nextcloud = Get-Item -LiteralPath $folder
if (!$nextcloud.PSIsContainer) { throw 'Select the Office PC Nextcloud folder.' }
$python = Join-Path $env:LOCALAPPDATA 'DoclingV2/venv/Scripts/python.exe'
& $python -I -c 'import sys; sys.exit(sys.version_info < (3, 13))'
if ($LASTEXITCODE) { throw 'Office PC needs its Docling V2 Python runtime.' }
$install = Join-Path $env:LOCALAPPDATA 'VoiceHarness/ocr-office'
$package = Join-Path $install 'src/voice_harness'
New-Item -ItemType Directory -Path $package -Force | Out-Null
foreach ($file in $settings.files.PSObject.Properties) {
    if ($file.Name -notmatch '^[a-z_][a-z0-9_]*\.py$') { throw 'Invalid OCR worker filename.' }
    $target = Join-Path $package $file.Name
    [IO.File]::WriteAllBytes("$target.tmp", [Convert]::FromBase64String($file.Value))
    Move-Item -LiteralPath "$target.tmp" -Destination $target -Force
}
[IO.File]::WriteAllText((Join-Path $install 'root.txt'), $nextcloud.FullName)
Write-Output 'Installed the Office PC OCR worker.'
'@

$package = Join-Path $root 'src/voice_harness'
$names = @('__init__', 'admission', 'contracts', 'gpu_counters', 'gpu_identity', 'hardware',
           'local_llama', 'ocr_convert', 'office_ocr', 'private_storage', 'resources',
           'windows_process', 'work_types', 'workspace_ocr')
$files = @{}
foreach ($module in $names) {
    $name = "$module.py"
    $files[$name] = [Convert]::ToBase64String([IO.File]::ReadAllBytes((Join-Path $package $name)))
}
$request = @{nextcloud = $OfficeNextcloud; files = $files} | ConvertTo-Json -Compress -Depth 3
$bundleName = 'voice-harness-ocr-install-' + [guid]::NewGuid().ToString('N') + '.json'
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($install.Replace('BUNDLE_NAME', $bundleName)))
$connection = @('-oBatchMode=yes', '-oStrictHostKeyChecking=yes', '-oConnectTimeout=5',
                '-oServerAliveInterval=5', '-oServerAliveCountMax=3', '-oClearAllForwardings=yes', '-oForwardAgent=no')
$inputFile = [IO.Path]::GetTempFileName()
try {
    [IO.File]::WriteAllText($inputFile, $request)
    scp @connection $inputFile "${Office}:$bundleName"
    if ($LASTEXITCODE) { throw 'Could not copy the OCR worker to Office PC.' }
    ssh -n -T @connection $Office powershell.exe -NoProfile -NonInteractive -EncodedCommand $encoded
    if ($LASTEXITCODE) { throw 'Could not install the OCR worker over SSH.' }
} finally {
    Remove-Item -LiteralPath $inputFile
}
New-Item -ItemType Directory -Path (Split-Path -Parent $config) -Force | Out-Null
$settings = @{ssh_host = $Office; nextcloud_root = $localFolder.FullName} | ConvertTo-Json
[IO.File]::WriteAllText("$config.tmp", $settings)
Move-Item -LiteralPath "$config.tmp" -Destination $config -Force
Write-Output 'Office PC OCR is enabled for this Monitor checkout.'
