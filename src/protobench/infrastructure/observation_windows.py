"""Windows USBPcap input for one explicitly selected bench device.

Use the installed provider's device filter before opening the stream.
Never enable the root hub default, follow new addresses or launch UAC.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
import ctypes as c
from pathlib import Path
import re
import subprocess
import sys
from threading import Event, Thread
from typing import BinaryIO, cast

from protobench.application.devices.ports import DeviceDiscovery
from protobench.application.observation import Source
from protobench.application.observation_external import Emit
from protobench.domain.devices import ChannelKind, DeviceInfo

_HUB = re.compile(r"\\\\\.\\USBPcap([1-9][0-9]{0,4})")
_NO_WINDOW = 0x08000000
_MOUSE = "HID · metadata"


def command(hub: str, address: int) -> list[str]:
    if not _HUB.fullmatch(hub) or not 1 <= address <= 127:
        raise ValueError("USB address")
    return ["-d", hub, "-o", "-", "-s", "1048576", "--devices", str(address)]


def addresses(output: str) -> tuple[int, ...]:
    values = re.findall(
        r"^value \{arg=\d+\}\{value=(\d{1,3})\}\{display=\[\1\] [^{}\r\n]*\}\{enabled=true\}",
        output,
        re.MULTILINE,
    )
    return tuple(int(value) for value in values if 1 <= int(value) <= 127)


def _windows() -> bool:
    return sys.platform == "win32"


def _tool() -> Path:
    if not _windows():
        raise FileNotFoundError("USBPcap")
    shell = vars(c)["WinDLL"]("shell32.dll", winmode=0x800)
    path = c.create_unicode_buffer(260)
    if shell.SHGetFolderPathW(None, 0x26, None, 0, path) != 0:
        raise FileNotFoundError("Program Files")
    for folder in ("USBPcap", "Wireshark/extcap"):
        exe = Path(path.value) / folder / "USBPcapCMD.exe"
        if exe.is_file():
            return exe
    raise FileNotFoundError("USBPcap")


def _query(exe: Path, *args: str) -> str:
    out = subprocess.run(
        [str(exe), *args],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=5,
        creationflags=_NO_WINDOW,
        cwd=exe.parent,
    )
    if out.returncode:
        raise PermissionError("USBPcap control interface")
    return out.stdout.decode("utf-8", errors="replace")


def _hubs() -> dict[str, tuple[int, ...]]:
    exe = _tool()
    result: dict[str, tuple[int, ...]] = {}
    for line in _query(exe, "--extcap-interfaces").splitlines():
        match = re.match(r"interface \{value=([^}]+)\}", line)
        if match and _HUB.fullmatch(match[1]):
            hub = match[1]
            result[hub] = addresses(_query(exe, "--extcap-interface", hub, "--extcap-config"))
    if not result:
        raise FileNotFoundError("no USBPcap interface")
    return result


def _protocol(info: DeviceInfo, hid: tuple[DeviceInfo, ...]) -> str:
    interfaces = {p.value.lower() for p in info.properties if p.key == "interface_class"}
    classes = {item[:2] for item in interfaces}
    if classes == {"03"}:
        # Boot keyboards and composite system inputs stay ineligible even when
        # the HID usage list is stale, incomplete or from a matching VID/PID.
        if not interfaces <= {"03/00/00", "03/01/02"}:
            return ""
        entries = [
            d for d in hid if (d.prop("vid"), d.prop("pid")) == (info.prop("vid"), info.prop("pid"))
        ]
        usages = {(d.prop("usage_page"), d.prop("usage")) for d in entries}
        if usages == {("0x0001", "0x0002")}:
            return _MOUSE
        if (
            interfaces == {"03/00/00"}
            and usages
            and all(re.fullmatch(r"0xff[0-9a-f]{2}", p) for p, _ in usages)
        ):
            return "HID"
        return ""
    if not classes or not classes <= {"02", "0a", "ff"}:
        return ""
    driver = info.prop("driver").lower()
    if "0a" in classes or driver in (
        "usbser",
        "ftdibus",
        "silabser",
        "ch341ser",
        "ser2pl",
        "ser2pl64",
    ):
        return "USB-Serial"
    return "USB"


def identify(
    hubs: Mapping[str, tuple[int, ...]],
    devices: tuple[DeviceInfo, ...],
    hid: tuple[DeviceInfo, ...],
) -> tuple[Source, ...]:
    # libusb and USBPcap may number root hubs differently. A repeated address
    # on different buses is not sufficient evidence of identity.
    counts = Counter(d.prop("address") for d in devices)
    ids = Counter((d.prop("vid"), d.prop("pid")) for d in devices)
    seen = Counter(str(address) for items in hubs.values() for address in items)
    known = {str(n): hub for hub, items in hubs.items() for n in items}
    result: list[Source] = []
    for d in devices:
        address = d.prop("address")
        if counts[address] != 1 or seen[address] != 1 or not d.prop("port_path"):
            continue
        protocol = _protocol(d, hid)
        if not protocol:
            continue
        if protocol in ("HID", _MOUSE) and ids[d.prop("vid"), d.prop("pid")] != 1:
            continue
        identity = f"{known[address]}:{address}"
        result.append(
            Source(
                identity,
                d.system_name,
                d.prop("manufacturer"),
                d.prop("product"),
                d.prop("vid"),
                d.prop("pid"),
                d.prop("serial_number"),
                d.prop("port_path"),
                "HID" if protocol == _MOUSE else protocol,
                "USBPcap",
                "metadata" if protocol == _MOUSE else "",
            )
        )
    return tuple(result)


class WindowsUSB:
    def __init__(self, usb: DeviceDiscovery, hid: DeviceDiscovery) -> None:
        self._usb = usb
        self._hid = hid

    def choices(self) -> tuple[Source, ...]:
        hubs = _hubs()
        return identify(hubs, self._usb.scan().devices, self._hid.scan().devices)

    def run(self, source: Source, emit: Emit, stopped: Event) -> None:
        from protobench.infrastructure.observation_usb import decode

        exe = _tool()
        if not vars(c)["WinDLL"]("shell32.dll", winmode=0x800).IsUserAnAdmin():
            raise PermissionError("USBPcap")
        hub, _, address = source.session.rpartition(":")
        args = command(hub, int(address))
        if stopped.is_set():
            return
        if not self._present(source, address):
            raise PermissionError("USB descriptor changed")
        bus = int(hub.removeprefix("\\\\.\\USBPcap"))
        kind = {
            "USB": ChannelKind.USB,
            "USB-Serial": ChannelKind.SERIAL,
            "HID": ChannelKind.HID,
        }[source.protocol]
        with subprocess.Popen(
            [str(exe), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
            cwd=exe.parent,
        ) as proc:
            finished = Event()

            def guard() -> None:
                # The decoder may be blocked in read on an idle device.
                try:
                    count = 0
                    while not finished.wait(0.05) and not stopped.is_set():
                        count += 1
                        if count % 20 == 0 and not self._present(source, address):
                            break
                finally:
                    if proc.poll() is None:
                        proc.terminate()

            watcher = Thread(target=guard, name="observation-usb-watch", daemon=True)
            watcher.start()
            try:
                assert proc.stdout is not None
                decode(
                    cast(BinaryIO, proc.stdout),
                    bus,
                    int(address),
                    kind,
                    emit,
                    stopped,
                    metadata_only=source.coverage == "metadata",
                )
            finally:
                finished.set()
                if proc.poll() is None:
                    proc.terminate()
                watcher.join(1)

    def _present(self, source: Source, address: str) -> bool:
        hub = source.session.rpartition(":")[0]
        usb = self._usb.scan()
        hid = self._hid.scan().devices if source.protocol == "HID" else ()
        return source in identify({hub: (int(address),)}, usb.devices, hid)
