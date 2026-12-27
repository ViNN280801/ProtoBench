"""Trace import accepts only bounded data and never alters the input file."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import example, given, strategies as st

from protobench.application.exchange import Record
from protobench.application.observation import Source, Trace
from protobench.domain.devices import ChannelKind
from protobench.infrastructure.observation import export_trace, read_trace


@given(st.binary(max_size=4096), st.sampled_from(tuple(ChannelKind)), st.booleans())
def test_observation_trace_roundtrip(raw: bytes, channel: ChannelKind, rx: bool) -> None:
    row = Record("session", 7, 4, 100, channel, "rx" if rx else "tx", raw)
    trace = Trace(Source("session", "Gerät"), (row, row))
    with TemporaryDirectory() as folder:
        path = Path(folder) / "data.pbtrace"
        export_trace(path, trace)
        before = path.read_bytes()
        assert read_trace(path) == trace
        assert path.read_bytes() == before


@given(st.binary(max_size=4096))
@example(b'{"session":"a","session":"b"}')
@example(b'{"session":"\\ud800"}')
@example(b"00000000 {}\n")
def test_untrusted_trace_is_data_only(data: bytes) -> None:
    with TemporaryDirectory() as folder:
        path = Path(folder) / "data.pbtrace"
        path.write_bytes(data)
        try:
            result = read_trace(path)
        except ValueError:
            pass
        else:
            assert result.source and len(result.records) <= len(data)
        assert path.read_bytes() == data
