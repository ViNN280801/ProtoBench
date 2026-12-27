"""The channel gate uses absolute limits and never learns from a failed run."""

import json
from functools import partial
from pathlib import Path
import pytest

from buildtools import bench

pytestmark = pytest.mark.unit

BASE = dict(
    mb_s=1.0,
    frames_s=1000.0,
    batch_p99_ms=33.33,
    switch_ms=1.0,
    busy_wake_p99_ms=10.0,
    busy_signal_p99_ms=20.0,
    default_wake_p99_ms=100.0,
    idle_signal_p99_ms=100.0,
)


@pytest.mark.parametrize(
    "metric,value",
    [
        ("mb_s", 0.999),
        ("frames_s", 999),
        ("batch_p99_ms", 33.34),
        ("busy_wake_p99_ms", 10.01),
        ("busy_signal_p99_ms", 20.01),
    ],
)
def test_confirmed_failure_is_recorded_twice(tmp_path: Path, metric: str, value: float) -> None:
    path = tmp_path / "history.jsonl"
    assert bench.channel_verdict(path, lambda: {**BASE, metric: value}) == 1
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["attempt"] for r in records] == [1, 2]
    assert all(r["regressed_metrics"] == [metric] and r["python"] and r["when"] for r in records)


def test_threshold_equality_passes_without_repeat(tmp_path: Path) -> None:
    samples = iter([BASE])
    assert bench.channel_verdict(tmp_path / "bench", lambda: next(samples)) == 0


def test_only_the_same_failure_counts(tmp_path: Path) -> None:
    samples = iter([{**BASE, "frames_s": 999.0}, {**BASE, "mb_s": 0.98}])
    assert bench.channel_verdict(tmp_path / "bench", lambda: next(samples)) == 0


def test_worker_wake_and_signal_delivery_are_independent(tmp_path: Path) -> None:
    samples = iter([{**BASE, "busy_wake_p99_ms": 11}, {**BASE, "busy_signal_p99_ms": 21}])
    assert bench.channel_verdict(tmp_path / "bench", lambda: next(samples)) == 0


@pytest.mark.parametrize("missing", ["busy_wake_p99_ms", "busy_signal_p99_ms", "switch_ms"])
def test_busy_probe_requires_both_timings_at_the_application_interval(
    tmp_path: Path, missing: str
) -> None:
    sample = BASE.copy()
    del sample[missing]
    with pytest.raises(ValueError):
        bench.channel_verdict(tmp_path / "bench", partial(dict, sample))


def test_incomplete_and_invalid_samples_do_not_pass(tmp_path: Path) -> None:
    for sample in [
        {},
        {**BASE, "mb_s": float("nan")},
        {**BASE, "batch_p99_ms": -1.0},
        {**BASE, "switch_ms": 5.0},
    ]:
        with pytest.raises(ValueError):
            bench.channel_verdict(tmp_path / "bench", partial(dict, sample))


@pytest.mark.parametrize("startup,channel", [(1, 0), (0, 1), (0, 0)])
def test_paired_gate_keeps_both_verdicts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, startup: int, channel: int
) -> None:
    from contextlib import nullcontext

    monkeypatch.setattr(bench, "HISTORY_DIR", tmp_path)
    monkeypatch.setattr(bench, "resolve_base_revision", lambda revision: "base")
    monkeypatch.setattr(bench, "_revision", lambda revision: "current")
    monkeypatch.setattr(bench, "materialize_base", lambda rev: nullcontext(tmp_path))
    monkeypatch.setattr(bench, "measure_checksums", lambda: {})
    monkeypatch.setattr(bench, "paired_verdict", lambda *args: startup)
    monkeypatch.setattr(
        bench, "measure_channels", lambda: {**BASE, "mb_s": 0.5 if channel else 1.0}
    )
    assert bench.main(["--paired"]) == (startup or channel)
    assert len(list(tmp_path.glob("*-channels.jsonl"))) == 1
