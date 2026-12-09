"""Fuzzing the parsers of OS data from device discovery (quality gates 1.1).

Every parser takes text or bytes that come from firmware, the kernel or a settings file;
none may raise on any input, and the alias registry text must round-trip.
"""

from __future__ import annotations

import json

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from protobench.application.devices.aliases import (
    AliasFormatError,
    AliasRegistry,
    Fingerprint,
)
from protobench.application.devices.endpoints import parse_endpoint
from protobench.domain.devices import (
    TIER_ORDER,
    ChannelKind,
    DeviceKey,
    clean_text,
    is_global_mac,
    normalise_mac,
    usb_keys,
)
from protobench.infrastructure.discovery.hid_linux import first_usage
from protobench.infrastructure.discovery.network import has_raw_capability
from protobench.infrastructure.discovery.serial_ports import split_location
from protobench.infrastructure.discovery.sysfs import parse_hex, parse_int, parse_uevent
from protobench.infrastructure.discovery.usb_descriptors import parse_descriptors
from protobench.infrastructure.discovery.usb_ids import parse_usb_ids

pytestmark = pytest.mark.fuzz


@given(st.binary(max_size=600))
@example(b"\x12\x01" + bytes(16) + b"\x09\x02" + bytes(7) + b"\x00\x05")
@example(b"\x12\x01" + bytes(16) + b"\x07\x05\x81\x02\x40\x00\x00")
def test_descriptor_parser_never_raises(data: bytes) -> None:
    parsed = parse_descriptors(data)
    if parsed is not None:
        assert 0 <= parsed.vid <= 0xFFFF
        for config in parsed.configurations:
            for intf in config.interfaces:
                for ep in intf.endpoints:
                    assert ep.direction in ("in", "out")
                    assert ep.max_packet <= 0x07FF


@given(st.binary(max_size=300))
@example(b"\xfe\xff")
@example(b"\x07")
def test_report_descriptor_never_raises(data: bytes) -> None:
    usage = first_usage(data)
    if usage is not None:
        assert 0 <= usage[0] <= 0xFFFF and 0 <= usage[1] <= 0xFFFFFFFF


@given(st.lists(st.text(max_size=80), max_size=40))
def test_usb_ids_parser_never_raises(lines: list[str]) -> None:
    table = parse_usb_ids(lines)
    for vendor, (name, products) in table.items():
        assert 0 <= vendor <= 0xFFFF and len(name) <= 200
        assert all(0 <= p <= 0xFFFF for p in products)


@given(st.lists(st.text(max_size=80), max_size=300))
def test_uevent_parser(lines: list[str]) -> None:
    result = parse_uevent(lines)
    assert len(result) <= 256
    assert all(k.isupper() or k.replace("_", "").isalnum() for k in result)


@given(st.text(max_size=40))
@example("0x")
@example("ffffffff")
def test_number_parsers(text: str) -> None:
    hex_value = parse_hex(text)
    assert hex_value is None or 0 <= hex_value <= 0xFFFFFFFF
    int_value = parse_int(text)
    assert int_value is None or abs(int_value) < 10**12


@given(st.text(max_size=60))
@example("1-2.3:1.0")
@example(":")
def test_split_location(text: str) -> None:
    port, interface = split_location(text)
    assert isinstance(port, str)
    assert interface is None or interface >= 0


@given(st.text(max_size=200))
def test_capabilities_text(text: str) -> None:
    assert has_raw_capability(text) in (True, False)


@given(st.one_of(st.text(max_size=100), st.binary(max_size=100), st.none(), st.integers()))
def test_clean_text_is_one_printable_line(value: object) -> None:
    text = clean_text(value, limit=50)
    assert len(text) <= 50
    assert not any(ord(c) < 0x20 or ord(c) == 0x7F for c in text)
    assert text == text.strip()


@given(st.text(max_size=30))
@example("AA-BB-CC-DD-EE-FF")
def test_mac_functions(text: str) -> None:
    mac = normalise_mac(text)
    assert mac == "" or len(mac) == 17
    if is_global_mac(text):
        assert mac and not int(mac[:2], 16) & 3


@given(st.text(max_size=60))
@example("[::1]:65535")
def test_parse_endpoint(text: str) -> None:
    parsed = parse_endpoint(text)
    if parsed is not None:
        assert parsed[0] and 0 < parsed[1] < 65536


@given(
    st.integers(0, 0xFFFF),
    st.integers(0, 0xFFFF),
    st.text(max_size=40),
    st.one_of(st.none(), st.integers(0, 255)),
    st.text(max_size=40),
    st.text(max_size=40),
)
def test_usb_keys_always_valid(
    vid: int, pid: int, serial: str, interface: int | None, location: str, path: str
) -> None:
    clean_location = clean_text(location)
    clean_path = clean_text(path)
    keys = usb_keys(
        vid, pid, serial=serial, interface=interface, location=clean_location, path=clean_path
    )
    assert [k.rank for k in keys] == sorted(k.rank for k in keys)


@given(
    st.one_of(
        st.text(max_size=300),
        st.recursive(
            st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=20)),
            lambda children: st.one_of(
                st.lists(children, max_size=5),
                st.dictionaries(st.text(max_size=12), children, max_size=6),
            ),
            max_leaves=30,
        ).map(json.dumps),
    )
)
@example('{"format":1,"aliases":[{"kind":"serial","tier":"path","key":"/dev/x","alias":"a"}]}')
def test_alias_registry_text_never_crashes(text: str) -> None:
    try:
        registry = AliasRegistry.from_json(text)
    except AliasFormatError:
        return
    assert AliasRegistry.from_json(registry.to_json()) == registry


key_values = st.text(
    st.characters(min_codepoint=0x20, max_codepoint=0x24FF), min_size=1, max_size=40
)
records = st.lists(
    st.tuples(
        st.sampled_from(list(ChannelKind)),
        st.sampled_from(TIER_ORDER),
        key_values,
        st.text(st.characters(min_codepoint=0x21, max_codepoint=0x24FF), min_size=1, max_size=30),
        st.integers(0, 2**40 - 1),
        key_values,
    ),
    max_size=12,
)


@given(records)
@example([(ChannelKind.SERIAL, "serial", "0", "0", 0, "\x7f")])
@example([(ChannelKind.SERIAL, "path", "\x85", "0", 0, "0")])
def test_alias_registry_round_trip(
    items: list[tuple[ChannelKind, str, str, str, int, str]],
) -> None:
    registry = AliasRegistry()
    for kind, tier, value, alias, now, name in items:
        try:
            key = DeviceKey(tier, value.strip() or "k")  # type: ignore[arg-type]
            registry = registry.with_alias(kind, key, alias, Fingerprint(system_name=name), now)
        except ValueError:
            continue
    assert AliasRegistry.from_json(registry.to_json()) == registry
