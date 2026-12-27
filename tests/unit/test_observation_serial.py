"""Simulated, physically separate receive-only monitor outputs."""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
import ctypes
import errno
import stat
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest

from protobench import lazy
from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind
from protobench.infrastructure import observation_serial

tap = observation_serial.SerialTap(lambda: lazy.serial(), lambda: lazy.serial_list_ports())


@pytest.fixture
def fake_ports(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    opened: list[str] = []

    @contextmanager
    def monitor(path: str, baud: int, framing: str) -> Generator[Callable[[], bytes]]:
        assert (baud, framing) == (115200, "8N1")
        opened.append(path)
        try:
            yield lambda: path.encode() + b"\x00\xff"
        finally:
            opened.append(f"close {path}")

    monkeypatch.setattr(observation_serial, "_PLATFORM", "win32")
    monkeypatch.setattr(tap, "ports", lambda: (("COM3", "a"), ("COM9", "b")))
    monkeypatch.setattr(tap, "_open_tap", monitor)
    return opened


@pytest.mark.parametrize(
    ("rx", "tx", "expected"),
    [
        ("COM3", "COM9", [("rx", "COM3"), ("tx", "COM9")]),
        ("COM3", "", [("rx", "COM3")]),
        ("", "COM9", [("tx", "COM9")]),
    ],
)
def test_capture_only_selected_lines(
    fake_ports: list[str], rx: str, tx: str, expected: list[tuple[str, str]]
) -> None:
    stop = Event()
    rows: list[Record] = []

    def emit(row: Record) -> None:
        rows.append(row)
        if len(rows) == len(expected) + 1:
            stop.set()

    tap.run(rx, tx, 115200, "8N1", emit, stop)
    assert [(r.direction, r.local) for r in rows[1:]] == expected
    assert [r.raw for r in rows[1:]] == [port.encode() + b"\x00\xff" for _, port in expected]
    assert rows[0].direction == "event" and rows[0].event == "observation.ready"
    for seq, row in enumerate(rows, 1):
        assert row.seq == seq and row.channel == ChannelKind.SERIAL and not row.session
        assert row.wall_ns > 0 and row.mono_ns > 0
    opened = [port for _, port in expected]
    assert fake_ports == opened + ["close " + name for name in reversed(opened)]


@pytest.mark.parametrize(
    ("rx", "tx", "baud", "framing"),
    [
        ("", "", 9600, "8N1"),
        ("COM3", "COM3", 9600, "8N1"),
        ("COM3", "COM9", 0, "8N1"),
        ("COM3", "", 1 << 32, "8N1"),
        ("COM3", "", True, "8N1"),
        ("COM3", "", 115200, "9N1"),
        ("COM3", "", 115200, "8X1"),
        ("COM3", "", 115200, "8N1\n"),
        ("loop://", "", 115200, "8N1"),
        ("COM3", "socket://127.0.0.1:9999", 9600, "8N1"),
    ],
)
def test_invalid_command_opens_nothing(
    fake_ports: list[str], rx: str, tx: str, baud: int, framing: str
) -> None:
    with pytest.raises(ValueError):
        tap.run(rx, tx, baud, framing, lambda _: pytest.fail(), Event())
    assert not fake_ports


def test_missing_second_port_and_cancel_do_not_open_first(fake_ports: list[str]) -> None:
    with pytest.raises(FileNotFoundError):
        tap.run("COM3", "COM7", 115200, "8N1", lambda _: pytest.fail(), Event())
    stop = Event()
    stop.set()
    tap.run("COM3", "COM9", 115200, "8N1", lambda _: pytest.fail(), stop)
    assert not fake_ports


@pytest.mark.parametrize("tx", ["", "COM9"])
def test_cancel_while_opening(
    fake_ports: list[str], monkeypatch: pytest.MonkeyPatch, tx: str
) -> None:
    stopped = Event()
    opening = tap._open_tap

    def cancel(path: str, baud: int, framing: str) -> AbstractContextManager[Callable[[], bytes]]:
        stopped.set()
        return opening(path, baud, framing)

    monkeypatch.setattr(tap, "_open_tap", cancel)
    tap.run("COM3", tx, 115200, "8N1", lambda _: pytest.fail(), stopped)
    assert fake_ports == ["COM3", "close COM3"]


def test_close_both_on_callback_error(fake_ports: list[str]) -> None:
    def fail(row: Record) -> None:
        if row.raw:
            raise OSError("consumer")

    with pytest.raises(OSError, match="consumer"):
        tap.run("COM3", "COM9", 115200, "8N1", fail, Event())
    assert fake_ports == ["COM3", "COM9", "close COM9", "close COM3"]


def test_stop_on_rx_skips_pending_tx(fake_ports: list[str]) -> None:
    stop = Event()
    seen: list[str] = []

    def stop_after_rx(row: Record) -> None:
        seen.append(row.direction)
        if row.direction == "rx":
            stop.set()

    tap.run("COM3", "COM9", 115200, "8N1", stop_after_rx, stop)
    assert seen == ["event", "rx"]
    assert fake_ports[-2:] == ["close COM9", "close COM3"]


def test_no_ready_if_second_port_is_busy(
    fake_ports: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = tap._open_tap

    def busy(path: str, baud: int, framing: str) -> AbstractContextManager[Callable[[], bytes]]:
        if path == "COM9":
            raise PermissionError
        return original(path, baud, framing)

    monkeypatch.setattr(tap, "_open_tap", busy)
    with pytest.raises(PermissionError):
        tap.run("COM3", "COM9", 115200, "8N1", lambda _: pytest.fail(), Event())
    assert fake_ports == ["COM3", "close COM3"]


@pytest.mark.parametrize(
    ("platform", "allowed"),
    [
        ("win32", ["COM3", "COM10"]),
        ("linux", ["/dev/ttyACM0", "/dev/ttyUSB2"]),
        ("darwin", []),
    ],
)
def test_discovery_never_opens_a_device(
    monkeypatch: pytest.MonkeyPatch, platform: str, allowed: list[str]
) -> None:
    names = [
        "COM10",
        "COM3",
        "COM0",
        "COM3:",
        "COM3\n",
        "loop://",
        "file",
        "/dev/ttyUSB2",
        "/dev/ttyACM0",
        "/dev/pts/2",
        "/dev/tty",
        "/dev/ttyS0/../null",
        "/dev/rfcomm1",
    ]
    scanned = [
        SimpleNamespace(device=n, description="TAP\n", serial_number="42", hwid="USB 42")
        for n in names
    ]
    scanned.extend(
        SimpleNamespace(device="COM91", description="other", hwid=identity)
        for identity in (r"BTHENUM\123", r"ROOT\OTHER", None)
    )
    monkeypatch.setattr(observation_serial, "_PLATFORM", platform)
    monkeypatch.setattr(
        lazy, "serial_list_ports", lambda: SimpleNamespace(comports=lambda: scanned)
    )
    monkeypatch.setattr(tap, "_open_tap", lambda *_: pytest.fail("unexpected open"))
    found = tap.ports()
    assert [name for name, _ in found] == allowed
    assert all(name in text and "TAP" in text and "\n" not in text for name, text in found)


def test_linux_checks_existing_users_before_open(monkeypatch: pytest.MonkeyPatch) -> None:
    locked = False

    class Paths:
        def __init__(self, *_: str) -> None:
            pass

        def exists(self) -> bool:
            return locked

        def glob(self, _: str) -> list[str]:
            return ["gone", "other", "used"]

        name = "ttyUSB0"

    def target(fd: str) -> str:
        if fd == "gone":
            raise FileNotFoundError
        return "/dev/ttyUSB0" if fd == "used" else "/dev/null"

    monkeypatch.setattr(observation_serial, "Path", Paths)
    monkeypatch.setattr(observation_serial, "os", SimpleNamespace(readlink=target))
    assert observation_serial._busy("/dev/ttyUSB0")
    assert not observation_serial._busy("/dev/ttyUSB1")
    locked = True
    assert observation_serial._busy("/dev/ttyUSB1")


def test_idle_reader_stops_without_empty_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped = Event()
    rows: list[Record] = []

    def wait(seconds: float) -> bool:
        assert 0 < seconds < 0.05
        stopped.set()
        return True

    monkeypatch.setattr(stopped, "wait", wait)
    observation_serial._receive([("rx", "COM1", lambda: b"")], rows.append, stopped)
    assert [r.event for r in rows] == ["observation.ready"]
    stopped.clear()
    observation_serial._receive(
        [("rx", "COM1", lambda: pytest.fail("read after stop"))], lambda _: stopped.set(), stopped
    )


def test_unsupported_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(observation_serial, "_PLATFORM", "darwin")
    with pytest.raises(OSError):
        tap._open_tap("COM1", 115200, "8N1")


class _Native(ctypes.Structure):
    fRtsControl = 0
    fDtrControl = 1
    cbInQue = 3


def test_windows_read_only_and_overrun(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[object, ...]] = []
    closed: list[int] = []
    state: list[Any] = []

    def create(*args: object) -> int:
        opened.append(args)
        return 21

    def configure(_: int, ref: Any) -> bool:
        state.append(ref._obj)
        return True

    def close(handle: int) -> bool:
        closed.append(handle)
        return True

    def overrun(_: int, errors: Any, __: Any) -> bool:
        errors._obj.value = 1
        return True

    def too_long(_: int, __: Any, size: int, count: Any, ___: None) -> bool:
        count._obj.value = size + 1
        return True

    def read(handle: int, buf: Any, size: int, count: Any, overlap: None) -> bool:
        assert handle == 21 and 3 <= size <= 65536 and overlap is None
        count._obj.value = 3
        buf[:3] = b"\x11\x13\x00"
        return True

    api = SimpleNamespace(
        GENERIC_READ=0x80000000,
        OPEN_EXISTING=3,
        FILE_ATTRIBUTE_NORMAL=128,
        INVALID_HANDLE_VALUE=-1,
        ONESTOPBIT=0,
        TWOSTOPBITS=2,
        MAXDWORD=0xFFFFFFFF,
        CreateFile=create,
        DCB=_Native,
        COMMTIMEOUTS=_Native,
        COMSTAT=_Native,
        GetCommState=lambda *_: True,
        SetCommState=configure,
        SetCommTimeouts=lambda _, ref: ref._obj.ReadIntervalTimeout == 0xFFFFFFFF,
        ClearCommError=lambda *_: True,
        ReadFile=read,
        CloseHandle=close,
    )
    monkeypatch.setattr(observation_serial, "_PLATFORM", "win32")
    monkeypatch.setattr(lazy, "serial", lambda: SimpleNamespace(win32=api))
    with tap._open_tap("COM11", 9600, "7E2") as reader:
        assert opened == [(r"\\.\COM11", 0x80000000, 0, None, 3, 128, None)]
        dcb = state[0]
        assert (dcb.BaudRate, dcb.ByteSize, dcb.Parity, dcb.StopBits) == (9600, 7, 2, 2)
        assert (dcb.fInX, dcb.fOutX, dcb.fNull, dcb.fDtrControl, dcb.fRtsControl) == (0, 0, 0, 1, 0)
        assert reader() == b"\x11\x13\x00"
        api.ReadFile = too_long
        with pytest.raises(OSError, match="byte count"):
            reader()
        monkeypatch.setattr(_Native, "cbInQue", 0)
        assert not reader()
        api.ClearCommError = overrun
        with pytest.raises(OSError, match="overrun"):
            reader()
    assert closed == [21]
    monkeypatch.setattr(_Native, "fDtrControl", 2)
    with pytest.raises(OSError, match="modem"), tap._open_tap("COM11", 9600, "8N1"):
        pytest.fail()
    assert closed == [21, 21] and len(state) == 1


@pytest.mark.parametrize(
    ("code", "expected"), [(2, FileNotFoundError), (5, PermissionError), (31, OSError)]
)
def test_windows_rejects_invalid_handle(
    monkeypatch: pytest.MonkeyPatch, code: int, expected: type[OSError]
) -> None:
    api = SimpleNamespace(
        GENERIC_READ=1,
        OPEN_EXISTING=3,
        FILE_ATTRIBUTE_NORMAL=128,
        INVALID_HANDLE_VALUE=-1,
        CreateFile=lambda *_: -1,
        GetLastError=lambda: code,
    )
    monkeypatch.setattr(observation_serial, "_PLATFORM", "win32")
    monkeypatch.setattr(lazy, "serial", lambda: SimpleNamespace(win32=api))
    with pytest.raises(expected), tap._open_tap("COM1", 19200, "8N1"):
        pytest.fail("unexpected open")


class _TtyError(Exception):
    pass


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    ops: list[object] = []
    node = SimpleNamespace(st_mode=stat.S_IFCHR)

    def open_input(name: str, flags: int) -> int:
        ops.append(("open", name, flags))
        return 21

    device = SimpleNamespace(
        O_RDONLY=0,
        O_NONBLOCK=4,
        O_NOCTTY=8,
        O_NOFOLLOW=16,
        path=SimpleNamespace(samestat=lambda a, b: a is b),
        lstat=lambda _: node,
        fstat=lambda _: node,
        open=open_input,
        close=lambda fd: ops.append(("close", fd)),
        read=lambda *_: b"sample",
    )
    tty = SimpleNamespace(
        B115200=123,
        CRTSCTS=1,
        CSIZE=6,
        CS8=6,
        CS7=4,
        CREAD=8,
        CLOCAL=16,
        CSTOPB=32,
        PARENB=64,
        PARODD=128,
        VMIN=1,
        VTIME=0,
        TIOCEXCL=0x540C,
        TCSANOW=0,
        error=_TtyError,
        tcgetattr=lambda _: [7, 7, 6, 7, 0, 0, [9, 9]],
        tcsetattr=lambda fd, option, attrs: ops.append(("mode", fd, option, attrs)),
    )
    lock = SimpleNamespace(
        LOCK_EX=2,
        LOCK_NB=4,
        flock=lambda fd, op: ops.append(("lock", fd, op)),
        ioctl=lambda fd, op: ops.append(("ioctl", fd, op)),
    )
    monkeypatch.setattr(observation_serial, "_PLATFORM", "linux")
    monkeypatch.setattr(
        observation_serial, "import_module", {"termios": tty, "fcntl": lock}.__getitem__
    )
    monkeypatch.setattr(observation_serial, "os", device)
    monkeypatch.setattr(observation_serial, "_busy", lambda _: False)
    return SimpleNamespace(device=device, ops=ops, lock=lock, tty=tty)


def test_linux_exclusive_nonblocking_and_disconnect(linux: SimpleNamespace) -> None:
    def empty(*_: object) -> bytes:
        raise BlockingIOError

    with tap._open_tap("/dev/ttyUSB0", 115200, "7O2") as reader:
        assert linux.ops == [
            ("open", "/dev/ttyUSB0", 28),
            ("lock", 21, 6),
            ("ioctl", 21, 0x540C),
            ("mode", 21, 0, [0, 0, 252, 0, 123, 123, [0, 1]]),
        ]
        assert reader() == b"sample"
        linux.device.read = empty
        assert reader() == b""
        linux.device.read = lambda *_: b""
        with pytest.raises(OSError, match="disconnected"):
            reader()
    assert linux.ops[-1] == ("close", 21)


def test_linux_busy_input_is_never_reconfigured(
    linux: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "/dev/ttyUSB0"
    with pytest.raises(ValueError), tap._open_tap(name, 999999, "8N1"):
        pytest.fail()
    monkeypatch.setattr(observation_serial, "_busy", lambda _: True)
    with pytest.raises(PermissionError), tap._open_tap(name, 115200, "8N1"):
        pytest.fail()
    assert not linux.ops

    def busy(*_: object) -> None:
        raise BlockingIOError

    monkeypatch.setattr(observation_serial, "_busy", lambda _: False)
    linux.lock.flock = busy
    with pytest.raises(PermissionError), tap._open_tap(name, 115200, "8N1"):
        pytest.fail()
    assert linux.ops == [("open", name, 28), ("close", 21)]


def test_linux_replaced_device_closes_before_configuration(linux: SimpleNamespace) -> None:
    linux.device.fstat = lambda _: object()
    with pytest.raises(FileNotFoundError), tap._open_tap("/dev/ttyUSB0", 115200, "8N1"):
        pytest.fail()
    assert linux.ops == [("open", "/dev/ttyUSB0", 28), ("close", 21)]


@pytest.mark.parametrize(
    ("reason", "expected"),
    [(errno.EBUSY, PermissionError), (errno.ENODEV, FileNotFoundError), (errno.EIO, OSError)],
)
def test_linux_kernel_exclusion_and_removal(
    linux: SimpleNamespace, reason: int, expected: type[OSError]
) -> None:
    def unavailable(*_: object) -> int:
        raise OSError(reason, "unavailable")

    linux.device.open = unavailable
    with pytest.raises(expected), tap._open_tap("/dev/ttyUSB0", 115200, "8N1"):
        pytest.fail()
    assert not linux.ops


def test_linux_default_mode(linux: SimpleNamespace) -> None:
    with tap._open_tap("/dev/ttyUSB0", 115200, "8N1"):
        assert linux.ops[-1] == ("mode", 21, 0, [0, 0, 30, 0, 123, 123, [0, 1]])


def test_linux_preserves_modem_lines_and_closes_on_setup_error(linux: SimpleNamespace) -> None:
    linux.tty.tcgetattr = lambda _: [0, 0, linux.tty.CRTSCTS]
    with pytest.raises(OSError, match="modem"), tap._open_tap("/dev/ttyUSB0", 115200, "8N1"):
        pytest.fail()
    assert linux.ops[-1] == ("close", 21)

    def fail(*_: object) -> None:
        raise _TtyError

    linux.tty.tcgetattr = fail
    with pytest.raises(OSError, match="setup"), tap._open_tap("/dev/ttyUSB0", 115200, "8N1"):
        pytest.fail()
    assert linux.ops[-1] == ("close", 21)
