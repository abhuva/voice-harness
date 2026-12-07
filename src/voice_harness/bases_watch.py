"""Windows recursive directory notifications for the Bases scheduler."""

import ctypes
from ctypes import wintypes
import os
from struct import unpack_from
from threading import Event, Thread


class Overlapped(ctypes.Structure):
    _fields_ = [("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                ("offset", wintypes.DWORD), ("offset_high", wintypes.DWORD), ("event", wintypes.HANDLE)]


def _windows():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle, dword, boolean = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
    pointer = ctypes.POINTER(Overlapped)
    count = ctypes.POINTER(dword)
    functions = {
        "CreateFileW": (handle, wintypes.LPCWSTR, dword, dword, ctypes.c_void_p, dword, dword, handle),
        "CreateEventW": (handle, ctypes.c_void_p, boolean, boolean, wintypes.LPCWSTR),
        "ResetEvent": (boolean, handle),
        "ReadDirectoryChangesW": (boolean, handle, ctypes.c_void_p, dword, boolean, dword, count,
                                  pointer, ctypes.c_void_p),
        "WaitForSingleObject": (dword, handle, dword),
        "GetOverlappedResult": (boolean, handle, pointer, count, boolean),
        "CancelIoEx": (boolean, handle, pointer),
        "CloseHandle": (boolean, handle),
    }
    for name, (result, *arguments) in functions.items():
        function = getattr(kernel, name)
        function.restype = result
        function.argtypes = arguments
    return kernel


def _changes(data, size):
    offset = 0
    while offset + 12 <= size:
        following, action, length = unpack_from("<III", data, offset)
        start = offset + 12
        if length % 2 or start + length > size or (following and following < 12 + length):
            raise ValueError
        yield data[start:start + length].decode("utf-16-le"), action
        if not following:
            return
        offset += following
    raise ValueError


class DirectoryWatch:
    def __init__(self, path, notify):
        self.path = path
        self.notify = notify
        self.stop = Event()
        self.ready = Event()
        self.thread = Thread(target=self._run, name="Bases directory notifications", daemon=True)

    def start(self):
        if os.name == "nt":
            self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread.ident is not None:
            self.thread.join()

    def _run(self):
        try:
            self._read()
        except (OSError, ValueError):
            if not self.stop.is_set():
                self.notify(None, 0)

    def _read(self):
        kernel = _windows()
        # List directory, share read/write/delete, open existing, directory + overlapped I/O.
        directory = kernel.CreateFileW(str(self.path), 1, 7, None, 3, 0x42000000, None)
        if directory == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        event = None
        try:
            event = kernel.CreateEventW(None, True, False, None)
            if not event:
                raise ctypes.WinError(ctypes.get_last_error())
            request = Overlapped(event=event)
            buffer = ctypes.create_string_buffer(64 * 1024)
            size = wintypes.DWORD()
            while not self.stop.is_set():
                kernel.ResetEvent(event)
                pending = ctypes.byref(request)
                # Names, directory names, attributes, size, last write and creation.
                started = kernel.ReadDirectoryChangesW(directory, buffer, len(buffer), True, 0x5F, None, pending, None)
                if not started and ctypes.get_last_error() != 997:  # ERROR_IO_PENDING
                    raise ctypes.WinError(ctypes.get_last_error())
                if not self.ready.is_set():
                    self.notify(None, 0)
                    self.ready.set()
                while (wait := kernel.WaitForSingleObject(event, 150)) == 258 and not self.stop.is_set():
                    pass
                if wait != 0:
                    error = ctypes.get_last_error() if wait == 0xFFFFFFFF else None  # WAIT_FAILED
                    kernel.CancelIoEx(directory, pending)
                    kernel.GetOverlappedResult(directory, pending, ctypes.byref(size), True)
                    if error is not None:
                        raise ctypes.WinError(error)
                    return
                if not kernel.GetOverlappedResult(directory, pending, ctypes.byref(size), False):
                    if ctypes.get_last_error() != 1022:  # ERROR_NOTIFY_ENUM_DIR
                        raise ctypes.WinError(ctypes.get_last_error())
                    size.value = 0
                if size.value:
                    for path, action in _changes(buffer.raw, size.value):
                        self.notify(path, action)
                else:
                    self.notify(None, 0)
        finally:
            if event:
                kernel.CloseHandle(event)
            kernel.CloseHandle(directory)
