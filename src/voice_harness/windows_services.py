"""Verify ownership of local proxy connections at the Windows boundary."""

import ctypes
from ctypes import wintypes
import os

from .windows_process import windows_connection_owner


def running_service_pid(name):
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    handle, dword = wintypes.HANDLE, wintypes.DWORD
    api.OpenSCManagerW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, dword)
    api.OpenSCManagerW.restype = handle
    api.OpenServiceW.argtypes = (handle, wintypes.LPCWSTR, dword)
    api.OpenServiceW.restype = handle
    api.QueryServiceStatusEx.argtypes = (handle, ctypes.c_int, ctypes.c_void_p, dword, ctypes.POINTER(dword))
    api.CloseServiceHandle.argtypes = (handle,)
    manager = api.OpenSCManagerW(None, None, 1)  # SC_MANAGER_CONNECT
    if not manager:
        return None
    try:
        service = api.OpenServiceW(manager, name, 4)  # SERVICE_QUERY_STATUS
        if not service:
            return None
        try:
            status, required = (dword * 9)(), dword()
            if api.QueryServiceStatusEx(service, 0, ctypes.byref(status), ctypes.sizeof(status), ctypes.byref(required)):
                return status[7] if status[1] == 4 and status[7] else None  # SERVICE_RUNNING
        finally:
            api.CloseServiceHandle(service)
    finally:
        api.CloseServiceHandle(manager)
    return None


def process_entries():
    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    api.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
    api.Process32NextW.argtypes = api.Process32FirstW.argtypes
    api.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = api.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot == ctypes.c_void_p(-1).value:
        return {}
    try:
        entries = {}
        entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
        found = api.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            entries[entry.pid] = entry.parent, entry.name.casefold()
            found = api.Process32NextW(snapshot, ctypes.byref(entry))
        return entries
    finally:
        api.CloseHandle(snapshot)


def tailscale_proxy(source, destination):
    if os.name != "nt" or not source or not destination or source[0] != "127.0.0.1" or destination[0] != "127.0.0.1":
        return False
    service = running_service_pid("Tailscale")
    if service is None:
        return False
    owner = windows_connection_owner(source, destination)
    if owner == service:
        return True
    if owner is None:
        return False
    # Windows releases can serve from the daemon child of the registered service.
    entries = process_entries()
    return service in entries and entries.get(owner) == (service, entries[service][1])
