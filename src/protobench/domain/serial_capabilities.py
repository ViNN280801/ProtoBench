"""Serial settings that pyserial can apply on each OS and endpoint kind."""

from __future__ import annotations

from dataclasses import dataclass

from protobench.domain.serial import SerialSettings


@dataclass(frozen=True, slots=True)
class Capability:
    supported: bool
    reason_key: str = ""


@dataclass(frozen=True, slots=True)
class SerialCapabilities:
    stop_bits_15: Capability
    buffers: Capability
    exclusive_false: Capability
    inter_byte_timeout: Capability
    rs485: Capability
    rs485_rts_levels: Capability
    rs485_delays: Capability
    rs485_loopback: Capability
    custom_xon_xoff: Capability
    software_rs485: bool


def capabilities_for(platform: str, port: str) -> SerialCapabilities:
    """Return static pyserial 3.5 facts; virtual endpoints have no UART or kernel RS-485."""
    windows = platform == "win32"
    linux = platform.startswith("linux")
    mac = platform == "darwin"
    native = "://" not in port
    rfc2217 = port.lower().startswith("rfc2217://")
    native_rs485 = native and (windows or linux or mac)
    software_rs485 = native and mac
    return SerialCapabilities(
        stop_bits_15=(
            Capability(True)
            if windows or rfc2217
            else Capability(False, "serial.capability.stop_bits_posix")
        ),
        buffers=(
            Capability(True)
            if windows and native
            else Capability(False, "serial.capability.buffers_windows")
        ),
        exclusive_false=(
            Capability(True)
            if not windows and native
            else Capability(False, "serial.capability.exclusive_windows")
        ),
        inter_byte_timeout=(
            Capability(True) if native else Capability(False, "serial.capability.virtual_endpoint")
        ),
        rs485=(
            Capability(True)
            if native_rs485
            else Capability(False, "serial.capability.virtual_endpoint")
        ),
        rs485_rts_levels=(
            Capability(True)
            if native and (linux or mac)
            else Capability(False, "serial.capability.rs485_rts_levels")
        ),
        rs485_delays=(
            Capability(True)
            if native and (linux or mac)
            else Capability(False, "serial.capability.rs485_delays")
        ),
        rs485_loopback=(
            Capability(True)
            if native and linux
            else Capability(False, "serial.capability.rs485_loopback")
        ),
        custom_xon_xoff=Capability(False, "serial.capability.custom_xon_xoff"),
        software_rs485=software_rs485,
    )


def serial_capability_reason(settings: SerialSettings, platform: str) -> str:
    """The first reason the current settings cannot be opened, or an empty string."""
    url_reason = _url_reason(settings.port)
    if url_reason:
        return url_reason
    caps = capabilities_for(platform, settings.port)
    if settings.stop_bits == "1.5" and not caps.stop_bits_15.supported:
        return caps.stop_bits_15.reason_key
    if not settings.exclusive and not caps.exclusive_false.supported:
        return caps.exclusive_false.reason_key
    if (settings.xon_byte != 0x11 or settings.xoff_byte != 0x13) and (
        not caps.custom_xon_xoff.supported
    ):
        return caps.custom_xon_xoff.reason_key
    if settings.inter_byte_timeout_ms is not None and not caps.inter_byte_timeout.supported:
        return caps.inter_byte_timeout.reason_key
    if not caps.buffers.supported and (
        settings.rx_buffer_size != 4096 or settings.tx_buffer_size != 4096
    ):
        return caps.buffers.reason_key
    return _rs485_reason(settings, platform, caps) if settings.rs485_enabled else ""


def _url_reason(port: str) -> str:
    if not port:
        return "serial.error.port_required"
    if "://" not in port:
        return ""
    scheme, _separator, remainder = port.partition("://")
    if scheme.lower() not in ("loop", "rfc2217", "socket"):
        return "serial.error.unsupported_url"
    if scheme.lower() == "loop" and remainder and not remainder.startswith("?"):
        return "serial.error.unsupported_url"
    return ""


def _rs485_reason(settings: SerialSettings, platform: str, caps: SerialCapabilities) -> str:
    if not caps.rs485.supported:
        return caps.rs485.reason_key
    if platform == "win32" and (
        not settings.rs485_rts_level_for_tx
        or settings.rs485_rts_level_for_rx
        or settings.rs485_delay_before_tx_ms
        or settings.rs485_delay_after_tx_ms
        or settings.rs485_loopback
    ):
        return "serial.capability.rs485_windows"
    if (
        not settings.rs485_rts_level_for_tx or settings.rs485_rts_level_for_rx
    ) and not caps.rs485_rts_levels.supported:
        return caps.rs485_rts_levels.reason_key
    if (
        settings.rs485_delay_before_tx_ms or settings.rs485_delay_after_tx_ms
    ) and not caps.rs485_delays.supported:
        return caps.rs485_delays.reason_key
    if settings.rs485_loopback and not caps.rs485_loopback.supported:
        return caps.rs485_loopback.reason_key
    return ""
