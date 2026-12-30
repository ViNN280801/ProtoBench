"""Run history after first paint, export from disk and bounded coordinated shutdown."""

from __future__ import annotations

import csv
import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from PySide6.QtCore import QDeadlineTimer, QSize
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu
from pytestqt.qtbot import QtBot
from qt.layout_probe import clipped_widgets

import protobench_storage.recovery as recovery
from protobench.application.run_journal import RunJournalWriter
from protobench.application.settings import app_keys as keys
from protobench.domain.program.journal import LONG_CSV_HEADER, JournalHeader
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow

if TYPE_CHECKING:
    from protobench.application.run_recording import RunCoordinator
    from protobench.presentation.run_history import RunHistory


class _Clock:
    def monotonic_ns(self) -> int:
        return 1000


class _Runs:
    def __init__(self, root: Path):
        self.data_root = root
        self.active_ids: frozenset[str] = frozenset()
        self.closed = False

    def shutdown(self) -> None:
        self.closed = True
        self.active_ids = frozenset()

    def wait(self, timeout_s: float) -> bool:
        return self.closed


def _write(root: Path, key: str, *, complete: bool = False) -> Path:
    header = JournalHeader(key, 1000, 1_700_000_000_000_000_000, {"id": "Demo"}, "a" * 64, {})
    writer = RunJournalWriter.create(root, header=header, clock=_Clock())
    assert writer.finish("success") if complete else writer.close()
    return writer.run_dir


@pytest.fixture
def runs(tmp_path: Path) -> _Runs:
    return _Runs(tmp_path / "runs")


@pytest.fixture
def window(qtbot: QtBot, ui_ctx: UiContext, runs: _Runs) -> MainWindow:
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    ui_ctx.runs = cast("RunCoordinator", runs)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    return win


def _history(window: MainWindow, qtbot: QtBot) -> RunHistory:
    from protobench.presentation.run_history import RunHistory

    startup = QDeadlineTimer(5000)
    if not window.isVisible():
        # Startup queues history creation from the first paint, including on X11.
        with qtbot.waitSignal(window.first_painted, timeout=startup.remainingTime()):
            window.show()
    qtbot.waitUntil(
        lambda: window.findChild(RunHistory) is not None, timeout=startup.remainingTime()
    )
    dialog = window.findChild(RunHistory)
    assert dialog is not None
    qtbot.waitUntil(lambda: not dialog.busy)
    return dialog


