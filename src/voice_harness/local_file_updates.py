"""Share locked, revision-checked local file writes between Monitor and inbox intake."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from stat import S_IMODE, S_IWRITE
from tempfile import NamedTemporaryFile

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError
from .local_files import DocumentVersion, TEXT_LIMIT, document_bytes, local_file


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
    return replace_document_bytes(entry, revision, current.encode(text))


def replace_document_bytes(entry, revision, data):
    """Replace bytes while holding the same lock as the text editor."""
    if len(data) > TEXT_LIMIT:
        raise VoiceError("The editor supports files up to 1 MiB.")
    path = local_file(*entry)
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
        if sha256(document_bytes(local_file(*entry))).hexdigest() != revision:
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
