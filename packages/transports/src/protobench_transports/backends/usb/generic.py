"""PyUSB adapter. Only the worker claims interfaces or changes device state."""

from __future__ import annotations

import time
from collections.abc import Callable
from types import ModuleType
from typing import Any

from protobench_transports.backends.drivers import bundled_libusb, load_usb
from protobench_transports.location import UsbLocation
from protobench_transports.ports import WriteNotStarted
from protobench_transports.devices import DeviceInfo, DeviceKey, ScanResult
from protobench_transports.network import RequestError
from protobench_transports.transport import Chunk
from protobench_transports.usb_settings import UsbSettings
from protobench_transports.backends.native import same_usb_serial
from protobench_transports.backends.usb.base import (
    DeviceBackend,
    PartialUsbWrite,
    UsbError,
    timed_out,
    timeout_ms,
)


class UsbBackend(DeviceBackend):
    def __init__(
        self,
        settings: UsbSettings,
        selected: DeviceInfo,
        scan: Callable[[], ScanResult],
        platform: str,
        load: Callable[[], ModuleType] = load_usb,
        backend: Callable[[], object | None] = bundled_libusb,
        *,
        key: DeviceKey | None = None,
        location: UsbLocation | None = None,
    ) -> None:
        super().__init__(selected, scan, platform, key, location)
        self.settings = settings
        self.datagram = settings.transfer != "bulk"
        self._load = load
        self._backend = backend
        self._dev: Any = None
        self._util: Any = None
        self._claimed = self._detached = False
        self._serial_verified = False

    def open(self) -> None:
        cfg = self.settings
        if reason := cfg.reason(self.platform):
            raise UsbError(reason)
        with self.driver(generic=True):
            selected = self.resolve(claim=True)
            try:
                self.check()
                usb: Any = self._load()
                self.check()
                backend = self._backend()
                self.check()
                if backend is None:
                    raise UsbError("usb.error.library")
                devices = usb.core.find(
                    find_all=True,
                    backend=backend,
                    idVendor=int(selected.prop("vid"), 16),
                    idProduct=int(selected.prop("pid"), 16),
                )
                matches = [
                    d
                    for d in devices
                    if str(d.bus) == selected.prop("bus")
                    and str(d.address) == selected.prop("address")
                ]
                if len(matches) != 1:
                    raise UsbError("usb.error.missing", permanent=False)
                self._dev = dev = matches[0]
                self._util = usb.util
                self.reply = None
                self.check()
                self._verify_port(dev, selected)
                self._check_identity()
                self._configure(dev)
            except Exception:
                self.close()
                raise

    def _verify_port(self, dev: Any, selected: DeviceInfo) -> None:
        ports = getattr(dev, "port_numbers", None)
        if (
            self.key
            and self.key.tier == "location"
            and (not ports or not selected.prop("port_path"))
        ):
            raise UsbError("usb.error.missing", permanent=False)
        if ports and selected.prop("port_path"):
            path = f"{dev.bus}-" + ".".join(str(p) for p in ports)
            if path != selected.prop("port_path"):
                raise UsbError("usb.error.missing", permanent=False)

    def _check_identity(self) -> None:
        """Check evidence learned while a native call was blocked, before the next action."""
        self.check()
        lease = self.lease
        if self._serial_verified or lease is None:
            return
        # The selection only gains evidence. Read its immutable snapshot before driver I/O.
        serial = lease.info.prop("serial_number")
        if serial:
            observed = str(self._dev.serial_number or "").strip()
            self.check()
            if not same_usb_serial(serial, observed, self.platform):
                raise UsbError("usb.error.missing", permanent=False)
            self._serial_verified = True

    def _configure(self, dev: Any) -> None:
        cfg = self.settings
        configs = [c for c in dev if c.bConfigurationValue == cfg.configuration]
        interfaces = [i for c in configs for i in c if i.bInterfaceNumber == cfg.interface]
        alternate = [i for i in interfaces if i.bAlternateSetting == cfg.alternate]
        if len(alternate) != 1:
            raise UsbError("usb.error.interface")
        if cfg.transfer != "control":
            endpoints = {e.bEndpointAddress: e.bmAttributes & 3 for e in alternate[0]}
            required = 2 if cfg.transfer == "bulk" else 3
            if any(endpoints.get(ep) != required for ep in (cfg.endpoint_out, cfg.endpoint_in)):
                raise UsbError("usb.error.endpoints")
        self._check_identity()
        try:
            active = dev.get_active_configuration().bConfigurationValue
        except Exception as exc:
            # PyUSB reports an unconfigured device with USBError and no errno.
            if getattr(exc, "strerror", str(exc)) != "Configuration not set":
                raise
            active = None
        self._check_identity()
        if cfg.detach and active is not None:
            bound = dev.is_kernel_driver_active(cfg.interface)
            self._check_identity()
            if bound:
                # An interface number belongs to one configuration only.
                if active != cfg.configuration:
                    raise UsbError("usb.error.configuration")
                dev.detach_kernel_driver(cfg.interface)
                self._detached = True
        self._check_identity()
        if active != cfg.configuration:
            dev.set_configuration(cfg.configuration)
        self._check_identity()
        self._util.claim_interface(dev, cfg.interface)
        self._claimed = True
        self._check_identity()
        if cfg.alternate or len(interfaces) > 1:
            dev.set_interface_altsetting(interface=cfg.interface, alternate_setting=cfg.alternate)
            self._check_identity()

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        cfg = self.settings
        if cfg.transfer == "control":
            return self.pending(timeout_s)
        if timeout_s <= 0:
            return None
        with self.driver():
            self._check_identity()
            try:
                data = self._dev.read(
                    cfg.endpoint_in,
                    min(max_bytes, cfg.max_packet),
                    timeout=timeout_ms(timeout_s, min(100, cfg.timeout_ms)),
                )
            except Exception as exc:
                if timed_out(exc):
                    return None
                raise
            return Chunk(bytes(data))

    def write(self, data: bytes, timeout_s: float) -> int:
        if timeout_s <= 0:
            raise RequestError("usb.error.timeout")
        return self.write_interruptible(data, timeout_s, lambda: False)

    def write_interruptible(
        self, data: bytes, timeout_s: float, cancelled: Callable[[], bool]
    ) -> int:
        started = time.monotonic()
        cfg = self.settings

        def budget() -> int:
            stopped = cancelled() or self.cancelled.is_set()
            # Subtract elapsed time first so a coarse clock cannot inflate the timeout.
            left = timeout_s - (time.monotonic() - started)
            if stopped or left <= 0:
                raise WriteNotStarted(cancelled=stopped)
            return timeout_ms(left, cfg.timeout_ms)

        def dispatch_timeout() -> int:
            if not self._serial_verified:
                budget()
                self._check_identity()
            return budget()

        with self.driver():
            if cfg.transfer == "control":
                args = (cfg.request_type, cfg.request, cfg.value, cfg.index)
                if cfg.request_type & 128:
                    if data:
                        raise RequestError("usb.error.empty")
                    result = self._dev.ctrl_transfer(*args, cfg.length, timeout=dispatch_timeout())
                    self.reply = Chunk(bytes(result))
                    return 0
                if len(data) != cfg.length:
                    raise RequestError("usb.error.length")
                count = self._dev.ctrl_transfer(*args, data, timeout=dispatch_timeout())
            else:
                count = self._dev.write(cfg.endpoint_out, data, timeout=dispatch_timeout())
            if count != len(data):
                raise PartialUsbWrite(data[:count] if 0 < count < len(data) else b"")
            return len(data)

    def close(self) -> None:
        self._serial_verified = False
        lease = self.take_lease()
        dev, self._dev = self._dev, None
        if dev is None:
            if lease is not None:
                lease.release()
            return
        interface = self.settings.interface
        try:
            if self._claimed:
                self._util.release_interface(dev, interface)
            if self._detached:
                # PyUSB caches get_active_configuration(). Ask the device directly
                # with standard GET_CONFIGURATION and a bounded cleanup timeout.
                active = dev.ctrl_transfer(
                    0x80, 0x08, 0, 0, 1, timeout=min(self.settings.timeout_ms, 100)
                )
                if len(active) != 1 or active[0] != self.settings.configuration:
                    raise UsbError("usb.error.restore")
                dev.attach_kernel_driver(interface)
        except Exception as exc:
            if self._detached:
                raise UsbError("usb.error.restore") from exc
            raise
        finally:
            self._claimed = self._detached = False
            self._util.dispose_resources(dev)
            if lease is not None:
                lease.release()
