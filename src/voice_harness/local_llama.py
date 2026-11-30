"""Own an on-demand loopback llama.cpp process and coordinate local GPU loads."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import os
import re
import socket
import subprocess
from time import monotonic
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .admission import available_memory
from .contracts import ModelCleanupError, VoiceError
from .gpu_identity import DISABLE_VULKAN_LAYERS
from .windows_process import launch_in_job, windows_owns_listener

MIB = 1024 ** 2
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VOICE_GPU_RESERVE_MIB = 1536


def runtime_home():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "VoiceHarness"


@contextmanager
def gpu_slot(path=None):
    """Serialize accelerated completion and review for workers under the same account."""
    path = runtime_home() / "inference-gpu.lock" if path is None else path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        lease = path.open("a+b")
    except OSError:
        raise VoiceError("Could not open the shared GPU reservation.") from None
    # Closing the handle also releases the OS lock after an interruption.
    with lease:
        lease.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise VoiceError("The node GPU is reserved by another completion or Pi review.") from None
        yield


def gpu_in_use():
    path = runtime_home() / "inference-gpu.lock"
    if not path.is_file():
        return False
    try:
        with gpu_slot(path):
            return False
    except VoiceError:
        return True


@dataclass(frozen=True)
class LlamaProfile:
    model: Path
    runner: Path
    alias: str
    backend: str
    context: int
    ram_mib: int
    vram_mib: int
    flags: tuple[str, ...] = ()
    gpu_reserve_mib: int = VOICE_GPU_RESERVE_MIB
    allow_unknown_vram: bool = False
    zero_thinking_budget: bool = True

    @property
    def installed(self):
        return self.model.is_file() and self.runner.is_file()

    def environment(self):
        if self.backend == "vulkan":
            return {**os.environ, "VK_LOADER_LAYERS_DISABLE": DISABLE_VULKAN_LAYERS}
        return None

    def gpu_capacity(self):
        prefix = {"cuda": "CUDA", "vulkan": "Vulkan"}[self.backend]
        configured = self.flags[self.flags.index("--device") + 1] if "--device" in self.flags else None
        try:
            result = subprocess.run([str(self.runner), "--list-devices"], cwd=self.runner.parent, env=self.environment(),
                                    capture_output=True, timeout=5, check=True, creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            return configured, None
        pattern = rb"^[ \t]*(" + prefix.encode() + rb"[0-9]+):[^\r\n]*\([0-9]+ MiB, ([0-9]+) MiB free\)[ \t]*\r?$"
        readings = {name.decode(): int(free) * MIB for name, free in re.findall(pattern, result.stdout + b"\n" + result.stderr,
                                                                              flags=re.MULTILINE)}
        if configured is None and len(readings) == 1:
            configured = next(iter(readings))
        return configured, readings.get(configured)

    def require_capacity(self, *, extra_vram=0):
        ram = available_memory()
        if ram is None or ram < (self.ram_mib + 512) * MIB:
            raise VoiceError(f"The node needs {self.ram_mib + 512} MiB free RAM for this model.")
        if not self.vram_mib:
            return None
        device, vram = self.gpu_capacity()
        if vram is None and not self.allow_unknown_vram:
            label = device or self.backend
            raise VoiceError(f"Could not match {label} to a GPU with a VRAM reading. Check the model’s device setting.")
        minimum = self.vram_mib + self.gpu_reserve_mib + (extra_vram + MIB - 1) // MIB
        if vram is not None and vram < minimum * MIB:
            raise VoiceError(f"{device} needs {minimum} MiB free VRAM, including voice reserve.")
        return device


def bonsai_profile(root):
    from .review_contract import CONTEXT, MODEL_FILE, MODEL_ID

    return LlamaProfile(root / MODEL_FILE, root / "runtime/llama-server.exe", MODEL_ID, "cuda", CONTEXT,
                        4096, 9600,
                        ("-fa", "on", "-t", "4", "--temp", "1.0", "--top-p", "0.95", "--top-k", "20",
                         "--min-p", "0", "--spec-type", "draft-mtp", "--spec-draft-n-min", "0",
                         "--spec-draft-n-max", "1", "--spec-draft-p-min", "0.1"))


@contextmanager
def process_group():
    """Windows closes owned children if the worker itself is interrupted."""
    if os.name != "nt":
        children = []

        def launch(command, **options):
            child = subprocess.Popen(command, **options)
            children.append(child.pid)
            return child

        yield launch, lambda: tuple(children)
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes, create.restype = [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE
    configure = kernel.SetInformationJobObject
    configure.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    query = kernel.QueryInformationJobObject
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    query.restype = wintypes.BOOL
    group = create(None, None)
    if not group:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, with LimitFlags at byte 16.
        limits = (ctypes.c_uint64 * (18 if ctypes.sizeof(ctypes.c_void_p) == 8 else 14))()
        ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000  # KILL_ON_JOB_CLOSE
        size = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112
        if not configure(group, 9, ctypes.byref(limits), size):
            raise ctypes.WinError(ctypes.get_last_error())

        def members():
            class ProcessIds(ctypes.Structure):
                _fields_ = [("assigned", wintypes.DWORD), ("count", wintypes.DWORD),
                            ("ids", ctypes.c_size_t * 64)]

            listing = ProcessIds()
            if query(group, 3, ctypes.byref(listing), ctypes.sizeof(listing), None):
                return tuple(listing.ids[:listing.count])
            return ()

        yield lambda command, **options: launch_in_job(group, command, **options), members
    finally:
        if not close(group):
            raise ModelCleanupError("Could not release the local model process group.")


@contextmanager
def child_process(command, launch, **options):
    child = launch(command, **options)
    try:
        yield child
    finally:
        try:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ModelCleanupError("Could not stop the local model process.") from exc
        finally:
            if os.name == "nt":
                child.close()


def owns_listener(port, pids):
    if not pids:
        return False
    if os.name == "nt":
        return windows_owns_listener(port, pids)
    try:
        sockets = set()
        for pid in pids:
            for descriptor in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    sockets.add(os.readlink(descriptor))
                except FileNotFoundError:
                    continue
        with Path("/proc/net/tcp").open(encoding="ascii") as table:
            next(table)
            addresses = {f"{address}:{port:04X}" for address in ("0100007F", "00000000")}
            listeners = {f"socket:[{fields[9]}]" for line in table if (fields := line.split())[1] in addresses
                         and fields[3] == "0A"}
        return bool(listeners) and listeners.issubset(sockets)
    except OSError:
        return False



@contextmanager
def open_model(profile, stop, *, timeout=55, resident=None, extra_vram=0):
    """Yield the healthy local server origin, or None when cancelled during startup."""
    if stop.is_set():
        yield None
        return
    if not profile.installed:
        raise VoiceError("The selected model or its local runner is missing.")
    device = profile.require_capacity(extra_vram=extra_vram)
    flags = profile.flags if not device or "--device" in profile.flags else (*profile.flags, "--device", device)

    def command(port):
        return [str(profile.runner), "-m", str(profile.model), "--alias", profile.alias, "--host", "127.0.0.1",
                "--port", str(port), "--jinja", "-ngl", "0" if profile.backend == "cpu" else "99",
                "-c", str(profile.context), "-np", "1", *flags]

    with open_loopback(command, stop, timeout=timeout, label="llama.cpp", env=profile.environment(),
                       cwd=profile.runner.parent, resident=resident) as base:
        yield base


@contextmanager
def open_loopback(command, stop, *, timeout, label, env=None, cwd=None, resident=None):
    deadline = monotonic() + timeout
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))
    with process_group() as (launch, members), child_process(command(port), launch, stdin=subprocess.DEVNULL,
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                env=env, cwd=cwd) as child:
        while not stop.is_set():
            if child.poll() is not None:
                raise VoiceError(f"{label} exited during model loading (exit {child.returncode}).")
            if monotonic() >= deadline:
                raise VoiceError("Timed out loading the selected model.")
            if not owns_listener(port, members()):
                stop.wait(0.05)
                continue
            try:
                with opener.open(base + "/health", timeout=0.8) as response:
                    if response.status == 200 and owns_listener(port, members()):
                        break
            except (URLError, OSError):
                stop.wait(0.2)
        if stop.is_set():
            yield None
        else:
            if resident is not None:
                resident(members())
            try:
                yield base
            finally:
                if resident is not None:
                    resident(())
