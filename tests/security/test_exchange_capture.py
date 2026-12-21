"""Untrusted bytes, paths and sink failure isolation."""

from __future__ import annotations
from dataclasses import replace
from pathlib import Path
from threading import Event
import json
import pytest
from protobench.application.exchange import Capture, Exchange, Record
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import Rx
from protobench.infrastructure.capture import Writer


def test_no_implicit_plaintext_or_invalid_name(tmp_path: Path) -> None:
    options = Capture(str(tmp_path), "s1", "jsonl")
    with pytest.raises(ValueError):
        Writer(replace(options, session="../attack"))
    writer = Writer(options)
    writer.offer(Record("s1", 1, 1, 1, ChannelKind.TCP_CLIENT, "rx", b"secret", tls=True))
    writer.stop()
    assert writer.wait(2) and writer.progress.state == "invalid"
    assert all(not p.read_bytes() for p in tmp_path.iterdir())


def test_separate_disk_error_and_slow_sink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stalled = Event()
    release = Event()
    bad = tmp_path / "occupied"
    bad.write_bytes(b"keep")
    original = Writer._write

    def pause(self: Writer, data: bytes) -> None:
        if data == b"slow":
            stalled.set()
            release.wait(2)
        original(self, data)

    monkeypatch.setattr(Writer, "_write", pause)
    log = Exchange("s1", limit=1)
    failed = Writer(Capture(str(bad), "s1", "csv"))
    slow = Writer(Capture(str(tmp_path), "s1", "bin", queue_bytes=520))
    good = Writer(Capture(str(tmp_path), "s1", "jsonl"))
    log.set_sink("csv", failed)
    log.set_sink("bin", slow)
    log.set_sink("jsonl", good)
    log.post(Rx(1, b"slow"))
    assert stalled.wait(1)
    assert not slow.wait(0.01)
    log.post(Rx(2, b"ok"))
    log.post(Rx(3, b"full"))
    log.clear()
    log.post(Rx(4, b"last"))
    good.stop()
    assert good.wait(2) and failed.wait(2)
    assert failed.progress.state == "io_error" and bad.read_bytes() == b"keep"
    assert good.progress.confirmed == 4
    (path,) = tmp_path.glob("*.jsonl")
    assert [json.loads(row)["seq"] for row in path.read_bytes().splitlines()] == [1, 2, 3, 4]
    release.set()
    assert slow.wait(2) and slow.progress.state == "overflow" and slow.progress.confirmed == 2


@pytest.mark.parametrize("failure", ["write", "flush", "close"])
def test_failed_part_is_not_silently_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    class Disk:
        def write(self, data: bytes) -> int:
            return 0 if data and failure == "write" else len(data)

        def flush(self) -> None:
            if failure == "flush":
                raise OSError

        def close(self) -> None:
            if failure == "close":
                raise OSError

    monkeypatch.setattr(
        "protobench.infrastructure.capture.open", lambda *a, **k: Disk(), raising=False
    )
    w = Writer(Capture(str(tmp_path), "s1", "bin"))
    w.offer(Record("s1", 1, 0, 0, ChannelKind.SERIAL, "tx", b"x"))
    w.stop()
    assert w.wait(2) and w.progress.state == "io_error"
    if failure != "close":
        assert w.progress.confirmed == 0
