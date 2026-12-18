"""Every Serial setting has a typed facade key, a default and a safe reload."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, cast

import pytest
from support import MemoryStore

from protobench.application.settings.facade import Settings
from protobench.application.settings.keys import SettingsRegistry
from protobench.application.transport.serial_settings import (
    PORT,
    SERIAL_KEYS,
    SerialSettingsFacade,
)
from protobench.domain.serial import SerialSettings


def make_facade(values: dict[str, str] | None = None) -> tuple[SerialSettingsFacade, Settings]:
    store = MemoryStore(values)
    settings = Settings(store, SettingsRegistry(SERIAL_KEYS))
    return SerialSettingsFacade(settings), settings


def test_defaults_cover_the_whole_product_serial_model() -> None:
    facade, _settings = make_facade()
    assert facade.load() == SerialSettings()
    assert len(SERIAL_KEYS) >= 25


def test_every_setting_round_trips_through_the_facade() -> None:
    facade, settings = make_facade()
    expected = SerialSettings(
        port="rfc2217://192.0.2.10:4001",
        baudrate=123456,
        data_bits=7,
        parity="mark",
        stop_bits="2",
        flow_control="dsr_dtr",
        initial_dtr=False,
        initial_rts=False,
        read_timeout_ms=17,
        write_timeout_ms=234,
        inter_byte_timeout_ms=9,
        rx_buffer_size=8192,
        tx_buffer_size=16384,
        flush_on_open=False,
        rs485_enabled=True,
        rs485_rts_level_for_tx=False,
        rs485_rts_level_for_rx=True,
        rs485_delay_before_tx_ms=3,
        rs485_delay_after_tx_ms=4,
        rs485_loopback=True,
        exclusive=False,
        min_frame_gap_ms=5,
        byte_delay_ms=2,
        xon_byte=0x01,
        xoff_byte=0x03,
        break_duration_ms=300,
    )

    facade.save(expected)

    assert facade.load() == expected
    assert settings.profile_texts() == {}
    for key in SERIAL_KEYS:
        assert settings.has(key), key.name


def test_invalid_and_old_values_fall_back_per_key() -> None:
    facade, settings = make_facade(
        {
            "serial/baudrate": "not-a-number",
            "serial/data_bits": "9",
            "serial/parity": "invalid",
            "serial/stop_bits": "1.25",
            "serial/read_timeout_ms": "-1",
            "serial/flush_on_open": "maybe",
        }
    )

    loaded = facade.load()
    defaults = SerialSettings()
    assert loaded.baudrate == defaults.baudrate
    assert loaded.data_bits == defaults.data_bits
    assert loaded.parity == defaults.parity
    assert loaded.stop_bits == defaults.stop_bits
    assert loaded.read_timeout_ms == defaults.read_timeout_ms
    assert loaded.flush_on_open == defaults.flush_on_open
    assert settings.get(PORT) == ""


def test_zero_inter_byte_timeout_means_disabled() -> None:
    facade, _settings = make_facade()
    facade.save(replace(SerialSettings(), inter_byte_timeout_ms=0))
    assert facade.load().inter_byte_timeout_ms is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("port", "bad\npath"),
        ("baudrate", 0),
        ("data_bits", 4),
        ("parity", "bad"),
        ("stop_bits", "1.25"),
        ("flow_control", "bad"),
        ("read_timeout_ms", -1),
        ("write_timeout_ms", 0),
        ("inter_byte_timeout_ms", -1),
        ("rx_buffer_size", 0),
        ("tx_buffer_size", -1),
        ("rs485_delay_before_tx_ms", -1),
        ("rs485_delay_after_tx_ms", -1),
        ("min_frame_gap_ms", -1),
        ("byte_delay_ms", -1),
        ("xon_byte", 256),
        ("xoff_byte", -1),
        ("break_duration_ms", 0),
    ],
)
def test_domain_rejects_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        replace(SerialSettings(), **cast(Any, {field: value}))
