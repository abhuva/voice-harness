"""Protect a runtime directory and any files created before it was private."""

import os
import stat


def _check_path(path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("Private storage requires a local directory and regular files.")
    if not directory and info.st_nlink != 1:
        raise OSError("Private storage files must have a single filesystem link.")


def protect_directory(path, existing=()):
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        _restrict_windows(path, existing)
        return
    path.mkdir(mode=0o700, exist_ok=True)
    _check_path(path, directory=True)
    path.chmod(0o700)
    for file in existing:
        try:
            _check_path(file)
            file.chmod(0o600)
        except FileNotFoundError:
            pass


def _restrict_windows(path, existing):
    import ctypes as c
    from ctypes import wintypes as w

    class SecurityAttributes(c.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", c.c_void_p), ("inherit_handle", w.BOOL)]

    security = c.WinDLL("advapi32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    pointer = c.c_void_p
    kernel.CreateDirectoryW.argtypes = (w.LPCWSTR, c.POINTER(SecurityAttributes))
    kernel.CreateDirectoryW.restype = w.BOOL
    kernel.LocalFree.argtypes = (pointer,)
    kernel.LocalFree.restype = pointer
    convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (w.LPCWSTR, w.DWORD, c.POINTER(pointer), c.POINTER(w.ULONG))
    convert.restype = w.BOOL
    get_dacl = security.GetSecurityDescriptorDacl
    get_dacl.argtypes = (pointer, c.POINTER(w.BOOL), c.POINTER(pointer), c.POINTER(w.BOOL))
    get_dacl.restype = w.BOOL
    apply_acl = security.SetNamedSecurityInfoW
    apply_acl.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, pointer, pointer, pointer, pointer)
    apply_acl.restype = w.DWORD

    descriptor, acl = pointer(), pointer()
    # Owner Rights, Local System, and Administrators. Child files inherit these entries.
    if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)", 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        if not get_dacl(descriptor, c.byref(w.BOOL()), c.byref(acl), c.byref(w.BOOL())) or not acl:
            raise OSError("Could not read the private storage permissions.")

        def restrict(target, *, directory=False):
            _check_path(target, directory=directory)
            # SE_FILE_OBJECT and the protected DACL plus DACL security information flags.
            error = apply_acl(str(target), 1, 0x80000004, None, None, acl, None)
            if error:
                raise c.WinError(error)

        attributes = SecurityAttributes(c.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), c.byref(attributes)):
            error = c.get_last_error()
            if error != 183:  # ERROR_ALREADY_EXISTS
                raise c.WinError(error)
            restrict(path, directory=True)
        for file in existing:
            try:
                restrict(file)
            except FileNotFoundError:
                pass
    finally:
        kernel.LocalFree(descriptor)
