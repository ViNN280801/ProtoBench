"""Pure-Python run-journal fixture builders for W34 export tests (no Qt, no TCP)."""

from __future__ import annotations

from pathlib import Path

from protobench.application.run_journal import RunJournalWriter
from protobench.domain.program.journal import (
    BindingSnapshot,
    JournalHeader,
    SeriesMeta,
)
from protobench.infrastructure.run_recording import RunRecording

T0_NS = 10_000_000_000
WALL_NS = 1_700_000_000_000_000_000


class FakeClock:
    def __init__(self, ns: int = T0_NS) -> None:
        self.ns = ns

    def monotonic_ns(self) -> int:
        return self.ns


def make_header(
    run_id: str,
    t0: int = T0_NS,
    wall: int = WALL_NS,
    series: tuple[SeriesMeta, ...] | None = None,
) -> JournalHeader:
    metas = (
        series
        if series is not None
        else (SeriesMeta("A", "Absorbance", "AU"), SeriesMeta("T", "Temperature", "degC"))
    )
    return JournalHeader(
        run_id=run_id,
        t0_mono_ns=t0,
        started_wall_ns=wall,
        experiment_snapshot={"id": "exp-w34", "name": "A(T) export"},
        experiment_digest="b" * 64,
        bindings={"r1": BindingSnapshot("s1", "p", "ch", "proto", "1", "c" * 64)},
        series=metas,
        alignment_method="linear",
    )


def build_run(
    data_root: Path,
    run_id: str = "run_w34_01",
    *,
    row_count: int = 6,
    sample_count: int = 8,
    clean: bool = True,
    with_recording: bool = True,
    hostile_text: bool = False,
) -> Path:
    """Create a run folder on disk and return its path; closed before returning."""
    clock = FakeClock()
    w = RunJournalWriter.create(
        data_root,
        header=make_header(run_id, clock.ns),
        clock=clock,
        wall_clock_ns=lambda: WALL_NS + 1000,
    )
    run_dir = w.run_dir
    rec = RunRecording(run_dir, clock=clock, t0_mono_ns=clock.ns)
    unit_a = "=unit_a" if hostile_text else "AU"
    role_a = "+role_a" if hostile_text else "r1"
    step_a = "@step_a" if hostile_text else "rec1"
    for i in range(row_count):
        clock.ns += 20_000_000
        a_val = -2.5 - i * 0.125
        t_val = 20.0 + i * 1.25
        w.record_row(
            values={"A": a_val, "T": t_val},
            value_times_ns={"A": clock.ns - 1_000_000, "T": clock.ns - 500_000},
            t_mono_ns=clock.ns,
            step_id=step_a,
            row_id=i + 1,
        )
    for i in range(sample_count):
        clock.ns += 5_000_000
        w.record_sample(
            (run_id, "A"),
            clock.ns,
            -1.0 - i * 0.25,
            unit=unit_a,
            role=role_a,
            row_id=i + 1,
            step_id=step_a,
            t_tx_ns=clock.ns - 2_000_000,
            t_rx_ns=clock.ns,
        )
        if with_recording:
            rec.record_sample(
                (run_id, "A"),
                clock.ns,
                -1.0 - i * 0.25,
                unit=unit_a,
                role=role_a,
                row_id=i + 1,
                step_id=step_a,
                t_tx_ns=clock.ns - 2_000_000,
                t_rx_ns=clock.ns,
            )
    if with_recording:
        rec.flush_now(timeout_s=3.0)
    rec.close(timeout_s=3.0)
    w.flush_now(timeout_s=3.0)
    if clean:
        w.finish("completed", verdicts={"r1": "done"}, timeout_s=5.0)
    else:
        w.close(timeout_s=5.0)
        with open(run_dir / "journal.jsonl", "ab") as f:
            f.write(b'{"v":1,"type":"row","data":')
    return run_dir
