"""Lock a canonical memory path independently of its replaceable file."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import stat


@contextmanager
def file_lock(path):
    key = sha256(os.fsencode(os.path.normcase(str(path)))).hexdigest()
    lock = _windows_lock(key) if os.name == "nt" else _posix_lock(key)
    with lock:
        yield


@contextmanager
def _windows_lock(key):
    import ctypes
    from ctypes import wintypes

    from ..browser.winpipe import current_user_sid, owner_only_sddl

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("descriptor", wintypes.LPVOID),
                    ("inheritable", wintypes.BOOL)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    handle, dword, pointer = wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID
    kernel.CreateMutexW.argtypes = [ctypes.POINTER(SecurityAttributes), wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = handle
    kernel.WaitForSingleObject.argtypes, kernel.WaitForSingleObject.restype = [handle, dword], dword
    kernel.ReleaseMutex.argtypes, kernel.ReleaseMutex.restype = [handle], wintypes.BOOL
    kernel.CloseHandle.argtypes, kernel.CloseHandle.restype = [handle], wintypes.BOOL
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [pointer], pointer
    convert = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, dword, ctypes.POINTER(pointer), pointer]
    convert.restype = wintypes.BOOL
    descriptor = pointer()
    if not convert(owner_only_sddl(current_user_sid()), 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        mutex = kernel.CreateMutexW(ctypes.byref(attributes), False, rf"Global\Noria.Memory.{key}")
        error = ctypes.get_last_error()
    finally:
        kernel.LocalFree(descriptor)
    if not mutex:
        raise ctypes.WinError(error)
    try:
        result = kernel.WaitForSingleObject(mutex, 10_000)
        if result == 258:  # WAIT_TIMEOUT
            raise TimeoutError("The memory store is busy.")
        if result not in (0, 128):  # WAIT_OBJECT_0 or WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            kernel.ReleaseMutex(mutex)
    finally:
        kernel.CloseHandle(mutex)


@contextmanager
def _posix_lock(key):
    import fcntl

    uid = os.geteuid()
    directory = Path("/tmp") / f"noria-memory-locks-{uid}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise PermissionError("The memory lock directory is not private.")
    fd = os.open(directory / key, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
