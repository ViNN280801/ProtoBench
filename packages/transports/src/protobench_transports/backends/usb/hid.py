"""HID reports. The payload boundary excludes the report ID, including padding ID zero."""

from __future__ import annotations

import time
from collections.abc import Callable
from types import ModuleType
from typing import Any

from protobench_transports.backends.drivers import load_hid
from protobench_transports.backends.native import run_native
from protobench_transports.devices import DeviceInfo, DeviceKey, ScanResult
from protobench_transports.network import RequestError
from protobench_transports.transport import Chunk
from protobench_transports.usb_settings import HidSettings
from protobench_transports.backends.usb.base import (
    DeviceBackend,
    PartialUsbWrite,
    UsbError,
    timeout_ms,
)
from protobench_transports.backends.usb.hidraw import Hidraw


class HidBackend(DeviceBackend):
    datagram = True

    def __init__(
        self,
        settings: HidSettings,
        selected: DeviceInfo,
        scan: Callable[[], ScanResult],
        platform: str,
        load: Callable[[], ModuleType] = load_hid,
        *,
        key: DeviceKey | None = None,
    ) -> None:
        super().__init__(selected, scan, platform, key)
        self.settings = settings
        self._load = load
        self._dev: Any = None
        self._transmitted = b""

    def open(self) -> None:
        with self.driver():
            info = self.resolve(claim=True)
            self.reply = None
            try:
                self.check()
                if self.platform == "linux":
                    self._dev = Hidraw(info)
                    if self.resolve().open_target != info.open_target:
                        raise UsbError("usb.error.missing", permanent=False)
                else:
                    module: Any = self._load()
                    self.check()
                    self._dev = module.device()
                    self.check()
                    self._dev.open_path(info.open_target.encode())
                    self.check()
                    if info.prop("serial_number") and self.key:
                        if self._dev.get_serial_number_string() != info.prop("serial_number"):
                            raise UsbError("usb.error.missing", permanent=False)
                self.check()
            except Exception:
                self.close()
                raise

    def read(self, max_bytes: int, timeout_s: float) -> Chunk | None:
        cfg = self.settings
        if cfg.report == "feature":
            return self.pending(timeout_s)
        if timeout_s <= 0:
            return None
        with self.driver():
            # Read beyond the configured length so oversized reports cannot masquerade as valid.
            data = bytes(self._dev.read(4096, timeout_ms(timeout_s, 100)))
            if not data or (cfg.report_id and data[0] != cfg.report_id):
                return None
            payload = data[1:] if cfg.report_id else data
            if len(payload) > min(max_bytes, cfg.report_length):
                raise UsbError("usb.error.report_length")
            return Chunk(payload)

    def transmitted_frame(self) -> bytes:
        return self._transmitted

    def write(self, data: bytes, timeout_s: float) -> int:
        return self.write_interruptible(data, timeout_s, lambda: False)

    def write_interruptible(
        self, data: bytes, timeout_s: float, cancelled: Callable[[], bool]
    ) -> int:
        deadline = time.monotonic() + timeout_s
        cfg = self.settings
        if timeout_s <= 0:
            raise RequestError("usb.error.timeout")
        if cfg.report == "input":
            raise RequestError("usb.error.input")
        if len(data) > cfg.report_length:
            raise RequestError("usb.error.report_length")
        report = bytes([cfg.report_id]) + data.ljust(cfg.report_length, b"\0")
        with self.driver():
            result = self._transfer(report, not data, deadline, cancelled)
            if isinstance(result, bytes):
                if not result or result[0] != cfg.report_id or len(result) > len(report):
                    raise UsbError("usb.error.report_length")
                self.reply = Chunk(result[1:])
                self._transmitted = b""
                return 0
            # Zero is an API placeholder on unnumbered reports.
            start = 0 if cfg.report_id else 1
            if result != len(report):
                raise PartialUsbWrite(report[start:result] if start < result < len(report) else b"")
            self._transmitted = report[start:]
            return len(data)

    def _transfer(
        self, report: bytes, empty: bool, deadline: float, cancelled: Callable[[], bool]
    ) -> int | bytes:
        # hidapi writes and feature calls have no timeout argument. A native
        # operation owns the handle until completion, including on abandonment.
        cfg = self.settings
        dev = self._dev

        def transfer() -> int | bytes:
            if cfg.report == "feature":
                if empty:
                    return bytes(dev.get_feature_report(cfg.report_id, len(report)))
                return int(dev.send_feature_report(report))
            return int(dev.write(report))

        def abandon() -> Callable[[], None]:
            self._dev = None
            lease = self.take_lease()

            def finalize() -> None:
                dev.close()
                if lease is not None:
                    lease.release()

            return finalize

        return run_native(
            transfer,
            deadline,
            lambda: cancelled() or self.cancelled.is_set(),
            abandon,
            "usb.error.uncertain",
        )

    def close(self) -> None:
        lease = self.take_lease()
        dev, self._dev = self._dev, None
        if dev is not None:
            dev.close()
        if lease is not None:
            lease.release()
