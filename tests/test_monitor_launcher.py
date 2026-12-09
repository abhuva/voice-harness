"""Verify Windows Monitor runtime selection through its launcher."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
ENGINE = shutil.which("powershell.exe")
GIT = shutil.which("git")


@unittest.skipUnless(sys.platform == "win32" and ENGINE and GIT, "Windows PowerShell and Git are required")
class MonitorLauncherTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.root = self.fixture / "Monitor checkout"
        self.root.mkdir()
        scripts = self.root / "scripts"
        scripts.mkdir()
        for name in ("start.ps1", "monitor-runtime.ps1"):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        (scripts / "setup-monitor.ps1").write_text(
            """param([string]$Root, [switch]$IfNeeded)
$marker = Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'setup.txt'
Add-Content -LiteralPath $marker -Value @($Root, [string][bool]$IfNeeded)
throw 'Fixture stops before launching a graphical window.'
""",
            encoding="ascii",
        )

    def run_child(self, arguments):
        return subprocess.run(arguments, cwd=self.fixture, capture_output=True, text=True, timeout=15,
                              env={**os.environ, "VOICE_HARNESS_MONITOR_FIXTURE": str(self.fixture)},
                              creationflags=subprocess.CREATE_NO_WINDOW)

    def launch_to_fixture_setup(self, code, runtime_root, *arguments, fallback=None):
        marker = self.fixture / "setup.txt"
        marker.unlink(missing_ok=True)
        completed = self.run_child([ENGINE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                                    str(code / "scripts" / "start.ps1"), "-Monitor", *map(str, arguments)])
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("Preparing Voice Harness Monitor", completed.stdout)
        self.assertIn("Fixture stops before launching a graphical window.", completed.stderr)
        expected = [str(runtime_root), "True"]
        if fallback:
            expected.extend([str(fallback), "True"])
        self.assertEqual(marker.read_text().splitlines(), expected)

    def test_missing_runtime_runs_setup_for_the_requested_root(self):
        separate_state = self.fixture / "Separate Monitor state"
        separate_state.mkdir()
        self.launch_to_fixture_setup(self.root, self.root)
        self.launch_to_fixture_setup(self.root, separate_state, "-Root", separate_state)

    def test_interrupted_setup_runs_again_before_opening_the_window(self):
        binaries = self.root / "var" / "monitor-runtime" / "Scripts"
        binaries.mkdir(parents=True)
        for name in ("python.exe", "pythonw.exe"):
            (binaries / name).write_bytes(b"unfinished fixture")
        self.launch_to_fixture_setup(self.root, self.root)

    def test_linked_worktree_uses_the_primary_runtime_unless_it_has_its_own(self):
        worktree = self.fixture / "Linked checkout"
        for arguments in (
            ["init", "-q"],
            ["add", "scripts"],
            ["-c", "user.name=Monitor Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture"],
            ["worktree", "add", "-qb", "fixture", str(worktree)],
        ):
            completed = self.run_child([GIT, "-C", str(self.root), *arguments])
            self.assertEqual(completed.returncode, 0, completed.stderr)
        self.launch_to_fixture_setup(worktree, self.root, fallback=worktree)
        (self.root / "var" / "monitor-runtime").mkdir(parents=True)
        self.launch_to_fixture_setup(worktree, worktree)
        (worktree / "var" / "monitor-runtime").mkdir(parents=True)
        self.launch_to_fixture_setup(worktree, worktree)

    def test_setup_adds_bases_dependencies_without_reinstalling_the_working_qt_runtime(self):
        setup = self.root / "scripts" / "setup-monitor.ps1"
        shutil.copyfile(SCRIPTS / setup.name, setup)
        (setup.parent / "monitor-runtime.ps1").write_text(
            """function Test-MonitorRuntime {
    param([string]$Runtime, [switch]$CoreOnly, [switch]$InterpreterOnly)
    return $CoreOnly -or (Test-Path -LiteralPath (Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'uv.txt'))
}
""",
            encoding="ascii",
        )
        (self.fixture / "uv.ps1").write_text(
            """$marker = Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'uv.txt'
