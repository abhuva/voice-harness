"""Convert a matching Nextcloud file on Office PC over the operator's SSH connection."""

from base64 import b64encode
from dataclasses import dataclass
from hashlib import sha256
import json
import ntpath
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic

from .contracts import VoiceError
from .ocr_convert import FILE_TYPES, FORMATS, MODEL, REVISION, OCRInterrupted
from .private_storage import protect_directory


HEADER_LIMIT = 8192
EXPORT_LIMIT = 256 * 1024**2
BLOCK_SIZE = 256 * 1024
OFFICE_COMMAND = """
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$python = Join-Path $env:LOCALAPPDATA 'DoclingV2/venv/Scripts/python.exe'
$worker = Join-Path $env:LOCALAPPDATA 'VoiceHarness/ocr-office/src'
& $python -I -B -c 'import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_module(sys.argv.pop(1), run_name=sys.argv.pop(1))' $worker voice_harness.office_ocr __main__
exit $LASTEXITCODE
"""


def _header(stream):
    line = stream.readline(HEADER_LIMIT + 1)
    if not line.endswith(b"\n") or len(line) > HEADER_LIMIT:
        raise ValueError("Invalid OCR header.")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("Invalid OCR message.")
    return value


def _send(stream, message):
    wire = json.dumps(message).encode("ascii") + b"\n"
    if len(wire) > HEADER_LIMIT:
        raise ValueError("OCR message is too long.")
    stream.write(wire)
    stream.flush()


def _source_hash(source, stop, copy=None):
    digest = sha256()
    with source.open("rb") as file:
        while block := file.read(BLOCK_SIZE):
            if stop.is_set():
                raise OCRInterrupted
            digest.update(block)
            if copy is not None:
                copy.write(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class OfficeOCR:
    host: str
    root: Path

    @classmethod
    def load(cls, config):
        try:
            try:
                body = config.read_text(encoding="utf-8-sig")
            except FileNotFoundError:
                return None
            data = json.loads(body)
            host, root = data["ssh_host"], Path(data["nextcloud_root"])
            if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,253}", host):
                raise ValueError
            if not root.is_absolute() or not root.is_dir():
                raise ValueError
            return cls(host, root.resolve(strict=True))
        except (OSError, KeyError, TypeError, ValueError):
            raise VoiceError("Check the Office PC SSH host and Nextcloud folder in var/ocr-office.json.") from None

    def relative(self, source):
        try:
            return source.resolve(strict=True).relative_to(self.root).as_posix()
        except (OSError, ValueError):
            raise VoiceError("Choose a PDF or image inside the shared Nextcloud folder.") from None

    def convert(self, source, output, stop, progress):
        relative = self.relative(source)
        deadline = monotonic() + 16 * 60
        progress("Checking the selected Nextcloud file…", None)
        digest = _source_hash(source, stop)
        ident = output.name
        request = {"job": ident, "path": relative, "sha256": digest, "model": MODEL, "revision": REVISION}
        command = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=5",
                   "-oServerAliveInterval=5", "-oServerAliveCountMax=3", "-oClearAllForwardings=yes",
                   "-oForwardAgent=no", self.host, "powershell.exe", "-NoProfile", "-NonInteractive",
                   "-EncodedCommand", b64encode(OFFICE_COMMAND.encode("utf-16-le")).decode("ascii")]
        if stop.is_set():
            raise OCRInterrupted
        progress("Connecting to Office PC…", None)
        try:
            child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            raise VoiceError("Could not start SSH for Office PC OCR.") from None
        outcome = Queue(maxsize=1)

        def receive():
            try:
                outcome.put(_receive(child.stdout, ident, output, stop, progress))
            except (OSError, ValueError, RecursionError):
                outcome.put(VoiceError("The Office PC OCR connection closed before the exports arrived."))
            except Exception as exc:
                outcome.put(exc)

        with child:
            reader = Thread(target=receive, name="office-ocr-results", daemon=True)
            try:
                _send(child.stdin, request)
                reader.start()
                while not stop.is_set():
                    if monotonic() >= deadline:
                        raise VoiceError("Office PC OCR timed out.")
                    try:
                        result = outcome.get(timeout=.15)
                    except Empty:
                        continue
                    if isinstance(result, Exception):
                        raise result
                    return result
                raise OCRInterrupted
            except BrokenPipeError:
                raise VoiceError("Could not connect to the Office PC OCR worker using SSH.") from None
            finally:
                try:
                    child.stdin.close()
                finally:
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                    if reader.ident is not None:
                        reader.join()


