"""Command validation and terminal transaction lifetime."""

import pytest

from protobench.application.terminal_commands import prepare_command
from protobench.domain.devices import ChannelKind
from protobench.domain.model.layout import Code, Field, Payload
from protobench.domain.model.protocol import Command, Parameter, Protocol
from protobench.domain.model.types import Invalid
from protobench.domain.transport import TransactionDone, TxStatus
from unit.test_channel_session import make_session

PROTOCOL = Protocol(
    (Code("code"), Payload("payload")),
    (
        Command(
            "set",
            b"\x01",
            payload=(Field("value", "bytes", param="raw", size=2),),
            params=(Parameter("raw", "bytes"),),
            await_mode="none",
        ),
        Command("alarm", b"\x02", direction="unsolicited"),
    ),
)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "set",
        "set {",
        'set {"raw": "1234", "raw": "5678"}',
        'set {"raw": "AX"}',
        'set {"raw": "1234", "extra": true}',
        'set {"raw": ["1234"]}',
        'set {"raw": null}',
        'set {"raw": NaN}',
        'set {"raw": 1e999}',
        "alarm",
        "unknown",
        "set " + "[" * 2000,
        "set " + " " * 40000,
    ],
)
def test_invalid_terminal_input_never_builds_a_request(text: str) -> None:
    with pytest.raises(Invalid):
        prepare_command(PROTOCOL, ChannelKind.SERIAL, text)


def test_manual_command_sends_bytes_and_releases_on_success_and_failure() -> None:
    session, worker, _ = make_session()
    request = prepare_command(PROTOCOL, ChannelKind.SERIAL, 'set {"raw":"A001"}')
    assert request.size == 3
    session.open()
    session.drain_control()
    with pytest.raises(Invalid):
        session.send_manual_command(PROTOCOL, "unknown", {}, channel=ChannelKind.SERIAL)
    assert bool(session.manual_allowed) and not worker.requests
    tx = session.send_manual_command(
        PROTOCOL, request.command_id, request.params, channel=ChannelKind.SERIAL
    )
    assert not bool(session.manual_allowed)
    assert worker.requests[0].data == b"\x01\xa0\x01"
    worker.emit(TransactionDone(tx.tx_id, TxStatus.SENT))
    session.drain_control()
    assert session.manual_allowed
