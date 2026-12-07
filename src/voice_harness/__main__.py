"""Compose the headless Windows host or open its Monitor workspace."""

import argparse
from ipaddress import IPv4Address
from pathlib import Path
import signal
from sqlite3 import Error as StateError
import sys
from time import sleep
from urllib.parse import urlsplit

from PyQt6.QtCore import QCoreApplication, QLockFile, QProcess, QProcessEnvironment, QTimer

from .application import Application
from .bases_index import BasesRunner
from .bases_store import BasesStore
from .contracts import VoiceError
from .harness import Harness
from .monitor_ipc import MonitorServer
from .monitor_service import MonitorService
from .settings import Settings
from .state import State
from .task_runner import TaskRunner
from .task_store import TaskStore
from .task_workers import CodexTaskWorker, TaskWorkers


def headless_loop(app, application, origin, runners):
    print("Voice Harness is running without desktop windows.", flush=True)
    if origin is not None:
        print(f"Phone gateway: {origin}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    timer = QTimer(interval=100)

    def finish_when_stopped():
        if application.closing:
            for runner in runners:
                runner.close()
            if application.stopped and all(runner.stopped for runner in runners):
                app.quit()

    timer.timeout.connect(finish_when_stopped)
    timer.start()
    previous = signal.signal(signal.SIGINT, lambda *_args: application.close())
    try:
        return app.exec()
    finally:
        signal.signal(signal.SIGINT, previous)
        timer.stop()


def launch_monitor(root, assets):
    process = QProcess()
    python = Path(sys.executable)
    windowed = python.with_name("pythonw.exe")
    isolated = root / "var" / "monitor-runtime" / "Scripts" / "pythonw.exe"
    if sys.platform == "win32":
        if isolated.is_file():
            python = isolated
        elif windowed.is_file():
            python = windowed
    process.setProgram(str(python))
    source = str(Path(__file__).resolve().parents[1])
    process.setArguments(["-c", "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                          "runpy.run_module('voice_harness.workspace_app', run_name='__main__')",
                          source, "--root", str(root), "--assets", str(assets)])
    environment = QProcessEnvironment.systemEnvironment()
    environment.remove("VOICE_HARNESS_TAILNET_TOKEN")
    process.setProcessEnvironment(environment)
    started, _ = process.startDetached()
    return started


def main():
    parser = argparse.ArgumentParser(description="Open Monitor or run the headless Voice Harness host.")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Directory for .env and local state")
    parser.add_argument("--assets", type=Path, help="Directory containing voice/ and pocket-tts/")
    parser.add_argument("--phone", action="store_true", help="Enable the private phone server")
    parser.add_argument("--headless", action="store_true", help="Run the host without desktop widgets")
    parser.add_argument("--phone-port", type=int, default=8768, help="Phone server loopback port")
    parser.add_argument("--phone-origin", help="Private HTTPS origin exposed by Tailscale Serve")
    parser.add_argument("--phone-ice-address", type=IPv4Address, help="IPv4 address offered for WebRTC")
    args = parser.parse_args()
    if not 1 <= args.phone_port <= 65535:
        parser.error("--phone-port must be between 1 and 65535")
    origin = f"http://127.0.0.1:{args.phone_port}"
    if args.phone_origin:
        try:
            url = urlsplit(args.phone_origin)
            if (url.scheme != "https" or not url.hostname or url.username is not None
                    or url.path not in ("", "/") or url.query or url.fragment):
                raise ValueError
            port = url.port
            host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
            origin = f"https://{host}" + (f":{port}" if port not in (None, 443) else "")
        except ValueError:
            parser.error("--phone-origin must be an HTTPS origin, such as https://laptop.example.ts.net")
    root = args.root.resolve()
    settings = Settings(root, (args.assets or root / "var").resolve())
    app = QCoreApplication([sys.argv[0]])
    if not (args.headless or args.phone):
        return 0 if launch_monitor(root, settings.assets) else 1

    application = None
    phone = None
    monitor = None
    runners = []
    try:
        settings.local.mkdir(parents=True, exist_ok=True)
        settings.history_guard.parent.mkdir(parents=True, exist_ok=True)
        with_locks = [QLockFile(str(settings.local / "app.lock")),
                      QLockFile(str(settings.history_guard.with_name("listener.lock")))]
        for lock in with_locks:
            lock.setStaleLockTime(0)
            if not lock.tryLock():
                raise VoiceError("Voice Harness is already using this state or speech bundle.")
        application = Application(settings, Harness(State(settings.local)))
        if args.phone:
            try:
                from .phone_server import PhoneServer
            except ImportError:
                raise VoiceError("Install the optional phone runtime with scripts/setup-phone.ps1.") from None
            address = str(args.phone_ice_address) if args.phone_ice_address else None
            phone = PhoneServer(args.phone_port, origin, address, application.start_call, application.stop,
                                sessions=application.phone_sessions, application=application)
            application.attach_phone(phone.gateway)
            phone.start()
        monitor = MonitorServer(root, MonitorService(application, origin if phone else None, headless=True))
        workers = TaskWorkers(application.harness, application.completion, CodexTaskWorker(root), application.placement)
        tasks = TaskRunner(TaskStore(settings.local / "tasks"), application.harness, workers)
        runners.extend((tasks, BasesRunner(BasesStore(settings.local), application.harness)))
        for runner in runners:
            runner.start()
        return headless_loop(app, application, origin if phone else None, runners)
    except (OSError, StateError, VoiceError) as exc:
        error = str(exc) if isinstance(exc, VoiceError) else "Could not open the local voice state or bundle."
        print(error, file=sys.stderr)
        return 1
    finally:
        if monitor is not None:
            monitor.close()
        if application is not None:
            application.close()
        for runner in runners:
            runner.close()
        if phone is not None:
            phone.close()
        if application is not None:
            while not application.stopped or any(not runner.stopped for runner in runners):
                sleep(0.05)
            application.release_models()


if __name__ == "__main__":
    sys.exit(main())
