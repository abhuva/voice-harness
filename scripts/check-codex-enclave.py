"""Verify the Codex service contract inside a disposable Eclipse Enclave session."""

import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from uuid import uuid4


SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "src"))

from voice_harness.codex_rpc import CodexRpc
from voice_harness.codex_service import CodexServer
from voice_harness.codex_worktrees import plan, prepare


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(command, *, cwd, env, timeout=15):
    result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{Path(command[0]).name} exited with {result.returncode}: {result.stderr[-3000:]}")
    return result.stdout.strip()


@contextmanager
def sandbox(enclave, worktree, env):
    import pty

    name = f"voice-harness-pilot-{uuid4().hex[:12]}"
    docker = ["docker", "--host", "unix:///var/run/docker.sock"]
    cli = [enclave, "--backend", "docker"]

    def containers():
        return run([*docker, "ps", "-aq", "--no-trunc", "--filter", f"label=enclave.session={name}"],
                   cwd=worktree, env=env).splitlines()

    log = bytearray()
    exited = Event()
    master, terminal = pty.openpty()

    def drain():
        try:
            while output := os.read(master, 8192):
                log.extend(output)
                del log[:-5000]
        except OSError:
            pass
        finally:
            exited.set()

    print("Starting the disposable Enclave sandbox…", flush=True)
    try:
        launcher = subprocess.Popen(
            [*cli, "shell", "--tool", "codex", "--features", "none", "--ephemeral", "--no-api-key",
             "--host-config", "none", "--worktree-metadata", "readonly", "--name", name,
             "--", "-c", "exec sleep infinity"],
            cwd=worktree, env=env, stdin=terminal, stdout=terminal, stderr=terminal, start_new_session=True,
        )
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(terminal)
    reader = Thread(target=drain, daemon=True)
    reader.start()
    try:
        deadline = monotonic() + 600
        while monotonic() < deadline and launcher.poll() is None:
            sessions = containers()
            if sessions:
                require(len(sessions) == 1 and re.fullmatch(r"[a-f0-9]{64}", sessions[0]),
                        "Could not identify the pilot container.")
                container = sessions[0]
                ready = run([*docker, "inspect", "--format", "{{.State.Running}}", container],
                            cwd=worktree, env=env)
                if ready == "true":
                    yield [*docker, "exec", "-i", "--user", "agent", "--workdir", str(worktree), container]
                    return
            exited.wait(.5)
        reader.join(.5)
        raise RuntimeError(f"Enclave did not start the pilot container.\n{log.decode(errors='replace')}")
    finally:
        try:
            sessions = containers()
            if sessions:
                require(len(sessions) == 1 and re.fullmatch(r"[a-f0-9]{64}", sessions[0]),
                        "Could not identify the pilot container to stop.")
                run([*cli, "stop", sessions[0]], cwd=worktree, env=env, timeout=35)
                require(not containers(), "The pilot container is still present after Stop.")
        finally:
            if launcher.poll() is None:
                launcher.terminate()
                try:
                    launcher.wait(5)
                except subprocess.TimeoutExpired:
                    launcher.kill()
                    launcher.wait(5)
            reader.join(2)
            os.close(master)


@contextmanager
def service(control, command):
    control.mkdir(exist_ok=True)
    with CodexServer(("127.0.0.1", 0), control, command) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()

        @contextmanager
        def request(method, path, body=None):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=8)
            try:
                connection.request(method, "/v1" + path, json.dumps(body) if body is not None else None,
                                   {"Authorization": f"Bearer {server.key}", "Content-Type": "application/json"})
                with connection.getresponse() as response:
                    require(response.status in (200, 202), f"{method} returned HTTP {response.status}.")
                    yield response
            finally:
                connection.close()

        try:
            yield server, request
        finally:
            server.shutdown()
            thread.join(2)


def put(request, path, data):
    with request("PUT", path, data) as response:
        return json.load(response)


def wait_for(stream, predicate):
    deadline = monotonic() + 16
    while monotonic() < deadline and (line := stream.readline()):
        if line.strip() and predicate(state := json.loads(line)):
            return state
    raise RuntimeError("The pilot session did not reach the expected stage.")


def check_boundary(command, source, sibling, secret, env):
    # This command reads mount flags and tests only the synthetic fixtures.
    code = """
import os, socket, subprocess, sys
from pathlib import Path
for target in sys.argv[1:]:
    assert not Path(target).exists(), 'A host-only fixture is visible'
for flag in ('--absolute-git-dir', '--git-common-dir'):
    path = subprocess.check_output(['git', 'rev-parse', '--path-format=absolute', flag], text=True).strip()
    assert os.statvfs(path).f_flag & os.ST_RDONLY, 'Git metadata is writable'
ref = subprocess.run(['git', 'update-ref', 'refs/heads/pilot-denied', 'HEAD'], capture_output=True)
assert ref.returncode != 0, 'Git accepted a ref update from the sandbox'
assert os.geteuid() != 0, 'The App Server user is root'
socket.getaddrinfo('api.openai.com', 443)
try:
    socket.getaddrinfo('example.com', 443)
except socket.gaierror:
    pass
else:
    raise RuntimeError('The gateway resolved a domain outside the allowlist')
"""
    socket.getaddrinfo("example.com", 443)
    run([*command, "python3", "-c", code, str(source / "source-only.txt"), str(sibling / "shared.txt"),
         str(secret), "/var/run/docker.sock", "/mnt/c/Users"], cwd=source, env=env, timeout=25)


