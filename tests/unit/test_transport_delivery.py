"""Lossless two-lane session delivery and its empty-to-nonempty wake edges."""

from __future__ import annotations

from typing import cast

from protobench.application.transport.delivery import BULK_PERIOD_NS, DeliveryLane, SessionDelivery
from protobench.domain.transport import (
    ChannelState,
    RecordedValue,
    Rx,
    StateChanged,
    TransactionDone,
    TxStatus,
)


def test_bulk_wake_is_one_edge_and_control_is_immediate() -> None:
    wakes: list[DeliveryLane] = []
    delivery = SessionDelivery(wakes.append)

    delivery.put(Rx(1, b"a"))
    delivery.put(Rx(2, b"b"))
    assert wakes == [DeliveryLane.BULK]

    delivery.put(StateChanged(ChannelState.OPEN))
    delivery.put(TransactionDone(7, TxStatus.ANSWERED))
    assert wakes == [DeliveryLane.BULK, DeliveryLane.CONTROL, DeliveryLane.CONTROL]
    assert len(delivery.drain_control()) == 2


def test_bulk_is_throttled_at_30_hz_without_dropping_or_reordering() -> None:
    delivery = SessionDelivery(lambda _lane: None)
    expected = tuple(Rx(index, bytes([index % 256])) for index in range(5000))
    for event in expected:
        delivery.put(event)

    assert delivery.drain_bulk(0) == expected
    for index in range(3):
        delivery.put(RecordedValue(index, "series", float(index)))
    assert delivery.drain_bulk(BULK_PERIOD_NS - 1) == ()
    drained = cast(tuple[RecordedValue, ...], delivery.drain_bulk(BULK_PERIOD_NS))
    assert [(event.t_ns, event.value) for event in drained] == [
        (0, 0.0),
        (1, 1.0),
        (2, 2.0),
    ]


def test_draining_allows_the_next_nonempty_bulk_edge() -> None:
    wakes: list[DeliveryLane] = []
    delivery = SessionDelivery(wakes.append)
    delivery.put(Rx(1, b"a"))
    assert delivery.drain_bulk(0, force=True)
    delivery.put(Rx(2, b"b"))
    delivery.put(Rx(3, b"c"))
    assert wakes == [DeliveryLane.BULK, DeliveryLane.BULK]
    assert delivery.drain_bulk(0, force=True)


def test_close_can_force_every_recorded_value_out() -> None:
    delivery = SessionDelivery(lambda _lane: None)
    delivery.put(Rx(1, b"a"))
    delivery.put(RecordedValue(2, "series", 3.5))
    delivery.put(StateChanged(ChannelState.CLOSED))

    assert len(delivery.drain_bulk(1, force=True)) == 2
    assert len(delivery.drain_control()) == 1
    assert delivery.empty


def test_notification_runs_outside_the_queue_lock() -> None:
    delivery: SessionDelivery
    wakes: list[DeliveryLane] = []

    def reentrant(lane: DeliveryLane) -> None:
        wakes.append(lane)
        if lane is DeliveryLane.BULK:
            delivery.put(StateChanged(ChannelState.OPEN))

    delivery = SessionDelivery(reentrant)
    delivery.put(Rx(1, b"a"))

    assert wakes == [DeliveryLane.BULK, DeliveryLane.CONTROL]
    assert len(delivery.drain_control()) == 1
