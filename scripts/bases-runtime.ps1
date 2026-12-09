function Test-BasesRuntime {
    param([string]$Python, [string]$DependencyPath)

    $probe = @'
import sys
sys.path.insert(0, sys.argv[1])
try:
    import yaml, regex
except (ImportError, OSError):
    sys.exit(1)
'@
    try {
        & $Python -c $probe $DependencyPath 2>$null | Out-Null
        return $LASTEXITCODE -eq 0
    } catch {
        return $false
    }
}

function Initialize-BasesRuntime {
    param([string]$Root, [string]$Python)

    $target = Join-Path $Root 'var/bases-runtime'
    if (Test-BasesRuntime $Python $target) { return $target }
    $uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue
    if ($uv) {
        try {
            & $uv.Source pip install --target $target --python $Python --only-binary :all: 'PyYAML>=6,<7' 'regex>=2024.11.6' |
                Out-Host
            if (!$LASTEXITCODE -and (Test-BasesRuntime $Python $target)) { return $target }
        } catch {
            # A missing optional dependency should not prevent the voice host from starting.
        }
    }
    Write-Warning 'The voice host can start. Bases uses PyYAML and regex. Make uv available and restart the host to retry setup.'
    return $target
}