def check_windows_monitor(python, server, worktree):
    probe = SOURCE / "tests" / "fixtures" / "enclave_monitor_probe.py"
    windows_path = subprocess.check_output(["wslpath", "-w", str(probe)], text=True).strip()
    result = subprocess.run([str(python), windows_path], text=True, capture_output=True, timeout=55,
                            input=json.dumps({"port": server.server_port, "key": server.key, "worktree": str(worktree)}))
    require(result.returncode == 0, f"Embedded Windows Monitor test failed.\n{result.stderr[-3000:]}")
    print(result.stdout.strip(), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enclave", default="enclave", help="Enclave executable with read-only worktree metadata support")
    parser.add_argument("--windows-python", type=Path, help="WSL path to the Windows Monitor Python interpreter")
    args = parser.parse_args()
    require(sys.platform.startswith("linux") and os.geteuid() != 0, "Use a non-root account in a disposable Linux/WSL distro.")
    with TemporaryDirectory(prefix="voice-harness-enclave-", dir="/tmp") as directory:
        root = Path(directory)
        env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG") if key in os.environ}
        for kind in ("CACHE", "CONFIG", "DATA", "STATE"):
            env[f"XDG_{kind}_HOME"] = str(root / kind.lower())
        env["DOCKER_HOST"] = "unix:///var/run/docker.sock"
        env["BUILDKIT_PROGRESS"] = "plain"
        source = root / "source"
        worktree, sibling = root / "task", root / "sibling"
        source.mkdir()
        (source / "shared.txt").write_text("Base text\n", encoding="utf-8")
        shutil.copyfile(SOURCE / "tests" / "fixtures" / "codex_app_server.py", source / "fixture.py")
        git = ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        for arguments in (["init", "-q"], ["config", "user.name", "Enclave Pilot"],
                          ["config", "user.email", "pilot@example.test"],
                          ["add", "."], ["commit", "-qm", "Synthetic pilot base"]):
            run([*git, *arguments], cwd=source, env=env)
        for path, branch in ((worktree, "pilot-task"), (sibling, "pilot-sibling")):
            prepare(str(path), branch, plan(str(source)))
        (source / "source-only.txt").write_text("Synthetic source file", encoding="utf-8")
        secret = root / "synthetic-credential.marker"
        secret.write_text("Synthetic credential marker", encoding="utf-8")

        with sandbox(args.enclave, worktree, env) as command:
            check_boundary(command, source, sibling, secret, env)
            print("Worktree, Git metadata, host files, and network checks passed.", flush=True)

            rpc = CodexRpc([*command, "codex"], worktree, lambda *_: None, lambda _: None)
            try:
                rpc.initialize()
                account = rpc.call("account/read", {"refreshToken": False})
                require(not account.get("account"), "The pilot App Server must start signed out.")
            finally:
                rpc.close()
            print("Native Linux Codex App Server completed its JSONL handshake.", flush=True)

            endpoint = "/sessions"
            ident = uuid4().hex
            path = f"{endpoint}/{ident}"
            start = {"id": ident, "root": str(worktree), "model": "fixture",
                     "effort": "low", "access": "restricted", "name": "Enclave pilot"}
            fixture = [*command, "python3", str(worktree / "fixture.py")]
            with service(root / "control", fixture) as (server, request):
                put(request, endpoint, start)
                pending = uuid4().hex
                put(request, path + "/send", {"id": pending, "text": "Interrupt this fixture"})
                with request("GET", path + "/events") as events:
                    approval = wait_for(events, lambda state: state["approvals"])["approvals"][0]
                with request("GET", path + "/events") as events:
                    reattached = wait_for(events, lambda state: state["approvals"])
                    require(reattached["approvals"][0]["id"] == approval["id"], "Reconnect lost the pending approval.")
                    put(request, path + "/stop", {"id": pending})
                    stopped = wait_for(events, lambda state: not state["session"]["active"])
                    require(stopped["turns"][-1]["status"] == "interrupted", "Stop did not interrupt the turn.")
                put(request, path + "/send", {"id": uuid4().hex, "text": "Edit shared fixture: Enclave wrote this"})
                with request("GET", path + "/events") as events:
                    approval = wait_for(events, lambda state: state["approvals"])["approvals"][0]
                    put(request, path + "/approve", {"id": approval["id"], "decision": "accept"})
                    completed = wait_for(events, lambda state: not state["session"]["active"])
                    require(completed["turns"][-1]["status"] == "completed", "The approved turn did not complete.")
                if args.windows_python:
                    check_windows_monitor(args.windows_python, server, worktree)

            with service(root / "control", fixture) as (_, request):
                with request("GET", path + "/events") as events:
                    restored = wait_for(events, lambda state: state["turns"])
                    require([turn["status"] for turn in restored["turns"]] == ["interrupted", "completed"],
                            "Service restart did not recover both turns.")
            require((worktree / "shared.txt").read_text(encoding="utf-8") == "Enclave wrote this\n",
                    "The sandbox could not write its worktree.")
            for other in (source, sibling):
                require((other / "shared.txt").read_text(encoding="utf-8") == "Base text\n",
                        "A sibling checkout was modified.")
            print("Codex service start, reconnect, Stop, approval, and restart checks passed.", flush=True)


if __name__ == "__main__":
    main()
