"""Discover local Voice Harness launchers and process ancestry on Windows."""

import json
import os
from pathlib import Path
import subprocess

# Classify launch arguments inside the Windows adapter. Only the image name,
# process identity, ancestry, and recognized role leave the collector.
_INVENTORY = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$root = [regex]::Escape($env:VOICE_HARNESS_PROCESS_ROOT)
$rootArg = '(?:^|\s)--root\s+(?:"' + $root + '(?:\\\.)?\\*"|' + $root + '\\*)(?=\s|$)'
$preset = '(?:^|\s)--models-preset\s+"?' + $root + '\\var\\lfm3\\'
$hermes = [IO.Path]::Combine([Environment]::GetFolderPath('LocalApplicationData'), 'hermes\bin\hermes.exe')
$rows = @(Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId,CreationDate,Name,CommandLine,ExecutablePath |
    Where-Object { $_.ProcessId -ne $PID -and $_.CreationDate } |
    ForEach-Object {
        $role = ''
        $argsText = ([string]$_.CommandLine).Replace('/', '\')
        if ($_.Name -in @('python.exe', 'pythonw.exe') -and $argsText -match $rootArg) {
            if ($argsText -match "(?:\s-m\s+|run_module\(')voice_harness\.codex_service(?=\s|'|$)") {
                $role = 'codex'
            } elseif ($argsText -match "(?:\s-m\s+|run_module\(')voice_harness\.node_worker(?=\s|'|$)") {
                $role = 'worker'
            } elseif ($argsText -match "(?:\s-m\s+|run_module\(')voice_harness(?=\s|'|$)") {
                $role = 'voice'
            } elseif ($argsText -match "(?:\s-m\s+|run_module\(')voice_harness\.workspace_app(?=\s|'|$)") {
                $role = 'monitor'
            }
        } elseif ($_.Name -eq 'llama-server.exe' -and $argsText -match $preset) {
            $role = 'inference'
        } elseif ($_.ExecutablePath -eq $hermes -and $argsText -match '\s+gateway\s+run(?:\s|$)') {
            $role = 'hermes'
        } elseif ($_.Name -eq 'codex.exe' -and $argsText -match '\s+app-server\s+--listen\s+stdio:') {
            $role = 'app-server'
        }
        [pscustomobject]@{
            pid = $_.ProcessId
            parent = $_.ParentProcessId
            started = $_.CreationDate.ToFileTimeUtc()
            image = $_.Name
            role = $role
        }
    })
ConvertTo-Json -InputObject $rows -Compress
"""


def windows_process_inventory(root):
    if os.name != "nt":
        raise OSError("Windows process telemetry is unavailable.")
    shell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", _INVENTORY],
            env={**os.environ, "VOICE_HARNESS_PROCESS_ROOT": str(root)},
            capture_output=True, timeout=4, encoding="utf-8-sig",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise OSError("Could not read the Windows process inventory.")
        return json.loads(result.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        raise OSError("Could not read the Windows process inventory.") from None