Add-Content -LiteralPath $marker -Value $args
$global:LASTEXITCODE = 0
""",
            encoding="ascii",
        )
        launcher = self.fixture / "setup-fixture.ps1"
        launcher.write_text(
            """param([string]$Root)
function Get-Command {
    return @{Source = (Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'uv.ps1')}
}
& (Join-Path $Root 'scripts/setup-monitor.ps1') -Root $Root -IfNeeded
""",
            encoding="ascii",
        )
        completed = self.run_child([ENGINE, "-NoProfile", "-ExecutionPolicy", "Bypass",
                                    "-File", str(launcher), str(self.root)])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((self.fixture / "uv.txt").read_text().splitlines(), [
            "pip", "install", "--python", str(self.root / "var/monitor-runtime/Scripts/python.exe"),
            "--only-binary", ":all:", "--reinstall-package", "PyYAML", "--reinstall-package", "regex",
            "PyYAML>=6,<7", "regex>=2024.11.6", "Pillow>=11.3,<14",
        ])

    def test_runtime_probes_require_regex_when_yaml_and_monitor_core_import(self):
        runtime = self.fixture / "isolated"
        created = self.run_child([sys.executable, "-m", "venv", "--without-pip", str(runtime)])
        self.assertEqual(created.returncode, 0, created.stderr)
        packages = runtime / "Lib" / "site-packages"
        for name, source in (
            ("yaml.py", ""),
            ("PyQt6/QtWebEngineWidgets.py", "QWebEngineView = object\n"),
            ("PyQt6/QtMultimedia.py", "QMediaPlayer = object\n"),
            ("supernotelib/converter.py", "ImageConverter = TextConverter = object\n"),
        ):
            target = packages / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="ascii")
        probe = self.fixture / "probe.ps1"
        probe.write_text(
            """param([string]$Scripts, [string]$Runtime)
. (Join-Path $Scripts 'monitor-runtime.ps1')
. (Join-Path $Scripts 'bases-runtime.ps1')
[string](Test-MonitorRuntime $Runtime -CoreOnly)
[string](Test-MonitorRuntime $Runtime)
[string](Test-BasesRuntime (Join-Path $Runtime 'Scripts/python.exe') $Runtime)
""", encoding="ascii",
        )
        command = [ENGINE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(probe), str(SCRIPTS), str(runtime)]
        missing = self.run_child(command)
        self.assertEqual(missing.returncode, 0, missing.stderr)
        self.assertEqual(missing.stdout.splitlines(), ["True", "False", "False"])
        (packages / "regex.py").write_text("", encoding="ascii")
        available = self.run_child(command)
        self.assertEqual(available.returncode, 0, available.stderr)
        self.assertEqual(available.stdout.splitlines(), ["True", "True", "True"])

    def test_headless_bases_install_targets_state_and_keeps_the_bundle_unchanged(self):
        helper = SCRIPTS / "bases-runtime.ps1"
        log = self.fixture / "bases-uv.txt"
        uv = self.fixture / "uv.ps1"
        uv.write_text(
            """Set-Content -LiteralPath (Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'bases-uv.txt') -Value $args
$global:LASTEXITCODE = 0
""",
            encoding="ascii",
        )
        launcher = self.fixture / "bases-fixture.ps1"
        launcher.write_text(
            """param([string]$Root, [string]$Helper)
. $Helper
function Get-Command {
    return @{Source = (Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'uv.ps1')}
}
function Test-BasesRuntime {
    param([string]$Python, [string]$DependencyPath)
    return Test-Path -LiteralPath (Join-Path $env:VOICE_HARNESS_MONITOR_FIXTURE 'bases-uv.txt')
}
Initialize-BasesRuntime -Root $Root -Python 'fixture-python.exe'
""",
            encoding="ascii",
        )
        completed = self.run_child([ENGINE, "-NoProfile", "-ExecutionPolicy", "Bypass",
                                    "-File", str(launcher), str(self.root), str(helper)])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        target = self.root / "var" / "bases-runtime"
        self.assertEqual(completed.stdout.strip(), str(target))
        self.assertEqual(log.read_text().splitlines(), [
            "pip", "install", "--target", str(target), "--python", "fixture-python.exe",
            "--only-binary", ":all:", "PyYAML>=6,<7", "regex>=2024.11.6",
        ])
