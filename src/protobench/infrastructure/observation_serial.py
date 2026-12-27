"""Receive copies from the isolated monitor outputs of a serial hardware TAP.

Only the adapter inputs explicitly chosen by the operator may be configured.
The OS cannot tell a monitor cable from the working instrument cable. Never
attach this reader directly to a live instrument. Some drivers assert modem
lines on open even on read-only handles.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, ExitStack, contextmanager
import ctypes
import errno
from importlib import import_module
import os
from pathlib import Path
import re
import stat
import sys
from threading import Event
import time
from types import ModuleType

from protobench.application.devices.device_list import natural_key
from protobench.application.exchange import Record
from protobench.domain.devices import ChannelKind, clean_text
from protobench.domain.serial import MAX_BAUDRATE
from protobench.infrastructure.discovery.serial_ports import pyserial_comports

_PLATFORM = sys.platform
_WINDOWS_PORT = re.compile(r"COM[1-9][0-9]{0,4}")
_LOCAL_BUSES = ("USB ", "USB\\", "FTDIBUS\\", "PCI\\", "ACPI\\", "PCMCIA\\")
_LINUX_PORT = re.compile(r"/dev/tty(?:S|USB|XRUSB|ACM|AMA|AP)[0-9]{1,6}")
_CHUNK = 16384
type _Read = Callable[[], bytes]


def _physical(name: str) -> bool:
    if _PLATFORM == "win32":
        return _WINDOWS_PORT.fullmatch(name) is not None
    return _PLATFORM == "linux" and _LINUX_PORT.fullmatch(name) is not None


def _check_win(api: ModuleType, ok: object) -> None:
    if ok:
        return
    code = int(api.GetLastError())
    if code in (2, 3, 1167):
        raise FileNotFoundError("monitor port unavailable")
    if code in (5, 32):
        raise PermissionError("monitor port busy or access denied")
    raise OSError(f"serial monitor error {code}")


def _windows_reader(api: ModuleType, handle: int, baud: int, framing: str) -> _Read:
    state = api.DCB()
    state.DCBlength = ctypes.sizeof(state)
    _check_win(api, api.GetCommState(handle, ctypes.byref(state)))
    if state.fDtrControl > 1 or state.fRtsControl > 1:
        raise OSError("automatic modem control on monitor input")
    state.BaudRate = baud
    state.ByteSize = int(framing[0])
    state.Parity = "NOE".index(framing[1])
    state.StopBits = api.ONESTOPBIT if framing[2] == "1" else api.TWOSTOPBITS
    state.fBinary = 1
    state.fParity = int(framing[1] != "N")
    state.fInX = state.fOutX = state.fNull = state.fErrorChar = state.fDsrSensitivity = 0
    _check_win(api, api.SetCommState(handle, ctypes.byref(state)))
    # MAXDWORD with zero total timeouts returns the bytes already available.
    timeout = api.COMMTIMEOUTS()
    timeout.ReadIntervalTimeout = api.MAXDWORD
    _check_win(api, api.SetCommTimeouts(handle, ctypes.byref(timeout)))
    data = ctypes.create_string_buffer(_CHUNK)
    count, errors = ctypes.c_ulong(), ctypes.c_ulong()
    status = api.COMSTAT()

    def read() -> bytes:
        _check_win(api, api.ClearCommError(handle, ctypes.byref(errors), ctypes.byref(status)))
        if errors.value:
            raise OSError("serial input error or overrun")
        if not status.cbInQue:
            return b""
        _check_win(api, api.ReadFile(handle, data, _CHUNK, ctypes.byref(count), None))
        if count.value > len(data):
            raise OSError("invalid serial byte count")
        return ctypes.string_at(data, count.value)

    return read


@contextmanager
def _windows(api: ModuleType, name: str, baud: int, framing: str) -> Generator[_Read]:
    # Reuse pyserial's native bindings only. Serial.open requests write access
    # and sets DTR/RTS, neither of which is appropriate on a receive-only TAP.
    handle = api.CreateFile(
        "\\\\.\\" + name,
        api.GENERIC_READ,
        0,
        None,
        api.OPEN_EXISTING,
        api.FILE_ATTRIBUTE_NORMAL,
        None,
    )
    _check_win(api, handle != api.INVALID_HANDLE_VALUE)
    try:
        yield _windows_reader(api, handle, baud, framing)
    finally:
        _check_win(api, api.CloseHandle(handle))


def _busy(name: str) -> bool:
    """Check visible open descriptors and conventional serial lockfiles on Linux."""
    if Path("/run/lock", "LCK.." + Path(name).name).exists():
        return True
    for descriptor in Path("/proc").glob("[0-9]*/fd/*"):
        try:
            if os.readlink(descriptor) == name:
                return True
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return False


def _set_linux_mode(tty: ModuleType, fd: int, speed: int, framing: str) -> None:
    attrs = tty.tcgetattr(fd)
    if attrs[2] & tty.CRTSCTS:
        raise OSError("automatic modem control on monitor input")
    attrs[0] = attrs[1] = attrs[3] = 0
    cmspar = getattr(tty, "CMSPAR", 1 << 30)  # Linux mark/space parity bit
    flags = attrs[2] & ~(tty.CSIZE | tty.PARENB | tty.PARODD | tty.CSTOPB | cmspar)
    flags |= tty.CLOCAL | tty.CREAD | (tty.CS8 if framing[0] == "8" else tty.CS7)
    if framing[1] != "N":
        flags |= tty.PARENB
    if framing[1] == "O":
        flags |= tty.PARODD
    if framing[2] == "2":
        flags |= tty.CSTOPB
    attrs[2] = flags
    attrs[4] = attrs[5] = speed
    attrs[6][tty.VMIN] = 1
    attrs[6][tty.VTIME] = 0
    tty.tcsetattr(fd, tty.TCSANOW, attrs)


def _linux_fd(name: str) -> int:
    flags = os.O_RDONLY
    for key in ("O_NONBLOCK", "O_NOCTTY", "O_NOFOLLOW"):
        flags |= int(getattr(os, key))
    try:
        return os.open(name, flags)
    except OSError as error:
        if error.errno == errno.EBUSY:
            raise PermissionError("monitor input busy") from error
        if error.errno in (errno.ENODEV, errno.ENXIO):
            raise FileNotFoundError("monitor input removed") from error
        raise


def _linux_module(name: str) -> ModuleType:
    # Keep platform-only imports out of the generator compiled on Windows.
    return import_module(name)


@contextmanager
def _linux(name: str, baud: int, framing: str) -> Generator[_Read]:
    tty = _linux_module("termios")
    lock = _linux_module("fcntl")
    speed = getattr(tty, f"B{baud}", None)
    if speed is None:
        raise ValueError("unsupported speed")
    before = os.lstat(name)
    if not stat.S_ISCHR(before.st_mode) or _busy(name):
        raise PermissionError("expected unused monitor input")
    fd = _linux_fd(name)
    try:
        if not os.path.samestat(before, os.fstat(fd)):
            raise FileNotFoundError("monitor input changed")
        try:
            lock.flock(fd, lock.LOCK_EX | lock.LOCK_NB)
            lock.ioctl(fd, tty.TIOCEXCL)
        except BlockingIOError as error:
            raise PermissionError("monitor input busy") from error
        try:
            _set_linux_mode(tty, fd, speed, framing)
        except tty.error as error:
            raise OSError("monitor setup failed") from error

        def read() -> bytes:
            try:
                data = os.read(fd, _CHUNK)
            except BlockingIOError:
                return b""
            if not data:
                raise OSError("monitor input disconnected")
            return data

        yield read
    finally:
        os.close(fd)


class SerialTap:
    def __init__(
        self, load_serial: Callable[[], ModuleType], load_ports: Callable[[], ModuleType]
    ) -> None:
        self._load_serial = load_serial
        self._load_ports = load_ports

    def ports(self) -> tuple[tuple[str, str], ...]:
        """Enumerate local serial devices without probing or opening any port."""
        if _PLATFORM not in ("win32", "linux"):
            return ()
        choices: dict[str, str] = {}
        for port in pyserial_comports(self._load_ports)():
            # Exclude Bluetooth COM profiles because opening one can initiate a connection.
            hardware = clean_text(port.hwid)
            if _PLATFORM == "win32" and not hardware.upper().startswith(_LOCAL_BUSES):
                continue
            if _physical(port.device):
                details = (port.device, clean_text(port.description), hardware)
                choices[port.device] = " · ".join(
                    dict.fromkeys(v for v in details if v and v != "n/a")
                )
        return tuple((name, choices[name]) for name in sorted(choices, key=natural_key))

    def _open_tap(self, name: str, baud: int, framing: str) -> AbstractContextManager[_Read]:
        if _PLATFORM == "win32":
            return _windows(self._load_serial().win32, name, baud, framing)
        if _PLATFORM == "linux":
            return _linux(name, baud, framing)
        raise OSError("serial monitor unsupported")

    def run(
        self,
        rx: str,
        tx: str,
        baud: int,
        framing: str,
        emit: Callable[[Record], None],
        stopped: Event,
    ) -> None:
        """Read each selected output once per turn, timestamped at host receipt."""
        if rx == tx or type(baud) is not int or not 1 <= baud <= MAX_BAUDRATE:
            raise ValueError("expected dedicated monitor inputs and a positive baud rate")
        if not re.fullmatch("[78][NEO][12]", framing):
            raise ValueError("invalid framing")
        if stopped.is_set():
            return
        selected = [(direction, port) for direction, port in (("rx", rx), ("tx", tx)) if port]
        if not all(_physical(name) for _, name in selected):
            raise ValueError("expected local serial ports")
        available = dict(self.ports())
        if any(name not in available for _, name in selected):
            raise FileNotFoundError("missing monitor input")
        with ExitStack() as stack:
            readers: list[tuple[str, str, _Read]] = []
            for direction, name in selected:
                if stopped.is_set():
                    return
                read = stack.enter_context(self._open_tap(name, baud, framing))
                readers.append((direction, name, read))
            if not stopped.is_set():
                _receive(readers, emit, stopped)


def _receive(
    readers: list[tuple[str, str, _Read]], emit: Callable[[Record], None], stopped: Event
) -> None:
    seq = 1
    start = previous = time.monotonic_ns()
    ready = Record(
        "", seq, start, time.time_ns(), ChannelKind.SERIAL, "event", event="observation.ready"
    )
    emit(ready)
    while not stopped.is_set():
        idle = True
        for direction, name, read in readers:
            if stopped.is_set():
                return
            raw = read()
            if raw:
                idle = False
                now = time.monotonic_ns()
                seq += 1
                emit(
                    Record(
                        "",
                        seq,
                        now,
                        time.time_ns(),
                        ChannelKind.SERIAL,
                        direction,
                        raw,
                        local=name,
                        elapsed=now - start,
                        delta=now - previous,
                    )
                )
                previous = now
        if idle:
            stopped.wait(0.002)
