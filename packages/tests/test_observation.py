"""Offline observation contracts shared by every installed package variant."""

import unittest
from time import monotonic, sleep

from protobench_core import ChannelKind
from protobench_frames import BlockValue, Received, events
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
    def test_engine_events_are_accepted_without_conversion(self) -> None:
        self.assertIs(Frame, events.Frame)
        self.assertIs(Rx, events.Rx)
        self.assertIs(Tx, events.Tx)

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

    def test_first_of_257_live_chunks_can_still_receive_updates(self) -> None:
        log = Exchange("test", limit=257)
        for seq in range(1, 258):
            log.post(Rx(seq, b"x", chunk_id=seq))
        before = log.since(0)
        answer = Received(b"x", b"x", 1, command_id="late")
        log.post(Frame(260, b"x", received=answer, chunk_id=1))
        changes = log.since(before.last, revision=before.revision)
        self.assertEqual((changes.records, changes.lost, changes.last), ((), 0, 257))
        (row,) = changes.updated
        self.assertEqual((row.seq, row.command_id), (1, "late"))

    def test_reused_chunk_id_tracks_the_latest_row_across_eviction(self) -> None:
        log = Exchange("test", limit=2)
        log.post(Rx(1, b"old", chunk_id=9))
        log.post(Rx(2, b"new", chunk_id=9))
        log.post(Tx(3, b"next", tx_id=1))
        answer = Received(b"new", b"new", 2, command_id="latest")
        log.post(Frame(4, b"new", received=answer, chunk_id=9))
        batch = log.since(0)
        self.assertEqual(batch.lost, 1)
        self.assertEqual([(r.seq, r.command_id) for r in batch.records], [(2, "latest"), (3, None)])

    def test_identical_sequence_numbers_do_not_link_different_sessions(self) -> None:
        left, right = Exchange("left"), Exchange("right")
        for log in (left, right):
            log.post(Rx(1, b"x", chunk_id=4))
        answer = Received(b"x", b"x", 1, command_id="only-left")
        left.post(Frame(2, b"x", received=answer, chunk_id=4))
        (other,) = right.since(0).records
        self.assertIs(left.enrich(other), other)
        self.assertEqual(left.enrichments(other), ())

    def test_large_decoded_value_counts_toward_both_budgets(self) -> None:
        log = Exchange("test", budget=4096)
        feed = LiveFeed(log, queue_bytes=4096)
        self.addCleanup(feed.close)
        log.post(Rx(1, b"x", chunk_id=7))
        value = BlockValue("name", "name", "text", 0, 1, "a" * 8192, b"x")
        answer = Received(b"x", b"x", 1, values=(value,))
        log.post(Frame(2, b"x", received=answer, chunk_id=7))
        self.assertEqual(log.since(0).records, ())
        self.assertTrue(feed.incomplete)
        (row,) = feed.drain()
        self.assertEqual(row.decoded, ())

    def test_secondary_frame_text_counts_toward_the_queue_budget(self) -> None:
        log = Exchange("test")
        feed = LiveFeed(log, queue_bytes=4096)
        self.addCleanup(feed.close)
        log.post(Rx(1, b"ab", chunk_id=1))
        for command in ("first", "b" * 8192):
            frame = Received(b"a", b"a", 1, command_id=command)
            log.post(Frame(1, b"a", received=frame, chunk_id=1))
        (stored,) = log.since(0).records
        self.assertEqual(len(stored.frames), 2)
        self.assertGreater(stored.memory_cost, 8192)
        self.assertTrue(feed.incomplete)
        (queued,) = feed.drain()
        self.assertEqual(len(queued.frames), 1)


if __name__ == "__main__":
    unittest.main()
