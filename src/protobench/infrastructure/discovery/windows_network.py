"""Resolve the psutil adapter alias with Windows IP Helper, without opening it."""

from __future__ import annotations

import ctypes as c
import sys
from pathlib import Path
from typing import Any
from uuid import UUID


def _windows() -> bool:
    return sys.platform == "win32"


def npcap_path() -> Path:
    if not _windows():
        raise OSError("platform")
    kernel = vars(c)["WinDLL"]("kernel32.dll", winmode=0x800)
    folder = c.create_unicode_buffer(32768)
    if not 0 < kernel.GetSystemDirectoryW(folder, len(folder)) < len(folder):
        raise OSError("directory")
    return Path(folder.value) / "Npcap" / "wpcap.dll"


def adapter_guid(name: str, api: Any = None) -> str:
    if api is None:
        if not _windows():
            raise OSError("platform")
        api = vars(c)["WinDLL"]("iphlpapi.dll", winmode=0x800)
    luid = c.c_uint64()
    guid = c.create_string_buffer(16)
    if (
        "\0" in name
        or api.ConvertInterfaceAliasToLuid(c.c_wchar_p(name), c.byref(luid))
        or api.ConvertInterfaceLuidToGuid(c.byref(luid), guid)
    ):
        return ""
    return "{" + str(UUID(bytes_le=guid.raw)).upper() + "}"
