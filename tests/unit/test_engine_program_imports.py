"""Desktop clients and independent program drivers share one set of types."""

from protobench_engine import (
    monitor,
    program_ports,
    programs,
    run_journal,
    run_recording,
    runner,
    sample_block,
    schedule,
    series_store,
)
from protobench_transports.clock import PerfCounterClock
from protobench_transports.ports import Clock

from protobench.application import ports
from protobench.application import programs as legacy_programs
from protobench.application import run_journal as legacy_journal
from protobench.application import run_recording as legacy_recording
from protobench.application import series_store as legacy_series
from protobench.application.transport import ports as transport_ports
from protobench.domain import sample_block as legacy_samples
from protobench.domain.program import monitor as legacy_monitor
from protobench.domain.program import runner as legacy_runner
from protobench.domain.program import schedule as legacy_schedule


def test_application_and_engine_share_driver_ports() -> None:
    assert ports.Clock is transport_ports.Clock is Clock
    assert legacy_programs.PerfCounterClock is programs.PerfCounterClock is PerfCounterClock
    assert ports.Timer is program_ports.Timer
    assert ports.SessionHandle is program_ports.SessionHandle
    assert ports.TransactionHandle is program_ports.TransactionHandle
    assert legacy_programs.ChannelSessionHandle is programs.ChannelSessionHandle
    assert legacy_programs.ProgramService is programs.ProgramService


def test_legacy_programs_keep_engine_identity_and_recording_types() -> None:
    assert legacy_monitor.guard_severity is monitor.guard_severity
    assert legacy_schedule.PeriodGrid is schedule.PeriodGrid
    assert legacy_runner.ProgramRunner is runner.ProgramRunner
    assert legacy_runner.RunState is runner.RunState
    assert legacy_runner.Done is runner.Done
    assert legacy_samples.SampleWindow is sample_block.SampleWindow
    assert legacy_series.SeriesStore is series_store.SeriesStore
    assert legacy_journal.JournaledProgramService is run_journal.JournaledProgramService
    assert legacy_recording.RunCoordinator is run_recording.RunCoordinator
    assert legacy_recording.RunRecordingJob is run_recording.RunRecordingJob
