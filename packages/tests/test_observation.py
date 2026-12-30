"""Offline observation contracts shared by every installed package variant."""

import unittest
from time import monotonic, sleep

from protobench_core import ChannelKind
from protobench_frames import Received
from protobench_observation import (
    Exchange,
    FilterError,
    Filters,
    Frame,
    LiveFeed,
    ObservationIndex,
    Record,
    Rule,
    Rx,
    Source,
    Trace,
    Tx,
)


class ObservationTests(unittest.TestCase):
    def test_archive_and_queue_discard_independently(self) -> None:
        log = Exchange("test", limit=2)
        feed = LiveFeed(log, queue_rows=1)
        self.addCleanup(feed.close)
        log.post(Tx(1, b"q", 7))
        log.post(Rx(3, b"r", matched_tx_id=7))
        log.post(Rx(4, b"s"))
        batch = log.since(0)
        self.assertEqual([r.raw for r in batch.records], [b"r", b"s"])
        self.assertEqual([(r.elapsed, r.delta) for r in batch.records], [(2, 2), (3, 1)])
        self.assertEqual((batch.lost, feed.lost), (1, 2))
        self.assertEqual(feed.drain(), batch.records[-1:])

    def test_oversize_for_one_consumer_reaches_the_other(self) -> None:
        for archive, queue in ((1, 4096), (4096, 1)):
            with self.subTest(archive=archive, queue=queue):
                log = Exchange("test", budget=archive)
                feed = LiveFeed(log, queue_bytes=queue)
                self.addCleanup(feed.close)
                log.post(Rx(1, b"x"))
                self.assertEqual(log.since(0).lost, int(archive == 1))
                self.assertEqual(feed.lost, int(queue == 1))
                self.assertEqual(len(log.since(0).records) + len(feed.drain()), 1)

    def test_late_decode_uses_chunk_identity_for_duplicate_payloads(self) -> None:
        log = Exchange("test")
        feed = LiveFeed(log)
        self.addCleanup(feed.close)
        log.post(Rx(1, b"x", chunk_id=41))
        log.post(Rx(2, b"x", chunk_id=42))
        before = log.since(0)
        self.assertEqual(feed.drain(), before.records)
        answer = Received(b"x", b"x", 2, command_id="read")
        log.post(Frame(3, b"x", received=answer, chunk_id=42))
        after = log.since(before.last, revision=before.revision)
        self.assertEqual(after.records, ())
        (update,) = after.updated
        self.assertEqual((update.seq, update.command_id), (2, "read"))
        self.assertEqual(feed.take(), ((), {2: update}))
        self.assertIsNone(before.records[1].command_id)
        self.assertEqual(log.since(0).records, (before.records[0], update))

    def test_utc_timestamp_and_inclusive_time_window(self) -> None:
        source = Source("test", "Example")
        stamp = 3_661_123_456_789
        row = Record("test", 1, 0, stamp, ChannelKind.UDP, "rx", b"ab")
        self.assertEqual(row.stamp("absolute", 9), "01:01:01.123456789")
        predicate = Filters(query="6? 62", mode="hex", after_ns=stamp, before_ns=stamp).compile()
        self.assertTrue(predicate(source, row))
        self.assertFalse(Filters(before_ns=stamp - 1).compile()(source, row))
        with self.assertRaises(FilterError) as invalid:
            Filters(query="61 x2", mode="hex").compile()
        self.assertEqual(invalid.exception.position, 4)

    def test_offline_index_keeps_original_order_and_loss_count(self) -> None:
        log = Exchange("test")
        log.post(Rx(1, b"a"))
        log.post(Tx(2, b"b", 1))
        log.post(Rx(3, b"c"))
        rows = log.since(0).records
        trace = Trace(Source("test", "Example"), rows, lost=4)
        index = ObservationIndex(trace)
        self.addCleanup(index.close)
        revision = index.search(Filters(rules=(Rule("direction", "rx"),)))
        deadline = monotonic() + 3
        while index.page.revision != revision and monotonic() < deadline:
            sleep(0.005)
        page = index.page
        self.assertEqual(page.revision, revision)
        self.assertEqual(page.received, 3)
        self.assertEqual(page.export(), Trace(trace.source, (rows[0], rows[2]), True, True, 4))
        self.assertEqual(trace.records, rows)
