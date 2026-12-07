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
Set-Content -LiteralPath $marker -Value @($Root, [string][bool]$IfNeeded)
throw 'Fixture stops before launching a graphical window.'
""",
            encoding="ascii",
        )

    def run_child(self, arguments):
        return subprocess.run(arguments, cwd=self.fixture, capture_output=True, text=True, timeout=15,
                              env={**os.environ, "VOICE_HARNESS_MONITOR_FIXTURE": str(self.fixture)},
                              creationflags=subprocess.CREATE_NO_WINDOW)

    def launch_to_fixture_setup(self, code, runtime_root, *arguments):
        completed = self.run_child([ENGINE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                                    str(code / "scripts" / "start.ps1"), "-Monitor", *map(str, arguments)])
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("Preparing Voice Harness Monitor", completed.stdout)
        self.assertIn("Fixture stops before launching a graphical window.", completed.stderr)
        recorded = (self.fixture / "setup.txt").read_text().splitlines()
        self.assertEqual(recorded, [str(runtime_root), "True"])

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
        self.launch_to_fixture_setup(worktree, self.root)
        (worktree / "var" / "monitor-runtime").mkdir(parents=True)
        self.launch_to_fixture_setup(worktree, worktree)
