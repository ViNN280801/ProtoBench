"""Qt regressions for enriched row refresh and multi-frame decoded rendering (N3, N5)."""

from pathlib import Path
from typing import cast
import time

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication
import pytest

from protobench import lazy
from protobench.app import build as app_build
from protobench.application.exchange import Exchange
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.model.layout import Const, Field
from protobench.domain.model.protocol import Command, Match, Protocol, Receive, Settings
from protobench.domain.receive import BlockValue, Received, ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.domain.transport import Chunk, Frame, Rx
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.infrastructure.transports.worker import ChannelWorker
from protobench.presentation.areas.records import Records
from protobench.presentation.context import UiContext
from unit.test_channel_worker import FakeBackend
from unit.test_channel_session import FakeClock

pytestmark = pytest.mark.qt


@pytest.fixture
def qt_ctx(tmp_path: Path) -> UiContext:
    app = cast(QApplication | None, QApplication.instance()) or QApplication([])
    return app_build(app, tmp_path / "rev2.ini")


def test_n5_row_zero_refreshes_outside_last_512_window(qt_ctx: UiContext) -> None:
    model = Records(qt_ctx, cast(QObject, None))
    ex = Exchange("s1")
    for i in range(605):
        ex.post(Rx(i, b"\x99" + i.to_bytes(2, "big"), peer="P", matched_tx_id=None))
    model.collect([ex], reset=True)
    row_idx = next(i for i, r in enumerate(model.rows) if r.direction == "rx")
    assert row_idx == 0
    events: list[tuple[int, int]] = []
    model.dataChanged.connect(lambda tl, br, roles: events.append((tl.row(), br.row())))

    r0 = model.rows[row_idx]
    ex.post(
        Frame(
            5000,
            r0.raw,
            None,
            "P",
            Received(
                r0.raw,
                r0.raw,
                5000,
                values=(BlockValue("v", "v", "field", 0, 1, 5, b"\x05", field=True),),
                command_id="enrichedCmd",
                decoded_response=True,
            ),
        )
    )
    model.collect([ex])
    assert model.rows[row_idx].command_id == "enrichedCmd"
    assert any(lo <= row_idx <= hi for lo, hi in events)

    events.clear()
    model.collect([ex])
    assert events == []


def test_n3_real_worker_multi_frame_chunk_shows_both_decodes_in_records(qt_ctx: UiContext) -> None:
    u_cmd = Command(
        "u1",
        None,
        response=(Const("h", b"\x99"), Field("m", "u8")),
        direction="unsolicited",
        match=Match("fixed", offset=0, expected=b"\x99"),
    )
    u_plan = ResponsePlan.for_command(
        resolve(Protocol((), (u_cmd,), Settings(receive=Receive("fixed", size=2))), "u1"),
        message=True,
        compiler=lambda p, t: compile_pattern(p, t, load=lazy.load),
    )
    b = FakeBackend()
    ex = Exchange("s2")
    delivery = SessionDelivery(lambda lane: None)
    delivery.observer = ex.post
    worker = ChannelWorker(lambda: b, delivery, FakeClock(), read_quantum_s=0.01)
    worker.set_inbound(
        ResponsePlan.for_ambient(Settings(receive=Receive("fixed", size=2)), [u_plan])
    )
    worker.start()
    try:
        assert b.opened.wait(2)
        b.incoming.put(Chunk(b"\x99\x01\x99\x02", peer="P", wire=b"\xaa\xbb\x99\x01\x99\x02"))
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            rxs = [r for r in ex.since(0).records if r.direction == "rx"]
            if rxs and len(rxs[0].frames) >= 2:
                break
            time.sleep(0.01)
        rx_rows = [r for r in ex.since(0).records if r.direction == "rx"]
        assert len(rx_rows) == 1 and ex.stats.rx_frames == 1
        model = Records(qt_ctx, cast(QObject, None))
        model.collect([ex], reset=True)
        detail = model.detail(model.rows[0])
        assert "m=1" in detail and "m=2" in detail
        assert len(model.block_rows(model.rows[0])) >= 4
    finally:
        worker.close()
        worker.join(2)
