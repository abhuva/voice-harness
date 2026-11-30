[CmdletBinding()]
param([string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'VoiceHarness/pi-review'))

$ErrorActionPreference = 'Stop'
$node = Get-Command node.exe -ErrorAction Stop
$nodeVersion = [version]((& $node --version).TrimStart('v'))
if ($nodeVersion -lt [version]'22.19.0') { throw 'Pi review requires Node.js 22.19.0 or later.' }
$release = 'prism-b12178-03ec600'
$runtimeUrl = "https://github.com/PrismML-Eng/llama.cpp/releases/download/$release"
$modelName = 'Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf'
$modelUrl = "https://huggingface.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF/resolve/main/$modelName"
$runtime = Join-Path $InstallRoot 'runtime'
$downloads = Join-Path $InstallRoot 'downloads'
$pi = Join-Path $InstallRoot 'pi'
New-Item -ItemType Directory -Force -Path $runtime, $downloads, $pi | Out-Null

function Receive-PinnedFile($url, $target, $sha256) {
    if ((Test-Path -LiteralPath $target) -and (Get-FileHash -LiteralPath $target).Hash -eq $sha256) { return }
    $partial = "$target.part"
    Write-Host "Downloading $(Split-Path -Leaf $target)"
    & curl.exe --fail --location --silent --show-error --connect-timeout 30 --speed-time 60 --speed-limit 1024 `
        --continue-at - --output $partial $url
    if ($LASTEXITCODE) { throw "Download failed for $(Split-Path -Leaf $target)." }
    if ((Get-FileHash -LiteralPath $partial).Hash -ne $sha256) {
        Remove-Item -LiteralPath $partial -Force
        throw "SHA-256 mismatch for $partial."
    }
    Move-Item -LiteralPath $partial -Destination $target -Force
}

$archives = [ordered]@{
    "llama-$release-bin-win-cuda-13.3-x64.zip" = 'a34bdb817e797243f86c5e2dd1bdf118d17ea32b6eaa4e6f32c41533b13bc2d8'
    'cudart-llama-bin-win-cuda-13.3-x64.zip' = '1462a050eb4c684921ba51dcc4cc488a036674c3e73e9945ee705b854808d03e'
}
foreach ($archive in $archives.Keys) {
    $target = Join-Path $downloads $archive
    Receive-PinnedFile "$runtimeUrl/$archive" $target $archives[$archive]
    & tar.exe -xf $target -C $runtime
    if ($LASTEXITCODE) { throw "Could not extract $archive." }
}
& npm.cmd install --prefix $pi --no-audit --no-fund --ignore-scripts --save-exact '@earendil-works/pi-coding-agent@1.7.0'
if ($LASTEXITCODE) { throw 'Pi installation failed.' }
Receive-PinnedFile $modelUrl (Join-Path $InstallRoot $modelName) 'e0fc5f3d47b9c926d52677d303b19df356a2376614b3e1cb9973865fc04ca431'
Write-Host "Pi review dependencies are ready in $InstallRoot"
