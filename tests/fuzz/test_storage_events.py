"""Event durability acknowledgements must agree with independent recovery."""

from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import example, given
from hypothesis import strategies as st

from protobench_storage.journal import JournalHeader
from protobench_storage.journal_writer import RunJournalWriter
from protobench_storage.recovery import read_journal


class Clock:
    def monotonic_ns(self) -> int:
        return 0


_EVENT = st.tuples(
    st.one_of(
        st.sampled_from(["event", "header", "sensor", "reading.raw", "x" * 32, "x" * 33]),
        st.text(alphabet="ABCdef09._\n", max_size=35),
    ),
    st.sampled_from([0, 2, 255, 256, 257]),
    st.one_of(st.integers(min_value=-(1 << 63), max_value=1 << 63), st.booleans()),
)


@given(events=st.lists(_EVENT, min_size=1, max_size=8))
@example(events=[("sensor", 257, 0), ("reading.raw", 1, 2), ("sensor", 256, 3)])
@example(events=[("header", 0, 0), ("event", 0, True), ("event", 0, 1 << 62)])
def test_recovered_events_match_every_durable_ack(events: list[tuple[str, int, int]]) -> None:
    header = JournalHeader("run", 0, 1, {}, "d" * 64, {})
    with TemporaryDirectory() as directory:
        writer = RunJournalWriter.create(Path(directory), header=header, clock=Clock())
        accepted: list[tuple[int, str, int, dict[str, int]]] = []
        with closing(writer):
            for kind, size, run_ns in events:
                data = {f"v{i}": i for i in range(size)}
                seq = writer.record_event(kind, data, run_ns=run_ns)
                if seq != -1:
                    assert seq == len(accepted) + 1
                    accepted.append((seq, kind, run_ns, data))
            last = writer.record_event("sensor", flush=True)
            assert last == len(accepted) + 1
            accepted.append((last, "sensor", 0, {}))
            assert writer.wait_for_durable(last)
        result = read_journal(writer.layout.journal)
        assert not result.issues
        assert [(r.seq, r.type, r.run_ns, r.data) for r in result.records] == accepted
