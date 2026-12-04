"""Start owned Windows processes and check loopback listener ownership."""

from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import os
from socket import AF_INET, ntohs, inet_aton
import subprocess
import sys


class StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
        ("title", wintypes.LPWSTR), ("x", wintypes.DWORD), ("y", wintypes.DWORD),
        ("x_size", wintypes.DWORD), ("y_size", wintypes.DWORD),
        ("x_count", wintypes.DWORD), ("y_count", wintypes.DWORD),
        ("fill", wintypes.DWORD), ("flags", wintypes.DWORD), ("show", wintypes.WORD),
        ("reserved_size", wintypes.WORD), ("reserved_data", ctypes.c_void_p),
        ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE),
    ]


class StartupInfoEx(ctypes.Structure):
    _fields_ = [("startup", StartupInfo), ("attributes", ctypes.c_void_p)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


class WindowsProcess:
    def __init__(self, api, info, command):
        self.api, self.handle, self.pid = api, info.process, info.pid
        self.command = command
        self.returncode = None

    def poll(self):
        if self.returncode is None and self.api.WaitForSingleObject(self.handle, 0) == self.api.WAIT_OBJECT_0:
            self.returncode = self.api.GetExitCodeProcess(self.handle)
        return self.returncode

    def wait(self, timeout):
        if self.api.WaitForSingleObject(self.handle, int(timeout * 1000)) == self.api.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.command, timeout)
        return self.poll()

    def kill(self):
        try:
            self.api.TerminateProcess(self.handle, 1)
        except PermissionError:
            if self.poll() is None:
                raise

    def close(self):
        self.api.CloseHandle(self.handle)


class WindowsJob:
    """Track a detached process tree that can be stopped during startup."""

    def __init__(self):
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = wintypes.HANDLE
        self.api.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        self.api.CreateJobObjectW.restype = handle
        self.api.QueryInformationJobObject.argtypes = (
            handle, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p)
        self.api.TerminateJobObject.argtypes = (handle, wintypes.UINT)
        self.api.CloseHandle.argtypes = (handle,)
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def launch(self, args, **options):
        return launch_in_job(self.handle, args, **options)

    def active(self):
        class Accounting(ctypes.Structure):
            _fields_ = [("times", ctypes.c_longlong * 4), ("page_faults", wintypes.DWORD),
                        ("total", wintypes.DWORD), ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]

        counts = Accounting()
        if not self.api.QueryInformationJobObject(self.handle, 1, ctypes.byref(counts), ctypes.sizeof(counts), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return counts.active != 0

    def terminate(self):
        if not self.api.TerminateJobObject(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        self.api.CloseHandle(self.handle)


def launch_in_job(job, command, *, stdin, stdout, stderr, env=None, cwd=None):
    import _winapi
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer, size = ctypes.c_void_p, ctypes.c_size_t
    initialize = kernel.InitializeProcThreadAttributeList
    initialize.argtypes = [pointer, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(size)]
    update = kernel.UpdateProcThreadAttribute
    update.argtypes = [pointer, wintypes.DWORD, size, pointer, size, pointer, pointer]
    delete = kernel.DeleteProcThreadAttributeList
    delete.argtypes, delete.restype = [pointer], None
    create = kernel.CreateProcessW
    create.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, pointer, pointer, wintypes.BOOL, wintypes.DWORD,
                       pointer, wintypes.LPCWSTR, ctypes.POINTER(StartupInfoEx), ctypes.POINTER(ProcessInfo)]
    size_needed = size()
    initialize(None, 2, 0, ctypes.byref(size_needed))
    attributes = ctypes.create_string_buffer(size_needed.value)
    if not initialize(attributes, 2, 0, ctypes.byref(size_needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    with ExitStack() as resources:
        resources.callback(delete, attributes)
        parent = _winapi.GetCurrentProcess()
        handles = []
        for stream in (stdin, stdout, stderr):
            if stream == subprocess.DEVNULL:
                stream = resources.enter_context(open(os.devnull, "r+b"))
            handle = _winapi.DuplicateHandle(parent, msvcrt.get_osfhandle(stream.fileno()), parent, 0,
                                            True, _winapi.DUPLICATE_SAME_ACCESS)
            resources.callback(_winapi.CloseHandle, handle)
            handles.append(handle)
        inherited = (wintypes.HANDLE * 3)(*handles)
        jobs = (wintypes.HANDLE * 1)(job)
        for attribute, values in ((0x00020002, inherited), (0x0002000D, jobs)):  # HANDLE_LIST, JOB_LIST
            if not update(attributes, 0, attribute, values, ctypes.sizeof(values), None, None):
                raise ctypes.WinError(ctypes.get_last_error())
        startup = StartupInfoEx()
        startup.startup.cb = ctypes.sizeof(startup)
        startup.startup.flags = 0x100  # STARTF_USESTDHANDLES
        startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = handles
        startup.attributes = ctypes.cast(attributes, pointer)
        line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
        environment = (ctypes.create_unicode_buffer("\0".join(f"{k}={env[k]}" for k in sorted(env, key=str.upper)) + "\0")
                       if env is not None else None)
        info = ProcessInfo()
        flags = subprocess.CREATE_NO_WINDOW | 0x00080000 | 0x00000400  # EXTENDED_STARTUPINFO_PRESENT, UNICODE_ENVIRONMENT
        if not create(None, line, None, None, True, flags, environment, os.fspath(cwd) if cwd else None,
                      ctypes.byref(startup), ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        _winapi.CloseHandle(info.thread)
        return WindowsProcess(_winapi, info, command)


def _windows_tcp_rows(table_class):
    get_table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    get_table.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                          wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    get_table.restype = wintypes.DWORD
    length = wintypes.DWORD()
    get_table(None, ctypes.byref(length), False, AF_INET, table_class, 0)
    for _ in range(3):
        table = ctypes.create_string_buffer(length.value)
        result = get_table(table, ctypes.byref(length), False, AF_INET, table_class, 0)
        if not result:
            count = wintypes.DWORD.from_buffer(table).value
            rows = ((wintypes.DWORD * 6) * count).from_buffer(table, ctypes.sizeof(wintypes.DWORD))
            return tuple(tuple(row) for row in rows)
        if result != 122:  # ERROR_INSUFFICIENT_BUFFER
            break
    return None


def windows_listener_pids(port):
    rows = _windows_tcp_rows(3)  # TCP_TABLE_OWNER_PID_LISTENER
    if rows is None:
        return None
    local = int.from_bytes(inet_aton("127.0.0.1"), sys.byteorder)
    return {row[5] for row in rows if row[1] in (0, local) and ntohs(row[2] & 0xffff) == port}


def windows_connection_owner(source, destination):
    rows = _windows_tcp_rows(5)  # TCP_TABLE_OWNER_PID_ALL
    if rows is None:
        return None
    source_ip = int.from_bytes(inet_aton(source[0]), sys.byteorder)
    destination_ip = int.from_bytes(inet_aton(destination[0]), sys.byteorder)
    owners = {pid for state, local, port, remote, remote_port, pid in rows
              if state == 5 and (local, ntohs(port & 0xffff), remote, ntohs(remote_port & 0xffff))
              == (source_ip, source[1], destination_ip, destination[1])}
    return owners.pop() if len(owners) == 1 else None


def windows_owns_listener(port, pids):
    owners = windows_listener_pids(port)
    return bool(owners) and owners.issubset(pids)
