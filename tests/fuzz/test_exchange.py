from hypothesis import given, strategies as st
from protobench.domain.terminal import CommandLine


@given(st.binary())
def test_terminal_roundtrip(data: bytes) -> None:
    assert CommandLine("hex", data.hex()).data() == data
    assert CommandLine("text", "".join(f"\\x{b:02X}" for b in data)).data() == data


@given(st.text(), st.sampled_from(("hex", "text")))
def test_arbitrary_input(text: str, mode: str) -> None:
    try:
        result = CommandLine(mode, text).data()
    except ValueError:
        return
    assert len(result) <= len(text) * 4


@given(st.binary(), st.booleans(), st.sampled_from(("tcp_client", "udp", "ethernet", "serial")))
def test_capture(data: bytes, incoming: bool, channel: str) -> None:
    from protobench.application.exchange import Record
    from protobench.domain.devices import ChannelKind
    from protobench.infrastructure.pcapng import packet

    r = Record(
        "s1",
        1,
        0,
        0,
        ChannelKind(channel),
        "rx" if incoming else "tx",
        data,
        "127.0.0.1:1",
        "127.0.0.1:2",
    )
    try:
        wire = packet(r)
    except ValueError:
        assert channel == "serial" or (channel == "ethernet" and len(data) < 14)
        return
    assert data in wire
