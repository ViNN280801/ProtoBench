"""Channels can execute and decode commands with or without an event sink."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Event
from time import monotonic
import unittest

from protobench_core import ChannelKind
from protobench_engine import (
    ChannelSession,
    ChannelState,
    EventKind,
    Transaction,
    TxStatus,
    make_loopback_session,
)
from protobench_frames import Code, Command, Field, Match, Protocol, Receive, ReceivePlan, Settings
from protobench_frames.events import Frame, Rx, SessionEvent, TransactionDone, Tx
from protobench_transports import Echo, Faults
from protobench_transports.simulator import Silent


class SessionTests(unittest.TestCase):
    def _drain(self, session: ChannelSession, wake: Event, ready: Callable[[], bool]) -> None:
        deadline = monotonic() + 3
        while True:
            wake.clear()
            session.drain_control()
            session.drain_bulk(session.clock.monotonic_ns(), force=True)
            if ready():
                return
            remaining = deadline - monotonic()
            self.assertGreater(remaining, 0, session.state)
            self.assertTrue(wake.wait(remaining), session.state)

    def _wait_done(self, session: ChannelSession, wake: Event, tx: Transaction) -> None:
        done = Event()
        tx.on_done(lambda _: done.set())
        self._drain(session, wake, done.is_set)

    @contextmanager
    def _open(self, session: ChannelSession) -> Generator[Event]:
        wake = Event()
        session.delivery.set_notifier(lambda _lane: wake.set())
        self.assertIs(session.state, ChannelState.CLOSED)
        session.open()
        try:
            self._drain(session, wake, lambda: session.state is ChannelState.OPEN)
            yield wake
        finally:
            # Wait for the final event before reusing the session with a new worker.
            closed = Event()
            unsubscribe = session.subscribe(frozenset({EventKind.CLOSED}), lambda _: closed.set())
            try:
                session.close()
                self._drain(session, wake, closed.is_set)
                self.assertIs(session.state, ChannelState.CLOSED)
            finally:
                unsubscribe()

    def test_echo_command_with_and_without_observer(self) -> None:
        command = Command("read", b"*", response=(Field("result", "u8"),), match=Match("next"))
        protocol = Protocol(
            (Code("command"),), (command,), Settings(receive=Receive("fixed", size=1))
        )
        for observe in (False, True):
            with self.subTest(observe=observe):
                session = make_loopback_session("meter")
                events: list[SessionEvent] = []
                if observe:
                    session.delivery.observer = events.append

                with self._open(session) as wake:
                    tx = session.send_manual_command(
                        protocol, "read", {}, channel=ChannelKind.SERIAL
                    )
                    self._wait_done(session, wake, tx)
                    self.assertEqual((tx.status, tx.response), (TxStatus.ANSWERED, b"*"))
                    self.assertEqual([(v.id, v.value) for v in tx.decoded], [("result", 42)])
                    self.assertTrue(session.manual_allowed)

                if observe:
                    self.assertEqual([e.data for e in events if isinstance(e, Tx)], [b"*"])
                    self.assertEqual([e.data for e in events if isinstance(e, Rx)], [b"*"])
                    frames = [e for e in events if isinstance(e, Frame)]
                    self.assertEqual([e.matched_tx_id for e in frames], [tx.tx_id])
                    done = [e.status for e in events if isinstance(e, TransactionDone)]
                    self.assertEqual(done, [TxStatus.ANSWERED])
                else:
                    self.assertFalse(events)

    def test_fragmented_echo_and_silent_timeout(self) -> None:
        plan = ReceivePlan(Settings(receive=Receive("fixed", size=2)))
        for device, status in [(Echo, TxStatus.ANSWERED), (Silent, TxStatus.TIMEOUT)]:
            with self.subTest(device=device):
                session = make_loopback_session(
                    "meter", device, faults=Faults(chunk_size=1, gap_ns=1_000_000)
                )
                with self._open(session) as wake:
                    lease = session.acquire("test")
                    tx = session.send_raw(lease, b"ab", receive=plan, timeout_ms=300)
                    self._wait_done(session, wake, tx)
                    self.assertEqual(tx.status, status)
                    self.assertEqual(tx.response, b"ab" if device is Echo else None)
                    lease.release()

    def test_reopen_gets_a_fresh_simulator(self) -> None:
        devices: list[Echo] = []

        def device() -> Echo:
            devices.append(Echo())
            return devices[-1]

        session = make_loopback_session("meter", device)
        self.assertFalse(devices)
        for _ in range(2):
            with self._open(session) as wake:
                tx = session.send_manual(b"ping")
                self._wait_done(session, wake, tx)
                self.assertIs(tx.status, TxStatus.SENT)
        self.assertEqual([item.consumed_count for item in devices], [1, 1])


if __name__ == "__main__":
    unittest.main()
