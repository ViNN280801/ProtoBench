"""A terminal request can name only a command that accepts the supplied parameters."""

import json

from hypothesis import example, given, strategies as st

from protobench.application.terminal_commands import prepare_command
from protobench.domain.devices import ChannelKind
from protobench.domain.model.types import Invalid
from unit.test_terminal_commands import PROTOCOL


@given(st.text(max_size=512))
@example('set {"raw": "0102"}')
@example('set {"raw": "\\ud800"}')
def test_arbitrary_command_line(text: str) -> None:
    try:
        prepared = prepare_command(PROTOCOL, ChannelKind.SERIAL, text)
    except Invalid:
        return
    assert prepared.command_id == "set" and prepared.size == 3
    assert prepared.params == {"raw": bytes.fromhex(json.loads(text.split(None, 1)[1])["raw"])}


@given(st.binary(min_size=2, max_size=2))
@example(b"\x00\x00")
def test_bytes_parameter_round_trip(payload: bytes) -> None:
    text = "set " + json.dumps({"raw": payload.hex()})
    prepared = prepare_command(PROTOCOL, ChannelKind.SERIAL, text)
    assert prepared.params == {"raw": payload}
