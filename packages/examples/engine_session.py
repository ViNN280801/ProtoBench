"""Send a command to a simulated device, decode its reply and close the session."""

from collections.abc import Callable
from threading import Event
from time import monotonic

from protobench_core import ChannelKind
from protobench_engine import ChannelState, EventKind, SessionEvent, TxStatus, make_loopback_session
from protobench_frames import Code, Command, Const, Field, Protocol, Receive, Settings
from protobench_frames.events import Rx, Tx


def main() -> None:
    protocol = Protocol(
        blocks=(Code("opcode"), Const("sample", b"\x2a")),
        commands=(Command("read", b"\x01", response=(Code("opcode"), Field("value", "u8"))),),
        settings=Settings(receive=Receive("fixed", size=2)),
    )
    session = make_loopback_session("meter")
    wake = Event()
    session.delivery.set_notifier(lambda _lane: wake.set())

    # A short, optional observer runs on the producer thread.
    records: list[SessionEvent] = []
    session.delivery.observer = records.append

    def drain_until(ready: Callable[[], bool]) -> None:
        deadline = monotonic() + 3
        while True:
            wake.clear()
            session.drain_control()
            session.drain_bulk(session.clock.monotonic_ns(), force=True)
            if ready():
                return
            remaining = deadline - monotonic()
            if remaining <= 0 or not wake.wait(remaining):
                raise TimeoutError(session.state)

    closed = Event()
    session.subscribe(frozenset({EventKind.CLOSED}), lambda _: closed.set())
    session.open()
    try:
        drain_until(lambda: session.state is ChannelState.OPEN)
        tx = session.send_manual_command(protocol, "read", {}, channel=ChannelKind.SERIAL)
        drain_until(lambda: tx.status.terminal)
        if tx.status is not TxStatus.ANSWERED:
            raise RuntimeError(tx.error)
    finally:
        session.close()
        drain_until(closed.is_set)

    for event in records:
        if isinstance(event, (Tx, Rx)):
            print(f"{event.t_ns} ns {type(event).__name__} {event.data.hex(' ')}")
    print({block.id: block.value for block in tx.decoded if block.field})


if __name__ == "__main__":
    main()
