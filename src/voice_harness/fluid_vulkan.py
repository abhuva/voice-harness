"""Windows Fluid Speech Pro worker using the pinned parakeet.cpp Vulkan server."""

from io import BytesIO
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from threading import Event, Thread
from time import monotonic, sleep
import wave

import numpy as np
import requests

from .contracts import VoiceError
from .gpu_identity import DISABLE_VULKAN_LAYERS
from .hardware import available_nvidia_vram


FLUID_VULKAN_DIRECTORY = "fluid-vulkan/v0.6.1"
MODEL = "fluid-speech-pro-q8_0.gguf"
MODEL_BYTES = 940_663_968
# The GTX 1050 Ti fixture peaked near 975 MiB of host RSS during cold loading.
COLD_HOST_BYTES = 1152 * 1024 ** 2
COLD_VRAM_BYTES = 1250 * 1024 ** 2
DEVICE = "Vulkan0"


def fluid_adapter(device):
    match = re.fullmatch(r"Vulkan([0-9]+)", device, re.ASCII)
    if match:
        try:
            probe = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("gpu_identity.py"))],
                                   env={**os.environ, "VK_LOADER_LAYERS_DISABLE": DISABLE_VULKAN_LAYERS},
                                   capture_output=True, check=True, timeout=5,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            index, vendor, uuid = json.loads(probe.stdout)[int(match[1])]
            if vendor == 0x10DE:
                return index, "GPU-" + uuid
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    raise VoiceError(f"Could not match Fluid Speech Pro {device} to an NVIDIA adapter. Select CPU in SST.")


