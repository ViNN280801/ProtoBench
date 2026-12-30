"""Persistence of every Serial setting through the application's settings facade."""

from __future__ import annotations

from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import (
    AnyKey,
    BoolCodec,
    ChoiceCodec,
    IntCodec,
    SettingKey,
    StrCodec,
)
from protobench_transports.serial_settings import (
    FLOW_CONTROLS,
    MAX_BAUDRATE,
    MAX_BUFFER_SIZE,
    MAX_TIMEOUT_MS,
    PARITIES,
    STOP_BITS as STOP_BIT_VALUES,
    SerialSettings,
)


def _int(name: str, default: int, minimum: int, maximum: int) -> SettingKey[int]:
    return SettingKey(name, default, IntCodec(minimum, maximum), in_profile=False)


def _bool(name: str, default: bool) -> SettingKey[bool]:
    return SettingKey(name, default, BoolCodec(), in_profile=False)


PORT = SettingKey("serial/port", "", StrCodec(512), in_profile=False)
BAUDRATE = _int("serial/baudrate", 115200, 1, MAX_BAUDRATE)
DATA_BITS = SettingKey("serial/data_bits", "8", ChoiceCodec(("5", "6", "7", "8")), in_profile=False)
PARITY = SettingKey("serial/parity", "none", ChoiceCodec(PARITIES), in_profile=False)
STOP_BITS = SettingKey("serial/stop_bits", "1", ChoiceCodec(STOP_BIT_VALUES), in_profile=False)
FLOW_CONTROL = SettingKey(
    "serial/flow_control", "none", ChoiceCodec(FLOW_CONTROLS), in_profile=False
)
INITIAL_DTR = _bool("serial/initial_dtr", True)
INITIAL_RTS = _bool("serial/initial_rts", True)
READ_TIMEOUT = _int("serial/read_timeout_ms", 100, 0, MAX_TIMEOUT_MS)
WRITE_TIMEOUT = _int("serial/write_timeout_ms", 1000, 1, MAX_TIMEOUT_MS)
INTER_BYTE_TIMEOUT = _int("serial/inter_byte_timeout_ms", 0, 0, MAX_TIMEOUT_MS)
RX_BUFFER_SIZE = _int("serial/rx_buffer_size", 4096, 1, MAX_BUFFER_SIZE)
TX_BUFFER_SIZE = _int("serial/tx_buffer_size", 4096, 1, MAX_BUFFER_SIZE)
FLUSH_ON_OPEN = _bool("serial/flush_on_open", True)
RS485_ENABLED = _bool("serial/rs485_enabled", False)
RS485_RTS_TX = _bool("serial/rs485_rts_level_for_tx", True)
RS485_RTS_RX = _bool("serial/rs485_rts_level_for_rx", False)
RS485_DELAY_BEFORE_TX = _int("serial/rs485_delay_before_tx_ms", 0, 0, MAX_TIMEOUT_MS)
RS485_DELAY_AFTER_TX = _int("serial/rs485_delay_after_tx_ms", 0, 0, MAX_TIMEOUT_MS)
RS485_LOOPBACK = _bool("serial/rs485_loopback", False)
EXCLUSIVE = _bool("serial/exclusive", True)
MIN_FRAME_GAP = _int("serial/min_frame_gap_ms", 0, 0, MAX_TIMEOUT_MS)
BYTE_DELAY = _int("serial/byte_delay_ms", 0, 0, MAX_TIMEOUT_MS)
XON_BYTE = _int("serial/xon_byte", 0x11, 0, 255)
XOFF_BYTE = _int("serial/xoff_byte", 0x13, 0, 255)
BREAK_DURATION = _int("serial/break_duration_ms", 250, 1, MAX_TIMEOUT_MS)

