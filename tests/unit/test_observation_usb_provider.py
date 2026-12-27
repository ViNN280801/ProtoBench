"""Exercise WindowsUSB and the real decoder with an in-memory provider and scans."""

from __future__ import annotations

from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from struct import pack
import subprocess
from threading import Event
from types import SimpleNamespace

import pytest

from protobench.application.exchange import Record
from protobench.application.observation import Source
from protobench.application.observation_external import External, Receiver, Request
from protobench.domain.devices import ChannelKind, DeviceInfo, Prop, ScanResult
from protobench.infrastructure import observation_windows as windows

_HUB = r"\\.\USBPcap2"
_EXE = Path("simulated provider") / "USBPcapCMD.exe"
_REPORT = b"private-report"
_HEADER = pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 249)


def test_tool_lookup_is_platform_guarded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(windows, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(windows, "c", SimpleNamespace())
    with pytest.raises(FileNotFoundError, match="USBPcap"):
        windows._tool()

    monkeypatch.setattr(windows, "sys", SimpleNamespace(platform="win32"))
    shell = SimpleNamespace(SHGetFolderPathW=lambda *_: 0)
    monkeypatch.setattr(
        windows,
        "c",
        SimpleNamespace(
            WinDLL=lambda *args, **kw: shell,
            create_unicode_buffer=lambda _: SimpleNamespace(value=str(tmp_path)),
        ),
    )
    with pytest.raises(FileNotFoundError, match="USBPcap"):
        windows._tool()
    exe = tmp_path / "USBPcap" / "USBPcapCMD.exe"
    exe.parent.mkdir()
    exe.touch()
    assert windows._tool() == exe


def _capture(address: int = 3) -> bytes:
    packet = pack("<HQIHBHHBBI", 27, 42, 0, 9, 1, 2, address, 0x81, 1, len(_REPORT)) + _REPORT
    return _HEADER + pack("<4I", 100, 1, len(packet), len(packet)) + packet


def _device(
    interface: str = "ff/00/00",
    *,
    page: str = "",
    usage: str = "",
    address: str = "3",
) -> DeviceInfo:
    fields = {
        "address": address,
        "port_path": f"2-{address}",
        "vid": "0421",
        "pid": "0099",
        "serial_number": "LAB1",
        "interface_class": interface,
        "usage_page": page,
        "usage": usage,
    }
    props = tuple(Prop("interface", k, v, "test") for k, v in fields.items())
    kind = ChannelKind.HID if page else ChannelKind.USB
    return DeviceInfo(kind, (), "Instrument", "test", properties=props)


@dataclass
class _Scan:
    kind: ChannelKind
    devices: tuple[DeviceInfo, ...]

    def scan(self) -> ScanResult:
        return ScanResult(self.kind, self.devices)


class _Pipe(BytesIO):
    """Simulate an idle child. Only terminate() releases the blocked reader."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.waiting = Event()
        self.terminated = Event()
        self.timed_out = False

    def read(self, n: int | None = -1) -> bytes:
        out = super().read(n)
        if not out:
            self.waiting.set()
            self.timed_out = not self.terminated.wait(5)
        return out


class _Child:
    def __init__(self) -> None:
        self.stdout = _Pipe(_capture())
        self.closed = False

    def __enter__(self) -> _Child:
        return self

    def __exit__(self, *exc: object) -> None:
        self.stdout.close()
        self.closed = True

    def terminate(self) -> None:
        self.stdout.terminated.set()

    def poll(self) -> int | None:
        return 1 if self.stdout.terminated.is_set() else None


class _Provider:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.usb = _Scan(ChannelKind.USB, (_device(),))
        self.hid = _Scan(ChannelKind.HID, ())
        self.admin = self.installed = True
        self.denied = False
        self.hubs: tuple[str, ...] = (_HUB,)
        self.calls: list[tuple[list[str], dict[str, object]]] = []
        self.child = _Child()
        self.controller = windows.WindowsUSB(self.usb, self.hid)
        # Replace only this module's bindings. No subprocess or Windows API is called.
        stub = SimpleNamespace(
            run=self.query,
            Popen=self.start,
            PIPE=subprocess.PIPE,
            DEVNULL=subprocess.DEVNULL,
        )
        monkeypatch.setattr(windows, "subprocess", stub)
        monkeypatch.setattr(windows, "_tool", self.tool)
        shell = SimpleNamespace(IsUserAnAdmin=lambda: self.admin)
        monkeypatch.setattr(windows, "c", SimpleNamespace(WinDLL=lambda *a, **kw: shell))

    def tool(self) -> Path:
        if not self.installed:
            raise FileNotFoundError
        return _EXE

    def query(self, command: list[str], **options: object) -> subprocess.CompletedProcess[bytes]:
        assert options["stdin"] == subprocess.DEVNULL and options["cwd"] == _EXE.parent
        assert options["timeout"] == 5 and options["capture_output"] is True
        assert command[0] == str(_EXE)
        if command[1:] == ["--extcap-interfaces"]:
            output = "\n".join(f"interface {{value={hub}}}" for hub in self.hubs)
        else:
            assert command[2] in self.hubs
            assert command[1:] == ["--extcap-interface", command[2], "--extcap-config"]
            output = "value {arg=5}{value=3}{display=[3] Meter}{enabled=true}"
        return subprocess.CompletedProcess(command, int(self.denied), output.encode(), b"")

    def start(self, command: list[str], **options: object) -> _Child:
        self.calls.append((command, options))
        return self.child

    def receiver(self, source: Source) -> Receiver:
        ports = External(
            lambda mode: self.controller.choices(),
            lambda request, emit, stop: self.controller.run(request.first, emit, stop),
        )
        return Receiver(ports, Request("usb", source))

    def mouse(self) -> Source:
        self.usb.devices = (_device("03/01/02"),)
        self.hid.devices = (_device("03/01/02", page="0x0001", usage="0x0002"),)
        (source,) = self.controller.choices()
        assert source.coverage == "metadata"
        return source


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> _Provider:
    return _Provider(monkeypatch)


@pytest.mark.parametrize(
    ("kind", "metadata"),
    [
        (ChannelKind.USB, False),
        (ChannelKind.SERIAL, False),
        (ChannelKind.HID, False),
        (ChannelKind.HID, True),
    ],
)
def test_one_filtered_child_terminates_even_during_idle_read(
    provider: _Provider, kind: ChannelKind, metadata: bool
) -> None:
    if metadata:
        source = provider.mouse()
    else:
        if kind is ChannelKind.SERIAL:
            provider.usb.devices = (_device("0a/00/00"),)
        elif kind is ChannelKind.HID:
            provider.usb.devices = (_device("03/00/00"),)
            provider.hid.devices = (_device("03/00/00", page="0xff00", usage="0x0001"),)
        (source,) = provider.controller.choices()
    receiver = provider.receiver(source)
    rows: list[Record] = []
    detach = receiver.observe(rows.append)
    pipe = provider.child.stdout
    try:
        assert pipe.waiting.wait(3) and receiver.ready.is_set()
    finally:
        detach()
        assert receiver.done.wait(3)
    assert provider.child.closed and pipe.terminated.is_set() and not pipe.timed_out
    assert not receiver.error
    ((command, options),) = provider.calls
    assert command == [str(_EXE), "-d", _HUB, "-o", "-", "-s", "1048576", "--devices", "3"]
    assert options["cwd"] == _EXE.parent and not options.get("shell")
    assert options["stdin"] == options["stderr"] == subprocess.DEVNULL
    assert options["stdout"] == subprocess.PIPE and options["creationflags"] == 0x08000000
    ready, report = rows
    assert ready.event == "observation.ready" and report.channel is kind
    assert report.session == source.session and report.direction == "rx"
    if metadata:
        assert not report.raw and report.event == f"USB [{len(_REPORT)} B]"
        assert _REPORT.decode() not in repr(rows) and _REPORT.hex() not in repr(rows).lower()
    else:
        assert report.raw == _REPORT


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("driver", "observation.usb_driver"),
        ("no_hubs", "observation.usb_driver"),
        ("denied", "observation.denied"),
        ("non_admin", "observation.denied"),
        ("duplicate_hub", "observation.changed"),
        ("duplicate_address", "observation.changed"),
    ],
)
def test_failed_recheck_never_launches_capture(
    provider: _Provider, reason: str, expected: str
) -> None:
    (source,) = provider.controller.choices()
    if reason == "driver":
        provider.installed = False
    elif reason == "no_hubs":
        provider.hubs = ()
    elif reason == "denied":
        provider.denied = True
    elif reason == "non_admin":
        provider.admin = False
    elif reason == "duplicate_hub":
        provider.hubs = (_HUB, r"\\.\USBPcap4")
    else:
        provider.usb.devices = (_device(), _device())
    rows: list[Record] = []
    receiver = provider.receiver(source)
    receiver.observe(rows.append)
    assert receiver.done.wait(3) and receiver.error == expected
    assert not provider.calls and not rows and not receiver.ready.is_set()


def test_removing_mouse_metadata_tag_cannot_start_capture(provider: _Provider) -> None:
    altered = replace(provider.mouse(), coverage="")
    with pytest.raises(PermissionError):
        provider.controller.run(altered, lambda _: None, Event())
    assert not provider.calls


@pytest.mark.parametrize("interface", ["03/01/01", "03/01/02"])
def test_stale_vendor_usage_cannot_expose_boot_input(provider: _Provider, interface: str) -> None:
    provider.usb.devices = (_device(interface),)
    provider.hid.devices = (_device("03/00/00", page="0xff00", usage="0x0001"),)
    assert not provider.controller.choices()


def test_already_cancelled_request_never_starts_a_child(provider: _Provider) -> None:
    stopped = Event()
    stopped.set()
    provider.controller.run(provider.mouse(), lambda _: None, stopped)
    assert not provider.calls


def test_competing_device_with_same_hid_ids_invalidates_mouse_choice(provider: _Provider) -> None:
    provider.mouse()
    provider.usb.devices += (_device("03/01/02", address="5"),)
    assert provider.controller.choices() == () and not provider.calls


@pytest.mark.parametrize("unplug", [True, False])
def test_unplug_or_usage_change_stops_a_blocked_decoder(provider: _Provider, unplug: bool) -> None:
    source = provider.mouse()
    receiver = provider.receiver(source)
    pipe = provider.child.stdout
    rows: list[Record] = []
    detach = receiver.observe(rows.append)
    try:
        assert pipe.waiting.wait(3)
        if unplug:
            provider.usb.devices = ()
        else:
            provider.hid.devices = (_device("03/01/01", page="0x0001", usage="0x0006"),)
        assert receiver.done.wait(4)
    finally:
        detach()
    assert receiver.error == "observation.interrupted"
    assert rows[-1].event == receiver.error and rows[-1].error
    assert provider.child.closed and pipe.terminated.is_set() and not pipe.timed_out


def test_foreign_packet_terminates_child_without_publishing_data(provider: _Provider) -> None:
    (source,) = provider.controller.choices()
    provider.child.stdout = _Pipe(_capture(address=6))
    receiver = provider.receiver(source)
    rows: list[Record] = []
    receiver.observe(rows.append)
    assert receiver.done.wait(3) and receiver.error == "observation.bad_source"
    assert provider.child.closed and provider.child.stdout.terminated.is_set()
    assert all(not row.raw for row in rows)