class FluidVulkan:
    def __init__(self, directory, threads, process_started, *, device=DEVICE, adapter=None):
        self.directory = directory
        self.threads = threads
        self.process_started = process_started
        self.device = device
        self.adapter = adapter
        self.process = None
        self.client = None
        self.reader = None
        self.loaded = False

    @property
    def process_id(self):
        return self.process.pid if self.process is not None else None

    @property
    def ready(self):
        return self.loaded and self.process is not None and self.process.poll() is None

    def prepare(self, stop):
        executable = self.directory / "parakeet-server.exe"
        model = self.directory / MODEL
        if not executable.is_file() or not model.is_file() or model.stat().st_size != MODEL_BYTES:
            raise VoiceError("Install Fluid Speech Pro Vulkan with scripts/setup-fluid-vulkan.ps1, or select CPU in SST.")
        if stop.is_set():
            return
        adapter = fluid_adapter(self.device)
        if self.adapter is not None and adapter != self.adapter:
            raise VoiceError("The configured Fluid Speech Pro adapter changed. Restart the worker.")
        index, uuid = adapter
        free = available_nvidia_vram(gpu_uuid=uuid)
        if free is None or free < COLD_VRAM_BYTES:
            raise VoiceError(f"Fluid Speech Pro needs 1,250 MiB free VRAM on {self.device}. Select CPU in SST.")
        if stop.is_set():
            return

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA")
               if key in os.environ}
        env["PATH"] = os.pathsep.join((str(self.directory), str(Path(env.get("SystemRoot", "C:/Windows")) / "System32")))
        # Limit ggml to the measured adapter. It names the single visible device Vulkan0.
        env["GGML_VK_VISIBLE_DEVICES"] = str(index)
        env["PARAKEET_DEVICE"] = DEVICE
        env["VK_LOADER_LAYERS_DISABLE"] = DISABLE_VULKAN_LAYERS
        self.client = requests.Session()
        self.client.trust_env = False
        try:
            self.process = subprocess.Popen(
                [str(executable), "--model", str(model), "--host", "127.0.0.1", "--port", str(port),
                 "--threads", str(self.threads), "--concurrency", "1"],
                cwd=self.directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            raise VoiceError("Could not start Fluid Speech Pro Vulkan. Check the Windows runtime or select CPU in SST.") from None
        self.process_started(self.process.pid)

        device_confirmed = Event()
        listening = Event()

        def read_status(pipe):
            for line in pipe:
                if line.strip() == f"[parakeet] pk::Backend using device: {DEVICE}".encode("ascii"):
                    device_confirmed.set()
                if line.startswith(f"parakeet-server: listening on {self.url} ".encode("ascii")):
                    listening.set()

        self.reader = Thread(target=read_status, args=(self.process.stderr,), name="fluid-vulkan-status")
        self.reader.start()
        deadline = monotonic() + 45
        while not stop.is_set() and monotonic() < deadline:
            if self.process.poll() is not None or (listening.is_set() and not device_confirmed.is_set()):
                raise VoiceError(f"Fluid Speech Pro could not use {self.device}. Check the GPU or select CPU in SST.")
            if listening.is_set():
                try:
                    with self.client.get(self.url + "/health", timeout=0.3, allow_redirects=False) as response:
                        if response.status_code == 200:
                            break
                except requests.RequestException:
                    pass
            sleep(0.05)
        if stop.is_set():
            return
        if monotonic() >= deadline:
            raise VoiceError("Fluid Speech Pro Vulkan did not finish loading. Check the GPU or select CPU in SST.")
        for frames in (16_000, 48_000):
            if stop.is_set():
                return
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise VoiceError("Fluid Speech Pro Vulkan did not finish warming up. Check the GPU or select CPU in SST.")
            self._decode(np.zeros(frames, dtype=np.int16), timeout=min(15, remaining))
        self.loaded = True

    def transcribe(self, samples):
        return self._transcribe(samples, word_times=False)[0]

    def transcribe_timed(self, samples):
        """Return text and word end times in seconds from the start of the supplied PCM."""
        return self._transcribe(samples, word_times=True)

    def _transcribe(self, samples, *, word_times):
        if not len(samples):
            return "", ()
        if not self.ready:
            raise VoiceError("Fluid Speech Pro Vulkan stopped. Start the call again or select CPU in SST.")
        return self._decode(samples, word_times=word_times)

    def _decode(self, samples, *, timeout=15, word_times=False):
        pcm = np.asarray(samples, dtype=np.int16).reshape(-1)
        peak = float(np.abs(pcm.astype(np.float32)).max())
        if 0 < peak < 16_384:
            pcm = (pcm * min(16_384 / peak, 30)).astype(np.int16)
        audio = BytesIO()
        with wave.open(audio, "wb") as output:
            output.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
            output.writeframes(pcm.astype("<i2", copy=False).tobytes())
        fields = {"response_format": "verbose_json", "timestamp_granularities[]": "word"} if word_times else None
        try:
            with self.client.post(self.url + "/v1/audio/transcriptions", timeout=(1, timeout),
                                  files={"file": ("chunk.wav", audio.getvalue(), "audio/wav")},
                                  data=fields, allow_redirects=False) as response:
                if response.status_code != 200:
                    raise ValueError
                result = response.json()
                text = result["text"]
                if not isinstance(text, str):
                    raise ValueError
                words = result.get("words") if word_times else None
                return text.strip(), word_end_times(words, len(pcm) / 16000)
        except (requests.RequestException, ValueError, KeyError, TypeError):
            self.close()
            raise VoiceError("Fluid Speech Pro Vulkan could not decode audio. Start the call again or select CPU in SST.") from None

    def close(self):
        self.loaded = False
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait()
            if self.reader is not None:
                self.reader.join()
            self.process.stderr.close()
            self.process = self.reader = None
        if self.client is not None:
            self.client.close()
            self.client = None


def word_end_times(words, duration):
    if not isinstance(words, list):
        return ()
    ends = []
    for word in words:
        end = word.get("end") if isinstance(word, dict) else None
        # The model places words on an 80 ms encoder grid.
        if type(end) not in (int, float) or not (ends[-1] if ends else 0) <= end <= duration + 0.08:
            return ()
        ends.append(end)
    return tuple(ends)
