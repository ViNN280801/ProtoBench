"""Recover a durable temperature sample after an interrupted measurement."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns, time_ns

from protobench_storage.journal import JournalHeader, experiment_digest
from protobench_storage.journal_writer import RunJournalWriter, new_run_id
from protobench_storage.recovery import RecoveryScanner, export_run


class Clock:
    def monotonic_ns(self) -> int:
        return perf_counter_ns()


def main(root: Path) -> None:
    clock = Clock()
    experiment = {"id": "temperature"}
    header = JournalHeader(
        run_id=new_run_id(),
        t0_mono_ns=clock.monotonic_ns(),
        started_wall_ns=time_ns(),
        experiment_snapshot=experiment,
        experiment_digest=experiment_digest(experiment),
        bindings={},
    )
    writer = RunJournalWriter.create(root, header=header, clock=clock)
    try:
        seq = writer.record_sample((header.run_id, "probe"), clock.monotonic_ns(), 21.25, unit="C")
        if not writer.wait_for_durable(seq):
            raise RuntimeError("Could not persist the temperature sample")
    finally:
        # Deliberately omit finish("completed") to simulate an interrupted run.
        writer.close()

    (run,) = RecoveryScanner(root).recoverable_runs()
    bundle = export_run(run)
    print(f"Recovered {bundle.sample_count} sample from an interrupted run")
    print(bundle.long_csv.read_text(encoding="utf-8"), end="")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        main(Path(directory))