def _receive(stream, ident, output, stop, progress):
    while True:
        message = _header(stream)
        if message.get("job") != ident:
            raise ValueError("Unexpected Office PC OCR job.")
        kind = message.get("type")
        pages = message.get("pages")
        if pages is not None and (type(pages) is not int or pages < 0):
            raise ValueError("Invalid OCR page count.")
        if kind in {"progress", "error"}:
            text = message.get("message")
            if not isinstance(text, str) or not text.isprintable() or not 0 < len(text) <= 512:
                raise ValueError("Invalid OCR status.")
            if kind == "error":
                raise VoiceError(text)
            progress(text, pages)
            continue
        sizes, partial = message.get("sizes"), message.get("partial")
        if (kind != "result" or message.get("model") != MODEL or message.get("revision") != REVISION
                or not isinstance(sizes, list) or len(sizes) != len(FORMATS)
                or any(type(size) is not int or size < 0 for size in sizes) or sum(sizes) > EXPORT_LIMIT
                or type(partial) is not bool):
            raise ValueError("Invalid Office PC OCR result.")
        progress("Receiving exports from Office PC…", pages)
        for extension, remaining in zip(FORMATS, sizes, strict=True):
            with (output / f"result.{extension}").open("xb") as file:
                while remaining:
                    if stop.is_set():
                        raise OCRInterrupted
                    block = stream.read(min(BLOCK_SIZE, remaining))
                    if not block:
                        raise ValueError("Incomplete Office PC OCR export.")
                    file.write(block)
                    remaining -= len(block)
        return partial, pages


def _shared_source(root, relative):
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError("Invalid shared file path.")
    parts = relative.split("/")
    if any(part in {"", ".", ".."} or ntpath.isreserved(part) for part in parts):
        raise ValueError("Invalid shared file path.")
    try:
        source = root.joinpath(*parts).resolve(strict=True)
    except FileNotFoundError:
        raise VoiceError("The file has not synced to Office PC. Wait for Nextcloud and try again.") from None
    if not source.is_relative_to(root) or not source.is_file() or source.suffix.lower() not in FILE_TYPES:
        raise VoiceError("Office PC could not open this file inside its shared Nextcloud folder.")
    return source


def _convert_shared(request, root, stream, stop, convert):
    ident = request["job"]

    def report(kind, **fields):
        _send(stream, {"job": ident, "type": kind, **fields})

    if (request.get("model") != MODEL or request.get("revision") != REVISION
            or not re.fullmatch(r"[a-f0-9]{64}", request.get("sha256", ""))):
        raise ValueError("Invalid Office PC OCR request.")
    report("progress", message="Checking the synced file on Office PC…")
    source = _shared_source(root, request.get("path"))
    with TemporaryDirectory(prefix="voice-harness-office-ocr-") as directory:
        output = Path(directory)
        protect_directory(output)
        document = output / ("input" + source.suffix)
        with document.open("xb") as staging:
            digest = _source_hash(source, stop, staging)
        if digest != request["sha256"]:
            raise VoiceError("Office PC has a different version of this file. Wait for Nextcloud and try again.")
        partial, pages = convert(document, output, stop,
                                 lambda message, count: report("progress", message=message, pages=count))
        exports = tuple(output / f"result.{extension}" for extension in FORMATS)
        sizes = [file.stat().st_size for file in exports]
        if sum(sizes) > EXPORT_LIMIT:
            raise VoiceError("Office PC OCR produced more than 256 MiB of exports. Try a shorter document.")
        report("result", model=MODEL, revision=REVISION, partial=partial, pages=pages, sizes=sizes)
        for path in exports:
            with path.open("rb") as file:
                while block := file.read(BLOCK_SIZE):
                    if stop.is_set():
                        raise OCRInterrupted
                    stream.write(block)
        stream.flush()


def main():
    from .workspace_ocr import run_conversion

    incoming, outgoing = sys.stdin.buffer, sys.stdout.buffer
    try:
        request = _header(incoming)
        ident = request.get("job")
        if not isinstance(ident, str) or not re.fullmatch(r"[a-f0-9]{32}", ident):
            return 1
    except (OSError, ValueError, RecursionError):
        return 1
    stop = Event()

    def cancel_on_disconnect():
        try:
            os.read(incoming.fileno(), 1)
        finally:
            stop.set()

    Thread(target=cancel_on_disconnect, name="office-ocr-disconnect", daemon=True).start()
    try:
        config = Path(os.environ["LOCALAPPDATA"]) / "VoiceHarness" / "ocr-office" / "root.txt"
        root = Path(config.read_text(encoding="utf-8-sig").strip())
        if not root.is_absolute() or not root.is_dir():
            raise VoiceError("Office PC needs an approved Nextcloud folder for OCR.")
        _convert_shared(request, root.resolve(strict=True), outgoing, stop, run_conversion)
        return 0
    except (OCRInterrupted, BrokenPipeError):
        return 1
    except VoiceError as exc:
        error = str(exc)
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        error = "Office PC could not read the shared file or finish its OCR exports."
    _send(outgoing, {"job": ident, "type": "error", "message": error})
    return 1


if __name__ == "__main__":
    sys.exit(main())
