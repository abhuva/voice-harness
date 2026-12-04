"""Render one notebook page in a bounded child process."""

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic


_PNG_LIMIT = 6 * 1024 * 1024
_TEXT_LIMIT = 64 * 1024
_PAGE_LIMIT = 2000


@dataclass(frozen=True)
class RenderedPage:
    count: int
    image: bytes
    text: str


class RenderError(RuntimeError):
    pass


def render_page(data, index, check):
    from .private_storage import protect_directory

    check()
    with TemporaryDirectory(prefix="voice-harness-supernote-") as directory:
        work = Path(directory)
        protect_directory(work)
        (work / "source.note").write_bytes(data)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        deadline = monotonic() + 30
        with subprocess.Popen([sys.executable, "-s", __file__, directory, str(index)], creationflags=flags,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
            try:
                while True:
                    check()
                    if monotonic() >= deadline:
                        raise RenderError("Supernote page rendering timed out.")
                    try:
                        code = child.wait(timeout=.1)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.returncode is None:
                    child.kill()
                    child.wait()
        if code == 2:
            raise RenderError("Install the Supernote renderer by running scripts/setup-monitor.ps1.")
        if code != 0:
            raise RenderError("Could not render this Supernote page. The notebook may be incomplete or unsupported.")
        image = work / "page.png"
        result = work / "page.json"
        if image.stat().st_size > _PNG_LIMIT or result.stat().st_size > _TEXT_LIMIT + 128:
            raise RenderError("The rendered Supernote page exceeds the preview size limit.")
        metadata = json.loads(result.read_bytes())
        return RenderedPage(metadata["pages"], image.read_bytes(), metadata["text"])


def _render(directory, index):
    try:
        from supernotelib import load, parse_metadata
        from supernotelib.converter import ImageConverter, TextConverter
    except ImportError:
        return 2
    with (directory / "source.note").open("rb") as source:
        metadata = parse_metadata(source)
        count = metadata.get_total_pages()
        if not 0 <= index < count <= _PAGE_LIMIT:
            return 1
        notebook = load(source, metadata)
    image = ImageConverter(notebook).convert(index)
    if not 0 < image.width <= 2400 or not 0 < image.height <= 2400:
        return 1
    with image:
        image.save(directory / "page.png")
    try:
        text = TextConverter(notebook).convert(index) or ""
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        text = ""
    metadata = json.dumps({"pages": count, "text": text}, ensure_ascii=False).encode("utf-8", errors="replace")
    if len(metadata) > _TEXT_LIMIT:
        text = text[:_TEXT_LIMIT // 8] + "\n[Recognition text truncated]"
        metadata = json.dumps({"pages": count, "text": text}, ensure_ascii=False).encode("utf-8", errors="replace")
    (directory / "page.json").write_bytes(metadata)
    return 0


if __name__ == "__main__":
    sys.exit(_render(Path(sys.argv[1]), int(sys.argv[2])))