def test_scan_skips_running_and_finishing_before_reading(
    runs: _Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(runs.data_root, "visible")
    _write(runs.data_root, "pending")
    _write(runs.data_root, "finishing")
    seen: list[str] = []
    read = recovery.read_journal

    def counted(path: Path, **kwargs: Any) -> recovery.JournalReadResult:
        seen.append(path.parent.name)
        return read(path, **kwargs)

    monkeypatch.setattr(recovery, "read_journal", counted)
    scanner = recovery.RecoveryScanner(runs.data_root)
    report = scanner.scan(exclude_ids=lambda: frozenset({"pending", "finishing"}))
    assert [s.run_id for s in report.runs] == ["visible"]
    assert seen == ["visible"]


def test_interrupted_run_offers_nonmodal_export_and_preserves_source(
    qtbot: QtBot, window: MainWindow, runs: _Runs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = _write(runs.data_root, "broken")
    before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    _write(runs.data_root, "finished", complete=True)
    _write(runs.data_root, "running")
    runs.active_ids = frozenset({"running"})
    target = tmp_path / "exports"
    target.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(target))
    dialog = _history(window, qtbot)
    assert dialog.isVisible() and not dialog.isModal()
    assert dialog.selector.count() == 2
    assert "broken" in dialog.selector.currentText()
    assert "finished" in dialog.selector.itemText(1)
    dialog.export_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    output = target / "broken"
    assert {p.name for p in output.iterdir()} == {
        "rows.csv",
        "long.csv",
        "experiment.json",
        "run.json",
        "journal.jsonl",
    }
    assert json.loads((output / "run.json").read_bytes())["clean_finished"] is False
    assert str(output) in dialog.status.text()
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == before
    marker = b"keep"
    (output / "rows.csv").write_bytes(marker)
    dialog.export_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.status.text() == window.ctx.t("run_history.exists")
    assert (output / "rows.csv").read_bytes() == marker
    dialog.close()
    assert not dialog.isVisible()
    window.run_logs.trigger()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.isVisible()
    window.ctx.translator.set_language("ru")
    assert dialog.windowTitle() == window.ctx.t("run_history.title")
    assert dialog.export_button.text() == window.ctx.t("run_history.export")


def test_clean_runs_are_manual_only_and_refresh_omits_live_runs(
    qtbot: QtBot, window: MainWindow, runs: _Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(runs.data_root, "done", complete=True)
    dialog = _history(window, qtbot)
    assert not dialog.isVisible()
    window.run_logs.trigger()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.isVisible() and "done" in dialog.selector.currentText()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: "")
    dialog.export_button.click()
    assert not dialog.busy
    runs.active_ids = frozenset({"done"})
    dialog.refresh_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.selector.count() == 0 and not dialog.export_button.isEnabled()


def test_scan_starts_after_paint_and_filters_again_at_delivery(
    qtbot: QtBot, window: MainWindow, runs: _Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(runs.data_root, "finishing")
    started = threading.Event()
    release = threading.Event()
    events: list[str] = []
    scan = recovery.RecoveryScanner.scan

    def slow(scanner: recovery.RecoveryScanner, **_kwargs: object) -> recovery.RecoveryReport:
        assert threading.current_thread() is not threading.main_thread()
        events.append("scan")
        report = scan(scanner)
        started.set()
        assert release.wait(3)
        return report

    monkeypatch.setattr(recovery.RecoveryScanner, "scan", slow)
    window.first_painted.connect(lambda: events.append("paint"))
    window.show()
    try:
        qtbot.waitUntil(started.is_set, timeout=2000)
        assert events == ["paint", "scan"]
        runs.active_ids = frozenset({"finishing"})
    finally:
        release.set()
    dialog = _history(window, qtbot)
    assert not dialog.isVisible() and dialog.selector.count() == 0


def test_shutdown_requests_every_stop_before_detaching_channels(
    window: MainWindow, runs: _Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.new_session()
    order: list[str] = []
    for session in window.sessions.sessions:
        tab = window.tab_for(session)
        monkeypatch.setattr(tab.programs, "request_shutdown", lambda: order.append("stop"))
        monkeypatch.setattr(tab.programs, "shutdown", lambda: order.append("program"))
        monkeypatch.setattr(tab, "shutdown", lambda: order.append("channel"))

    def close_writer() -> None:
        order.append("writer")
        runs.closed = True

    monkeypatch.setattr(runs, "shutdown", close_writer)
    window.shutdown()
    window.shutdown()
    assert order == ["stop", "stop", "program", "program", "writer", "channel", "channel"]


def test_export_losing_directory_creation_race_preserves_the_winner(
    qtbot: QtBot, window: MainWindow, runs: _Runs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(runs.data_root, "lost")
    dialog = _history(window, qtbot)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    out = tmp_path / "lost"
    mkdir = Path.mkdir

    def compete(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == out and not self.exists():
            mkdir(self)
            (self / "rows.csv").write_bytes(b"keep")
        mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", compete)
    dialog.export_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.status.text() == window.ctx.t("run_history.exists")
    assert list(out.iterdir()) == [out / "rows.csv"]
    assert (out / "rows.csv").read_bytes() == b"keep"


def test_export_runs_off_thread_and_surfaces_read_errors(
    qtbot: QtBot, window: MainWindow, runs: _Runs, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.presentation import run_history

    _write(runs.data_root, "failed")
    dialog = _history(window, qtbot)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    started = threading.Event()
    release = threading.Event()

    def fail(*args: object, **kwargs: object) -> None:
        assert threading.current_thread() is not threading.main_thread()
        started.set()
        assert release.wait(3)
        raise OSError()

    monkeypatch.setattr(run_history, "export_run", fail)
    dialog.export_button.click()
    try:
        qtbot.waitUntil(started.is_set, timeout=2000)
        assert dialog.busy and not dialog.export_button.isEnabled()
        assert not dialog.refresh_button.isEnabled()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.status.text() == window.ctx.t("run_history.export_failed")
    assert dialog.export_button.isEnabled()


def test_scan_failure_visible_and_empty_profile_does_not_offer_export(
    qtbot: QtBot, window: MainWindow, runs: _Runs, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = _history(window, qtbot)
    assert not dialog.isVisible() and not runs.data_root.exists()

    def fail(*args: object, **kwargs: object) -> None:
        raise PermissionError()

    monkeypatch.setattr(recovery.RecoveryScanner, "scan", fail)
    window.run_logs.trigger()
    qtbot.waitUntil(lambda: not dialog.busy)
    assert dialog.status.text() == window.ctx.t("run_history.scan_failed")
    assert not dialog.export_button.isEnabled()


def test_no_scan_without_runtime(qtbot: QtBot, ui_ctx: UiContext) -> None:
    from protobench.presentation.run_history import RunHistory

    ui_ctx.runs = None
    ui_ctx.settings.set(keys.CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    qtbot.addWidget(window)
    with qtbot.waitSignal(window.first_painted):
        window.show()
    assert not window.run_logs.isEnabled()
    assert window.findChild(RunHistory) is None


def test_history_file_action_and_layout_follow_language_theme_and_size(
    qtbot: QtBot, window: MainWindow, runs: _Runs
) -> None:
    _write(runs.data_root, "run-20261226T211222000000Z-3e5fcbb3")
    dialog = _history(window, qtbot)
    dialog.close()
    menu = window.findChild(QMenu, "menu_file")
    assert menu is not None and window.run_logs in menu.actions()
    window.run_logs.trigger()
    qtbot.waitUntil(lambda: dialog.isVisible() and not dialog.busy)
    try:
        for lang, theme in (("en", "light"), ("ru", "dark")):
            window.ctx.themes.apply(theme)
            window.ctx.translator.set_language(lang)
            assert window.run_logs.text() == window.ctx.t("run_history.action")
            assert dialog.status.text() == window.ctx.t("run_history.found", count=1)
            assert window.ctx.t("run_history.interrupted") in dialog.selector.currentText()
            for large in (False, True):
                window.resize(QSize(1920, 1080) if large else window.minimumSize())
                dialog.resize(QSize(960, 600) if large else dialog.minimumSizeHint())
                QApplication.processEvents()
                QApplication.processEvents()
                assert clipped_widgets(dialog) == []
    finally:
        window.ctx.themes.apply("light")


def test_interrupted_export_restores_samples_missing_from_recording_csv(
    qtbot: QtBot, window: MainWindow, runs: _Runs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    header = JournalHeader("lost", 1000, 1_700_000_000_000_000_000, {}, "b" * 64, {})
    writer = RunJournalWriter.create(runs.data_root, header=header, clock=_Clock())
    writer.record_sample(("lost", "v"), 1000, 2.5)
    assert writer.close()
    with writer.layout.recording_csv.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerow(LONG_CSV_HEADER)
    dialog = _history(window, qtbot)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    dialog.export_button.click()
    qtbot.waitUntil(lambda: not dialog.busy)
    dest = tmp_path / "lost"
    with (dest / "long.csv").open(encoding="utf-8", newline="") as result:
        assert [row[1:3] for row in list(csv.reader(result))[1:]] == [["v", "2.5"]]
    assert dialog.status.text() == window.ctx.t("run_history.partial", folder=str(dest))
    meta = json.loads((dest / "run.json").read_bytes())
    assert meta["recovery"]["recording_truncated"]
    assert meta["recovery"]["samples_from_journal"] == 1
