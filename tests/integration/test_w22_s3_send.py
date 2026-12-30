"""S3 preview == real session send equality through the shared engine."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from protobench import lazy
from protobench.application import frame_engine as preview_engine
from protobench_frames import frame_engine
from protobench.application.protocol_editor import Draft
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.ports import Backend
from protobench.application.transport.session import ChannelSession
from protobench.domain.expr import FixedClock, StepCounter
from protobench.domain.frame.builder import Context
from protobench.domain.model.layout import Const, Field
from protobench.domain.model.protocol import Command, Overrides, Protocol, Receive, Settings
from protobench.domain.model.rules import SetByte
from protobench.domain.resolve.resolver import resolve
from protobench.domain.frame.builder import build
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.infrastructure.transports.worker import ChannelWorker
from unit.test_channel_session import FakeClock
from unit.test_channel_worker import FakeBackend

pytestmark = pytest.mark.integration


def make_real_session(
    backend_factory: Callable[[], Backend],
    clock: FakeClock,
) -> tuple[ChannelSession, list[ChannelWorker]]:
    workers: list[ChannelWorker] = []

    def factory(delivery: SessionDelivery) -> ChannelWorker:
        worker = ChannelWorker(backend_factory, delivery, clock, read_quantum_s=0.005)
        workers.append(worker)
        return worker

    session = ChannelSession("s1", factory, clock)
    return session, workers


def open_session(session: ChannelSession, backend: FakeBackend) -> None:
    session.open()
    deadline = time.perf_counter() + 2
    while session.state.value != "open" and time.perf_counter() < deadline:
        session.drain_control()
        time.sleep(0.002)
    session.drain_control()
    assert session.state.value == "open" and backend.opened.is_set()


def _s3_draft() -> Draft:
    return Draft(
        {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "protocol": {"id": "s3", "name": "S3"},
            "defaults": {
                "layout": {
                    "blocks": [
                        {"id": "pre", "kind": "const", "bytes": "02"},
                        {"id": "addr", "kind": "const", "bytes": "01"},
                        {"id": "cmd", "kind": "code"},
                        {
                            "id": "len",
                            "kind": "length",
                            "size": 1,
                            "range": {"from": "data", "to": "data"},
                        },
                        {"id": "data", "kind": "payload"},
                        {
                            "id": "crc",
                            "kind": "checksum",
                            "algorithm": "CRC-16/MODBUS",
                            "byte_order": "little",
                            "range": {"from": "addr", "to": "data"},
                        },
                        {"id": "suf", "kind": "const", "bytes": "03"},
                    ]
                }
            },
            "commands": [
                {
                    "id": "cmd_a",
                    "await": "none",
                    "name": "A",
                    "code": "10",
                    "payload": [
                        {
                            "id": "val",
                            "kind": "field",
                            "type": "u16",
                            "value": 540,
                            "byte_order": "big",
                        }
                    ],
                    "overrides": {
                        "rules": [
                            {
                                "id": "a_end",
                                "stage": "logical",
                                "op": "set",
                                "index": -1,
                                "value": "16",
                            }
                        ]
                    },
                },
                {
                    "id": "cmd_b",
                    "await": "none",
                    "name": "B",
                    "code": "20",
                    "overrides": {
                        "rules": [
                            {
                                "id": "b_first",
                                "stage": "logical",
                                "op": "set",
                                "index": 0,
                                "value": "5B",
                            }
                        ]
                    },
                },
            ],
        }
    )


def _wait_writes(backend: FakeBackend, count: int) -> None:
    deadline = time.perf_counter() + 3
    while len(backend.writes) < count and time.perf_counter() < deadline:
        time.sleep(0.005)
    assert len(backend.writes) == count, backend.writes


def test_s3_preview_equals_real_session_sent_bytes_and_one_send(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pathlib import Path

    lib = Path(str(tmp_path)) / "library"
    lib.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", lib)
    draft = _s3_draft()
    before_tree = draft.tree()
    from protobench.domain.formats.project import Projection

    proto = Projection().project(before_tree)
    a_preview = files.check(draft, "cmd_a", None)
    b_preview = files.check(draft, "cmd_b", None)
    assert a_preview.frame.issues == () and b_preview.frame.issues == ()
    assert a_preview.frame.wire.hex(" ").upper() == "02 01 10 02 02 1C BC 69 16"
    assert b_preview.frame.wire.hex(" ").upper() == "5B 01 20 00 39 C0 03"

    backend = FakeBackend()
    session, workers = make_real_session(lambda: backend, FakeClock())
    calls: list[int] = []
    orig_build = frame_engine.build_frame

    def spy(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return orig_build(*args, **kwargs)

    assert preview_engine.build_frame is orig_build
    monkeypatch.setattr(preview_engine, "build_frame", spy)
    monkeypatch.setattr(frame_engine, "build_frame", spy)
    try:
        open_session(session, backend)
        lease = session.acquire("test")
        calls.clear()
        files.check(draft, "cmd_a", None)
        preview_calls = len(calls)
        calls.clear()
        session.send_command(lease, proto, "cmd_a")
        first_send_calls = len(calls)
        session.send_command(lease, proto, "cmd_b")
        _wait_writes(backend, 2)
        assert bytes(backend.writes[0]) == a_preview.frame.wire
        assert bytes(backend.writes[1]) == b_preview.frame.wire

        one_send = Overrides(rules=(SetByte("once_a", 0, value=0x7E, stage="wire"),))
        preview_once = files.check(draft, "cmd_a", None, send=one_send)
        assert preview_once.frame.issues == () and preview_once.frame.wire[0] == 0x7E
        session.send_command(lease, proto, "cmd_a", send=one_send)
        _wait_writes(backend, 3)
        assert bytes(backend.writes[2]) == preview_once.frame.wire
        assert bytes(backend.writes[0]) != bytes(backend.writes[2])
        assert preview_calls >= 1 and first_send_calls >= 1
        lease.release()
        assert draft.tree() == before_tree
        assert proto.commands[0].overrides.rules[0].id == "a_end"
    finally:
        session.close()
        assert workers[0].join(2.0)


def test_counter_commit_only_after_successful_send_and_preview_frozen() -> None:
    proto = Protocol(
        (Const("pre", b"\x02"), Field("tick", "u8", expr="counter()")),
        (Command("c", b"\x10", await_mode="none"),),
        Settings(receive=Receive("none")),
    )
    counter = StepCounter(5)
    ctx = Context(counter=counter, clock=FixedClock(123), now_ms=100)
    preview = build(resolve(proto, "c"), ctx=Context(counter=counter, now_ms=100))
    assert preview.issues == () and preview.wire[-1] == 5 and counter.peek() == 5

    backend = FakeBackend()
    session, workers = make_real_session(lambda: backend, FakeClock())
    try:
        open_session(session, backend)
        lease = session.acquire("test")
        session.send_command(lease, proto, "c", context=ctx)
        _wait_writes(backend, 1)
        assert counter.peek() == 6 and bytes(backend.writes[0])[-1] == 5
        session.send_command(lease, proto, "c", context=ctx)
        _wait_writes(backend, 2)
        assert counter.peek() == 7 and bytes(backend.writes[1])[-1] == 6
        # A failed build (bad rule index) after counter() does not advance the real counter.
        bad = Overrides(rules=(SetByte("bad", 999, value=1),))
        from protobench.domain.model.types import Invalid

        with pytest.raises(Invalid):
            session.send_command(lease, proto, "c", context=ctx, send=bad)
        assert counter.peek() == 7
        lease.release()

        # send_raw refusal (closed session) also leaves the counter uncommitted.
        def never_worker(_d: SessionDelivery) -> Any:
            raise AssertionError("closed session must not start a worker")

        closed = ChannelSession("closed", never_worker, FakeClock())
        closed_lease = closed.acquire("test")
        from protobench.application.transport.session import SessionStateError

        with pytest.raises(SessionStateError):
            closed.send_command(closed_lease, proto, "c", context=ctx)
        assert counter.peek() == 7
    finally:
        session.close()
        assert workers[0].join(2.0)
