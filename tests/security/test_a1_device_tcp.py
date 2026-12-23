"""A1 hostile device partial chunks: raw partial-frame buffering must be bounded.

Measured on base ff5535c with LoopbackBackend(Oversized(total_size=1400 MiB)):
1.4 GiB of partial loopback stream grew process RSS by 1.33 GiB in 0.64 s (Q14 >1 GiB).
The committed test keeps a 16 MiB budget for CI speed. On base it fails on
max_retained <= MAX_FRAME; after a correct cap/drop or clean-refusal fix it passes.
"""

from __future__ import annotations

import time

import pytest

from security.make_a1_device_tcp import (
    CHUNK_COUNT,
    PartialChunkBackend,
    make_partial_worker,
)
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.model.layout import MAX_FRAME
from protobench.domain.transport import (
    ChannelError,
    ChannelState,
    Frame,
    Rx,
    SessionClosed,
    StateChanged,
    TransactionDone,
)


def _drain(delivery: SessionDelivery, sink: list[object]) -> None:
    sink.extend(delivery.drain_control())
    sink.extend(delivery.drain_bulk(time.monotonic_ns(), force=True))


def _oversized_delivered(events: list[object]) -> list[int]:
    sizes: list[int] = []
    for ev in events:
        if isinstance(ev, (Rx, Frame)) and len(ev.data) > MAX_FRAME:
            sizes.append(len(ev.data))
        elif (
            isinstance(ev, TransactionDone)
            and ev.response is not None
            and len(ev.response) > MAX_FRAME
        ):
            sizes.append(len(ev.response))
    return sizes


def _cleanly_refused(events: list[object]) -> bool:
    return any(
        isinstance(ev, (ChannelError, SessionClosed))
        or isinstance(ev, StateChanged)
        and ev.state in (ChannelState.CLOSED, ChannelState.FAILED)
        for ev in events
    )


@pytest.mark.xfail(strict=True, reason="ATK-a1-devicetcp-1")
def test_partial_frame_buffer_is_bounded_and_refused_past_cap() -> None:
    backend = PartialChunkBackend()
    worker, delivery = make_partial_worker(backend)
    seen: list[object] = []
    worker.start()
    try:
        max_retained = 0
        deadline = time.monotonic() + 0.8
        while time.monotonic() < deadline:
            _drain(delivery, seen)
            # Public deliveries emit nothing for partial chunks, so the retained
            # accumulator size is read directly; only an upper bound is asserted.
            max_retained = max(
                max_retained,
                sum(len(part.data) for part in worker._rx_parts.values()),
            )
            if max_retained > MAX_FRAME or not worker.is_alive() or backend.emitted >= CHUNK_COUNT:
                break
            time.sleep(0.005)
        _drain(delivery, seen)
        assert max_retained <= MAX_FRAME, (
            f"partial receive buffer accumulated {max_retained} bytes of an unfinished hostile "
            f"frame (> max_frame={MAX_FRAME}) without a size refusal (Q14 memory cap breach: "
            "1.4 GiB Oversized loopback stream grew RSS by 1.33 GiB in 0.64 s)"
        )
        assert _oversized_delivered(seen) == [], (
            f"oversized frames delivered to session: {_oversized_delivered(seen)}"
        )
        if not worker.is_alive():
            assert _cleanly_refused(seen), "worker thread exited without a clean refusal"
        else:
            # Terminate any discard-until-boundary state before a fresh valid frame.
            backend.push_chunk(b"boundary", True)
            backend.push_chunk(b"NEXT", True)
            health_deadline = time.monotonic() + 0.6
            got_next = False
            closed_cleanly = _cleanly_refused(seen)
            while time.monotonic() < health_deadline and not (got_next or closed_cleanly):
                _drain(delivery, seen)
                got_next = any(isinstance(ev, (Rx, Frame)) and ev.data == b"NEXT" for ev in seen)
                closed_cleanly = closed_cleanly or _cleanly_refused(seen)
                if not worker.is_alive():
                    break
                time.sleep(0.01)
            assert got_next or closed_cleanly, (
                "worker neither delivered a subsequent valid frame nor refused overflow "
                f"cleanly (alive={worker.is_alive()}, emitted={backend.emitted})"
            )
            assert _oversized_delivered(seen) == [], (
                f"oversized payload delivered after overflow: {_oversized_delivered(seen)}"
            )
    finally:
        worker.close()
        worker.join(2.0)
