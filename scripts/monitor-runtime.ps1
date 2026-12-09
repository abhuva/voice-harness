function Resolve-MonitorRuntimeRoot {
    param([string]$Root)

    $runtime = Join-Path $Root 'var/monitor-runtime'
    if ((Test-Path -LiteralPath $runtime -PathType Container) -or
        !(Test-Path -LiteralPath (Join-Path $Root '.git') -PathType Leaf)) {
        return $Root
    }

    $git = Get-Command git -CommandType Application -ErrorAction SilentlyContinue
    if (!$git) { return $Root }
    try {
        $commonDir = & $git.Source -C $Root rev-parse --path-format=absolute --git-common-dir 2>$null
        if ($LASTEXITCODE -eq 0 -and $commonDir -and (Split-Path -Leaf $commonDir) -eq '.git') {
            $primary = Split-Path -Parent $commonDir
            if (Test-Path -LiteralPath (Join-Path $primary 'scripts/setup-monitor.ps1') -PathType Leaf) {
                return (Resolve-Path -LiteralPath $primary).Path
            }
        }
    } catch {
        # A checkout without usable Git metadata can still provision its own runtime.
    }
    return $Root
}

function Test-MonitorRuntime {
    param([string]$Runtime, [switch]$InterpreterOnly, [switch]$CoreOnly)

    $python = Join-Path $Runtime 'Scripts/python.exe'
    $pythonw = Join-Path $Runtime 'Scripts/pythonw.exe'
    if (!(Test-Path -LiteralPath $python -PathType Leaf) -or
        !(Test-Path -LiteralPath $pythonw -PathType Leaf)) {
        return $false
    }
    $probe = if ($InterpreterOnly) {
        'import sys; assert sys.prefix != sys.base_prefix'
    } else {
        $core = 'from PyQt6.QtWebEngineWidgets import QWebEngineView; from PyQt6.QtMultimedia import QMediaPlayer; from supernotelib.converter import ImageConverter, TextConverter'
        if ($CoreOnly) { $core } else { "$core; import yaml, regex" }
    }
    try {
        & $python -I -c $probe 2>$null | Out-Null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}
