"""Drive a program and record a loopback measurement without a desktop application."""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory

from protobench_engine.programs import ChannelSessionHandle, ProgramService
from protobench_engine.run_recording import RunCoordinator
from protobench_engine.runner import DryRunDriver, RunOutcome, RunnerPreflightError
from protobench_engine.session import ChannelSession
from protobench_engine.simulator import make_loopback_session
from protobench_engine.transport import ChannelState
from protobench_frames import Code, Command, Const, Field, Protocol, Receive, Settings
from protobench_storage.experiment import (
    ExperimentDocument,
    ProtocolRef,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    WaitStep,
)
from protobench_storage.journal import JOURNAL_FILENAME
from protobench_storage.recording import RunRecording
from protobench_storage.recovery import read_journal
from protobench_transports.ports import Clock


class Timer:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def call_at(self, t_ns: int, cb: Callable[[], None]) -> asyncio.TimerHandle:
        delay = max(0, t_ns - self.clock.monotonic_ns()) / 1e9
        return asyncio.get_running_loop().call_later(delay, cb)


async def drive_until(session: ChannelSession, ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not ready():
            session.drain_control()
            session.drain_bulk(session.clock.monotonic_ns(), force=True)
            await asyncio.sleep(0.001)


def open_recording(path: Path, clock: Clock, start_ns: int) -> RunRecording:
    return RunRecording(path, clock=clock, t0_mono_ns=start_ns)


class ProgramTests(unittest.IsolatedAsyncioTestCase):
    def test_dry_run_and_driver_both_refuse_invalid_wait(self) -> None:
        doc = ExperimentDocument("bad", "Bad", program=(WaitStep(id="wait"),))
        session = make_loopback_session("test")
        service = ProgramService(session.clock, Timer(session.clock))

        with self.assertRaises(RunnerPreflightError):
            DryRunDriver.run_document(doc)
        with self.assertRaises(RunnerPreflightError):
            service.start(doc, {}, {})
        self.assertTrue(service.preflight_issues)
        self.assertIsNone(service.runner)

    async def test_loopback_reply_is_recorded_before_completion(self) -> None:
        protocol = Protocol(
            blocks=(Code("code"), Const("sample", b"\x19")),
            commands=(Command("read", b"R", response=(Code("code"), Field("v", "u8"))),),
            settings=Settings(receive=Receive("fixed", size=2)),
        )
        doc = ExperimentDocument(
            "measurement",
            "Measurement",
            roles=(Role("meter", ProtocolRef("meter"), response_timeout_ms=2000),),
            series=(Series("signal", source=SeriesSource("meter", "read", "v")),),
            program=(
                SendStep(id="read", send=SendSpec("meter", "read")),
                RecordStep(id="save", series=("signal",)),
            ),
        )
        session = make_loopback_session("test")
        handles = {"test": ChannelSessionHandle(session, "program", protocol)}
        bindings = {"meter": "test"}
        timer = Timer(session.clock)
        with TemporaryDirectory() as folder:
            runs = RunCoordinator(Path(folder), open_recording)
            session.open()
            try:
                await drive_until(session, lambda: session.state is ChannelState.OPEN)
                job = runs.prepare(doc, bindings, handles, clock=session.clock)
                await drive_until(session, lambda: job.ready)
                self.assertIsNone(job.problem)
                service = job.attach(doc, bindings, handles, timer, lambda action: None)
                if service is None:
                    self.fail("Prepared run could not be attached")
                service.start(doc, bindings, handles)
                await drive_until(session, lambda: service.done is not None)
                self.assertIsInstance(service.service, ProgramService)
                self.assertIs(service.done and service.done.outcome, RunOutcome.COMPLETED)
                self.assertTrue(session.manual_allowed)
                self.assertTrue(runs.wait(5))
                self.assertIsNone(job.problem)
                log = read_journal(job.run_dir / JOURNAL_FILENAME)
                self.assertTrue(log.is_clean_finished)
                self.assertEqual([row.values["signal"] for row in log.rows()], [25])
            finally:
                runs.shutdown()
                session.close()
                await drive_until(session, lambda: session.state is ChannelState.CLOSED)
                self.assertTrue(runs.wait(5))


if __name__ == "__main__":
    unittest.main()
