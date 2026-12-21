"""Hostile input and lossless profile properties."""

from __future__ import annotations

import json
from hypothesis import given, strategies as st

from protobench.application.connection_profiles import ChannelDraft, ConnectionProfile, Retry
from protobench.application.devices.aliases import AliasRecord, AliasRegistry, Fingerprint
from protobench.domain.devices import ChannelKind, DeviceKey
from protobench.domain.network import TcpSettings
from protobench.infrastructure import connection_json as codec

VERSION = "0.1.0.0"
NAMES = st.text(alphabet="abcXYZ0123_-", min_size=1, max_size=40)
VALUES = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.text(max_size=90),
    st.lists(st.integers(), max_size=8),
)


@given(st.binary(max_size=2048))
def test_total_parser(data: bytes) -> None:
    for parser in (codec.decode_profile, codec.decode_aliases, codec.protocol_tree):
        try:
            parser(data)
        except ValueError:
            pass


@given(NAMES, st.integers(1, 65535), st.booleans(), st.integers(1, 30000))
def test_profile_roundtrip(name: str, port: int, reconnect: bool, delay: int) -> None:
    settings = TcpSettings(port=port, auto_reconnect=reconnect)
    draft = ChannelDraft(settings, Retry(reconnect, delay))
    profile = ConnectionProfile(name, draft)
    assert codec.decode_profile(codec.encode_profile(profile, VERSION)) == (profile, False)


@given(NAMES, VALUES, st.sampled_from(("alias", "kind", "key", "first_seen", "fingerprint", "id")))
def test_alias_mutation(name: str, value: object, key: str) -> None:
    record = AliasRecord(ChannelKind.SERIAL, DeviceKey("path", "COM2"), name, Fingerprint("COM2"))
    doc = json.loads(codec.encode_aliases(AliasRegistry([record]), VERSION))
    doc["aliases"][0][key] = value
    try:
        aliases, _ = codec.decode_aliases(json.dumps(doc).encode())
    except ValueError:
        return
    assert AliasRegistry.from_json(aliases.to_json()) == aliases
