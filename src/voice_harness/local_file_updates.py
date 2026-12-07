"""Share locked, revision-checked local file writes between Monitor and inbox intake."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from stat import S_IMODE, S_IWRITE
from tempfile import NamedTemporaryFile

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError
from .local_files import DocumentVersion, local_file


class DocumentChanged(VoiceError):
    def __init__(self):
        super().__init__("The file changed on disk. Your edits are still in the editor.")


@contextmanager
def document_lock(path):
    key = sha256(os.path.normcase(path.name).encode("utf-8")).hexdigest()
    lock = QLockFile(str(path.with_name(f".monitor-edit-{key}.lock")))
    lock.setStaleLockTime(0)
    if not lock.tryLock(500):
        raise VoiceError("Another operation is updating this file. Retry shortly.")
    try:
        yield
    finally:
        lock.unlock()


def replace_document(entry, revision, text):
    """Replace a file while its document lock is held."""
    path = local_file(*entry)
    current = DocumentVersion.read(path)
    if current.text == text:
        return current.revision
    if current.revision != revision:
        raise DocumentChanged
    data = current.encode(text)
    temporary = None
    try:
        mode = path.stat().st_mode
        if not mode & S_IWRITE:
            raise VoiceError("The file is read-only. Your edits are still in the editor.")
        with NamedTemporaryFile(dir=path.parent, prefix=".monitor-edit-", suffix=".tmp", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        temporary.chmod(S_IMODE(mode))
        if DocumentVersion.read(local_file(*entry)).revision != revision:
            raise DocumentChanged
        temporary.replace(path)
    except OSError:
        raise VoiceError("Could not save the file. Your edits are still in the editor.") from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return sha256(data).hexdigest()
