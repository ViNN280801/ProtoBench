"""Decoded packets occupy one place each in the display budget."""

from observation_samples import ANSWER, QUERY, router_example

from protobench.application.exchange import Exchange
from protobench.application.observation import LiveFeed
from protobench.domain.receive import Received
from protobench.domain.transport import Frame, Rx, Tx


def test_decoding_a_queued_reply_keeps_room_for_both_directions() -> None:
    log = Exchange(router_example().source.session)
    data = ANSWER * 1000
    feed = LiveFeed(log, queue_bytes=len(data) + 8192)
    try:
        log.post(Tx(1, QUERY, 1))
        log.post(Rx(2, data, matched_tx_id=1, chunk_id=10))
        log.post(Tx(3, QUERY, 2))
        answer = Received(data, data, 2, command_id="reply")
        log.post(Frame(2, data, matched_tx_id=1, received=answer, chunk_id=10))

        rows, updates = feed.take()
        assert [row.direction for row in rows] == ["tx", "rx", "tx"]
        assert rows[1].raw == data and rows[1].command_id == "reply"
        assert feed.received == 3 and feed.lost == 0 and not feed.incomplete
        assert not updates
    finally:
        feed.close()


def test_eviction_releases_the_whole_decoded_row() -> None:
    log = Exchange(router_example().source.session)
    data = ANSWER * 1000
    feed = LiveFeed(log, queue_rows=1, queue_bytes=2 * len(data) + 8192)
    try:
        log.post(Rx(1, data, chunk_id=10))
        answer = Received(data, data, 1, command_id="reply")
        log.post(Frame(1, data, received=answer, chunk_id=10))
        log.post(Tx(2, QUERY, 1))

        rows, updates = feed.take()
        assert [row.raw for row in rows] == [QUERY]
        assert feed.received == 2 and feed.lost == 1 and not feed.incomplete
        assert not updates
    finally:
        feed.close()
