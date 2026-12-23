"""Cross-process exclusion for tests that share the native file-dialog registry."""

from __future__ import annotations

import os
import sys
from collections.abc import Generator
from contextlib import contextmanager

MUTEX_NAME = r"Local\ProtoBench-A59-FileDialog"
HELD_ENV = "PROTOBENCH_A59_FILE_DIALOG_MUTEX"
WAIT_OBJECT_0 = 0
WAIT_ABANDONED = 0x80
WAIT_TIMEOUT = 0x102
WAIT_FAILED = 0xFFFFFFFF
DEFAULT_TIMEOUT_MS = 120_000


@contextmanager
def native_registry_mutex(timeout_ms: int = DEFAULT_TIMEOUT_MS) -> Generator[None, None, None]:
    """Hold the named Windows mutex, or join an enclosing critical section.

    The environment marker is inherited by helper processes, so they do not wait on a mutex
    their parent already holds. Windows releases an abandoned mutex when its owner dies.
    """
    if sys.platform == "win32" and os.environ.get(HELD_ENV) != "1":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
        kernel32.ReleaseMutex.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        result = kernel32.WaitForSingleObject(handle, timeout_ms)
        if result == WAIT_TIMEOUT:
            kernel32.CloseHandle(handle)
            raise TimeoutError(f"timed out waiting for {MUTEX_NAME}")
        if result not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            error = ctypes.get_last_error() if result == WAIT_FAILED else result
            kernel32.CloseHandle(handle)
            raise OSError(f"cannot acquire {MUTEX_NAME}: {error}")

        previous = os.environ.get(HELD_ENV)
        os.environ[HELD_ENV] = "1"
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop(HELD_ENV, None)
            else:
                os.environ[HELD_ENV] = previous
            kernel32.ReleaseMutex(handle)
            kernel32.CloseHandle(handle)
        return
    yield