SERIAL_KEYS: tuple[AnyKey, ...] = (
    PORT,
    BAUDRATE,
    DATA_BITS,
    PARITY,
    STOP_BITS,
    FLOW_CONTROL,
    INITIAL_DTR,
    INITIAL_RTS,
    READ_TIMEOUT,
    WRITE_TIMEOUT,
    INTER_BYTE_TIMEOUT,
    RX_BUFFER_SIZE,
    TX_BUFFER_SIZE,
    FLUSH_ON_OPEN,
    RS485_ENABLED,
    RS485_RTS_TX,
    RS485_RTS_RX,
    RS485_DELAY_BEFORE_TX,
    RS485_DELAY_AFTER_TX,
    RS485_LOOPBACK,
    EXCLUSIVE,
    MIN_FRAME_GAP,
    BYTE_DELAY,
    XON_BYTE,
    XOFF_BYTE,
    BREAK_DURATION,
)


class SerialSettingsFacade:
    """Typed mapping between :class:`SerialSettings` and the flat facade keys."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def load(self) -> SerialSettings:
        get = self._settings.get
        inter_byte = get(INTER_BYTE_TIMEOUT)
        return SerialSettings(
            port=get(PORT),
            baudrate=get(BAUDRATE),
            data_bits=int(get(DATA_BITS)),
            parity=get(PARITY),
            stop_bits=get(STOP_BITS),
            flow_control=get(FLOW_CONTROL),
            initial_dtr=get(INITIAL_DTR),
            initial_rts=get(INITIAL_RTS),
            read_timeout_ms=get(READ_TIMEOUT),
            write_timeout_ms=get(WRITE_TIMEOUT),
            inter_byte_timeout_ms=inter_byte or None,
            rx_buffer_size=get(RX_BUFFER_SIZE),
            tx_buffer_size=get(TX_BUFFER_SIZE),
            flush_on_open=get(FLUSH_ON_OPEN),
            rs485_enabled=get(RS485_ENABLED),
            rs485_rts_level_for_tx=get(RS485_RTS_TX),
            rs485_rts_level_for_rx=get(RS485_RTS_RX),
            rs485_delay_before_tx_ms=get(RS485_DELAY_BEFORE_TX),
            rs485_delay_after_tx_ms=get(RS485_DELAY_AFTER_TX),
            rs485_loopback=get(RS485_LOOPBACK),
            exclusive=get(EXCLUSIVE),
            min_frame_gap_ms=get(MIN_FRAME_GAP),
            byte_delay_ms=get(BYTE_DELAY),
            xon_byte=get(XON_BYTE),
            xoff_byte=get(XOFF_BYTE),
            break_duration_ms=get(BREAK_DURATION),
        )

    def save(self, value: SerialSettings) -> None:
        set_ = self._settings.set
        set_(PORT, value.port)
        set_(BAUDRATE, value.baudrate)
        set_(DATA_BITS, str(value.data_bits))
        set_(PARITY, value.parity)
        set_(STOP_BITS, value.stop_bits)
        set_(FLOW_CONTROL, value.flow_control)
        set_(INITIAL_DTR, value.initial_dtr)
        set_(INITIAL_RTS, value.initial_rts)
        set_(READ_TIMEOUT, value.read_timeout_ms)
        set_(WRITE_TIMEOUT, value.write_timeout_ms)
        set_(INTER_BYTE_TIMEOUT, value.inter_byte_timeout_ms or 0)
        set_(RX_BUFFER_SIZE, value.rx_buffer_size)
        set_(TX_BUFFER_SIZE, value.tx_buffer_size)
        set_(FLUSH_ON_OPEN, value.flush_on_open)
        set_(RS485_ENABLED, value.rs485_enabled)
        set_(RS485_RTS_TX, value.rs485_rts_level_for_tx)
        set_(RS485_RTS_RX, value.rs485_rts_level_for_rx)
        set_(RS485_DELAY_BEFORE_TX, value.rs485_delay_before_tx_ms)
        set_(RS485_DELAY_AFTER_TX, value.rs485_delay_after_tx_ms)
        set_(RS485_LOOPBACK, value.rs485_loopback)
        set_(EXCLUSIVE, value.exclusive)
        set_(MIN_FRAME_GAP, value.min_frame_gap_ms)
        set_(BYTE_DELAY, value.byte_delay_ms)
        set_(XON_BYTE, value.xon_byte)
        set_(XOFF_BYTE, value.xoff_byte)
        set_(BREAK_DURATION, value.break_duration_ms)
