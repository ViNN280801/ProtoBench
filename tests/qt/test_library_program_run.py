"""End-to-end Flow A tests in real MainWindow with loopback TCP simulator."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog
from pytestqt.qtbot import QtBot

from protobench import lazy
from protobench.application.photometer_example import (
    photometer_connection_profile,
    photometer_protocol_draft,
    upsert_example_profile,
)
from protobench.application.protocol_editor import Row
from protobench.application.settings.app_keys import CONFIRM_EXIT
from protobench.domain.model.experiment import (
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
    StepKind,
)
from protobench.domain.program.runner import RunOutcome, RunState
from protobench.domain.transport import ChannelState
from protobench.infrastructure.photometer_example_server import PhotometerExampleServer
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.presentation import messages
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.protocol.library_browser import ProgramLibraryDialog
from protobench.presentation.session_tab import SessionTab

pytestmark = pytest.mark.qt


def _lib_snapshot(root: Path) -> dict[str, tuple[str, int]]:
    return {
        str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _write_protocol(files: EditorFiles, root: Path, pid: str, version: str) -> dict[str, str]:
    draft = (
        photometer_protocol_draft(f"Synthetic {pid}", "0.1.0.0")
        .change(Row(), "protocol.id", pid)
        .change(Row(), "protocol.version", version)
    )
    doc = files.codec.validate(draft.tree())
    (root / f"{pid}.json").write_bytes(files.codec.encode(doc))
    return {
        "kind": "protocol",
        "id": pid,
        "version": version,
        "digest": doc.digest,
        "path": f"{pid}.json",
    }


def _write_program(root: Path, model: ExperimentDocument) -> dict[str, str]:
    from protobench.infrastructure.formats import ExperimentCodec

    codec = ExperimentCodec(lazy.load)
    raw = codec.encode(codec.from_model(model))
    (root / f"{model.id}.json").write_bytes(raw)
    return {
        "kind": "program",
        "id": model.id,
        "version": "1.0.0",
        "digest": hashlib.sha256(raw).hexdigest(),
        "path": f"{model.id}.json",
    }


@pytest.fixture
def run_bundle(tmp_path: Path, ui_ctx: UiContext) -> tuple[EditorFiles, Path, Any]:
    root = tmp_path / "library"
    root.mkdir()
    files = EditorFiles(lazy.load, "0.1.0.0", root)
    p1 = _write_protocol(files, root, "proto_alpha", "2024-01-15")
    p2 = _write_protocol(files, root, "proto_beta", "2025-06-30")
    (root / "manifest.json").write_text(json.dumps({"entries": [p1, p2]}), encoding="utf-8")

    simple = ExperimentDocument(
        id="prog_simple",
        name="Simple loopback starter",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1500,
            ),
        ),
        program=(
            SendStep(id="s_measure", send=SendSpec(role="meter", command="measure")),
            LogStep(id="l_done", message="measured"),
        ),
    )
    dual = ExperimentDocument(
        id="prog_dual",
        name="Dual protocol starter",
        app_version="0.1.0.0",
        roles=(
            Role(
                "r_alpha",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1500,
            ),
            Role(
                "r_beta",
                ProtocolRef(id="proto_beta", version="2025-06-30", file="proto_beta.json"),
                response_timeout_ms=1500,
            ),
        ),
        program=(LogStep(id="l_done", message="both protocols ready"),),
    )
    (root / "programs_manifest.json").write_text(
        json.dumps({"entries": [_write_program(root, simple), _write_program(root, dual)]}),
        encoding="utf-8",
    )
    ui_ctx.protocol_files = lambda: files
    return files, root, files.program_entries()


@pytest.fixture
def modal_guard(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def fake_inform(*args: Any, **kwargs: Any) -> None:
        calls.append(args)

    def no_file_dialog(*args: Any, **kwargs: Any) -> tuple[str, str]:
        raise AssertionError("unexpected file dialog in library flow A")

    monkeypatch.setattr(messages, "inform", fake_inform)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", no_file_dialog)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", no_file_dialog)
    return calls


def _click_entry_in_dialog(program_key: str) -> None:
    attempts = {"left": 400}
    fired = {"done": False}

    def step() -> None:
        if fired["done"]:
            return
        modal = QApplication.activeModalWidget()
        if isinstance(modal, ProgramLibraryDialog) and modal.isVisible():
            open_rect = modal.open_copy_button.geometry()
            other_rect = modal.create_copies_button.geometry()
            if not open_rect.intersects(other_rect) and modal.open_copy_button.isEnabled():
                fired["done"] = True
                for index, entry in enumerate(modal._entries):
                    if entry.key == program_key:
                        modal.entry_combo.setCurrentIndex(index)
                        break
                QTest.mouseClick(modal.open_copy_button, Qt.MouseButton.LeftButton)
                return
        attempts["left"] -= 1
        if attempts["left"] > 0:
            QTimer.singleShot(10, step)

    QTimer.singleShot(0, step)


def _configure_tcp_client(tab: SessionTab, ui_ctx: UiContext, port: int) -> None:
    profile = photometer_connection_profile(f"Loopback {port}", port)
    entry, all_entries = upsert_example_profile(ui_ctx.connection_files, profile)
    tab.panel.set_profiles(list(all_entries))
    tab.panel.apply_draft(profile.channel, entry)


def _close_channel(qtbot: QtBot, tab: SessionTab) -> None:
    channel = tab.panel.channel
    if channel is not None and channel.state not in (ChannelState.CLOSED, ChannelState.FAILED):
        channel.close()
        try:
            qtbot.waitUntil(
                lambda: channel.state in (ChannelState.CLOSED, ChannelState.FAILED),
                timeout=3000,
            )
        except Exception:
            pass


def _make_window(qtbot: QtBot, ui_ctx: UiContext) -> MainWindow:
    ui_ctx.settings.set(CONFIRM_EXIT, False)
    window = MainWindow(ui_ctx)
    window.show()
    QApplication.processEvents()
    return window


def _shutdown_window(qtbot: QtBot, window: MainWindow) -> None:
    for tab in list(window._tab_of.values()):
        _close_channel(qtbot, tab)
    window.shutdown()
    window.close()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def test_flow_a_mouse_click_connects_binds_and_runs_to_finished(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    modal_guard: list[tuple[Any, ...]],
) -> None:
    _files, lib_root, entries = run_bundle
    snapshot = _lib_snapshot(lib_root)
    server = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    server.start()
    window = _make_window(qtbot, ui_ctx)
    try:
        session = window.sessions.current()
        assert session is not None
        tab = window.tab_for(session)
        _configure_tcp_client(tab, ui_ctx, server.port)
        channel = tab.panel.channel
        assert channel is not None and channel.state is ChannelState.CLOSED
        assert tab.panel.connect_button.isEnabled()
        prog = tab.programs
        tab.work.setCurrentWidget(prog)
        QApplication.processEvents()

        _click_entry_in_dialog("prog_simple")
        QTest.mouseClick(prog.library_programs_button, Qt.MouseButton.LeftButton)

        assert modal_guard == []
        assert prog._editor.path is not None and prog._editor.path.is_file()
        program_path = prog._editor.path
        assert program_path.parent.parent.name == "library_copies"
        assert program_path.parent.parent != lib_root
        assert not program_path.is_relative_to(lib_root)
        assert tab.protocol.filename is not None and tab.protocol.filename.is_file()
        assert tab.protocol.filename.parent == program_path.parent
        assert tab.protocol.reference_entry is None
        assert tab.protocol.draft.record(Row())["protocol"]["id"] == "proto_alpha"
        assert not tab.protocol.dirty

        qtbot.waitUntil(lambda: channel.state is ChannelState.OPEN, timeout=5000)
        qtbot.waitUntil(
            lambda: (
                prog.bindings().get("meter") == channel.session_id
                and channel.session_id in prog._handles
            ),
            timeout=5000,
        )
        assert prog.preflight_issues() == ()
        assert prog.editor.preflight_issues(bindings=prog.bindings()) == ()

        assert prog.start_run() is True
        qtbot.waitUntil(
            lambda: prog.controller.state is RunState.FINISHED,
            timeout=10000,
        )
        done = prog.controller.done
        assert done is not None and done.outcome is RunOutcome.COMPLETED and done.error is None
        assert "measure" in server.command_names()
        assert entries and _lib_snapshot(lib_root) == snapshot
    finally:
        _shutdown_window(qtbot, window)
        server.close()


def test_flow_a_multi_protocol_tabs_and_deferred_binding_until_open(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    modal_guard: list[tuple[Any, ...]],
) -> None:
    _files, _lib_root, _entries = run_bundle
    srv1 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv2 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv1.start()
    srv2.start()
    window = _make_window(qtbot, ui_ctx)
    try:
        first_session = window.sessions.current()
        assert first_session is not None
        tab1 = window.tab_for(first_session)
        origin_sid = tab1.session.id
        _configure_tcp_client(tab1, ui_ctx, srv1.port)
        ch1 = tab1.panel.channel
        assert ch1 is not None
        QTest.mouseClick(tab1.panel.connect_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: ch1.state is ChannelState.OPEN, timeout=5000)

        prog = tab1.programs
        tab1.work.setCurrentWidget(prog)
        QApplication.processEvents()
        _click_entry_in_dialog("prog_dual")
        QTest.mouseClick(prog.library_programs_button, Qt.MouseButton.LeftButton)

        assert modal_guard == []
        assert len(window.sessions.sessions) == 2
        other_session = next(s for s in window.sessions.sessions if s.id != origin_sid)
        tab2 = window.tab_for(other_session)
        assert tab2 is not tab1
        assert tab1.protocol.draft.record(Row())["protocol"]["id"] == "proto_alpha"
        assert tab2.protocol.draft.record(Row())["protocol"]["id"] == "proto_beta"

        # Already-open origin channel is kept open and bound immediately.
        assert ch1.state is ChannelState.OPEN
        qtbot.waitUntil(lambda: prog.bindings().get("r_alpha") == ch1.session_id, timeout=5000)
        assert ch1.session_id in prog._handles
        assert tab2.panel.channel is not None
        assert tab2.panel.channel.state is ChannelState.CLOSED
        assert prog.bindings().get("r_beta") != ch1.session_id
        assert window._status.code == "library.program_run_pending"
        assert window._status.arguments().get("path") == str(prog._editor.path)
        assert ui_ctx.t("library.program_run_pending", path=str(prog._editor.path))

        # Connecting the second session later auto-applies the queued role binding.
        _configure_tcp_client(tab2, ui_ctx, srv2.port)
        assert tab2.panel.connect_button.isEnabled()
        QTest.mouseClick(tab2.panel.connect_button, Qt.MouseButton.LeftButton)
        ch2 = tab2.panel.channel
        assert ch2 is not None
        qtbot.waitUntil(lambda: ch2.state is ChannelState.OPEN, timeout=5000)
        qtbot.waitUntil(
            lambda: (
                prog.bindings().get("r_beta") == ch2.session_id and ch2.session_id in prog._handles
            ),
            timeout=5000,
        )
        assert prog.bindings().get("r_alpha") == ch1.session_id
        assert prog.preflight_issues() == ()
    finally:
        _shutdown_window(qtbot, window)
        srv1.close()
        srv2.close()


def test_flow_a_discard_cancel_materializes_and_changes_nothing(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    monkeypatch: pytest.MonkeyPatch,
    modal_guard: list[tuple[Any, ...]],
) -> None:
    _files, lib_root, _entries = run_bundle
    lib_snapshot = _lib_snapshot(lib_root)
    window = _make_window(qtbot, ui_ctx)
    try:
        session = window.sessions.current()
        assert session is not None
        tab = window.tab_for(session)
        prog = tab.programs
        prog._editor.add_step(StepKind.LOG)
        assert prog._editor.document.modified is True
        dirty_model = prog._editor.model
        proto_before = tab.protocol.draft.tree()
        asks: list[Any] = []

        def reject_ask(*args: Any, **kwargs: Any) -> int:
            asks.append(args)
            return 1

        monkeypatch.setattr(messages, "ask", reject_ask)
        tab.work.setCurrentWidget(prog)
        _click_entry_in_dialog("prog_simple")
        QTest.mouseClick(prog.library_programs_button, Qt.MouseButton.LeftButton)

        assert modal_guard == []
        assert len(asks) == 1
        assert prog._editor.model is dirty_model
        assert prog._editor.document.modified is True
        assert tab.protocol.draft.tree() == proto_before
        assert tab.protocol.filename is None
        assert len(window.sessions.sessions) == 1
        assert not (Path(ui_ctx.settings_path).parent / "library_copies").exists()
        assert _lib_snapshot(lib_root) == lib_snapshot
    finally:
        _shutdown_window(qtbot, window)


def _open_program_via_mouse(tab: SessionTab, program_key: str) -> None:
    prog = tab.programs
    tab.work.setCurrentWidget(prog)
    QApplication.processEvents()
    _click_entry_in_dialog(program_key)
    QTest.mouseClick(prog.library_programs_button, Qt.MouseButton.LeftButton)


def _open_user_tcp_channel(
    window: MainWindow, qtbot: QtBot, ui_ctx: UiContext, port: int
) -> tuple[SessionTab, Any]:
    session = window.new_session()
    assert session is not None
    tab = window.tab_for(session)
    _configure_tcp_client(tab, ui_ctx, port)
    ch = tab.panel.channel
    assert ch is not None
    QTest.mouseClick(tab.panel.connect_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: ch.state is ChannelState.OPEN, timeout=5000)
    window._sync_program_sessions()
    return tab, ch


def test_pending_auto_target_keeps_manual_rebind_after_target_opens(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    modal_guard: list[tuple[Any, ...]],
) -> None:
    _files, _lib_root, _entries = run_bundle
    srv1 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv2 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv1.start()
    srv2.start()
    window = _make_window(qtbot, ui_ctx)
    try:
        cur_session = window.sessions.current()
        assert cur_session is not None
        origin = window.tab_for(cur_session)
        assert origin.panel.channel is not None
        assert origin.panel.channel.state is ChannelState.CLOSED
        _open_program_via_mouse(origin, "prog_simple")

        prog = origin.programs
        origin_sid = origin.session.id
        assert origin.panel.channel.state is ChannelState.CLOSED
        assert origin_sid in window._library_role_targets

        _user_tab, ch_user = _open_user_tcp_channel(window, qtbot, ui_ctx, srv2.port)
        assert ch_user.session_id in prog._handles

        assert prog.rebind_role("meter", ch_user.session_id) is True
        assert prog.bindings().get("meter") == ch_user.session_id
        window._sync_program_sessions()
        window._sync_program_sessions()
        assert prog.bindings().get("meter") == ch_user.session_id

        # Auto-target channel opens later and several session syncs run.
        _configure_tcp_client(origin, ui_ctx, srv1.port)
        ch_target = origin.panel.channel
        assert ch_target is not None
        QTest.mouseClick(origin.panel.connect_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: ch_target.state is ChannelState.OPEN, timeout=5000)
        for _ in range(3):
            window._sync_program_sessions()
            QApplication.processEvents()

        assert ch_target.session_id in prog._handles
        assert prog.bindings().get("meter") == ch_user.session_id
        assert origin_sid not in window._library_role_targets
        assert modal_guard == []
    finally:
        _shutdown_window(qtbot, window)
        srv1.close()
        srv2.close()


def test_auto_bound_role_keeps_manual_rebind_via_binding_panel(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    modal_guard: list[tuple[Any, ...]],
) -> None:
    _files, _lib_root, _entries = run_bundle
    srv1 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv2 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv1.start()
    srv2.start()
    window = _make_window(qtbot, ui_ctx)
    try:
        session = window.sessions.current()
        assert session is not None
        origin = window.tab_for(session)
        _configure_tcp_client(origin, ui_ctx, srv1.port)
        ch1 = origin.panel.channel
        assert ch1 is not None

        _open_program_via_mouse(origin, "prog_simple")
        prog = origin.programs
        origin_sid = origin.session.id
        qtbot.waitUntil(lambda: ch1.state is ChannelState.OPEN, timeout=5000)
        qtbot.waitUntil(lambda: prog.bindings().get("meter") == ch1.session_id, timeout=5000)
        assert ch1.session_id in prog._handles

        _user_tab, ch2 = _open_user_tcp_channel(window, qtbot, ui_ctx, srv2.port)
        assert ch2.session_id in prog._handles

        prog._on_binding_panel_changed("meter", ch2.session_id)
        assert prog.bindings().get("meter") == ch2.session_id
        for _ in range(3):
            window._sync_program_sessions()
            QApplication.processEvents()

        assert prog.bindings().get("meter") == ch2.session_id
        assert origin_sid not in window._library_role_targets
        assert modal_guard == []
    finally:
        _shutdown_window(qtbot, window)
        srv1.close()
        srv2.close()


def test_manual_rebind_cancels_only_that_roles_pending_auto_target(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    modal_guard: list[tuple[Any, ...]],
) -> None:
    _files, _lib_root, _entries = run_bundle
    srv1 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv2 = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    srv_user = PhotometerExampleServer(reply_delay_ms=2, measurement_delay_ms=2)
    for srv in (srv1, srv2, srv_user):
        srv.start()
    window = _make_window(qtbot, ui_ctx)
    try:
        session = window.sessions.current()
        assert session is not None
        origin = window.tab_for(session)
        _open_program_via_mouse(origin, "prog_dual")

        origin_sid = origin.session.id
        prog = origin.programs
        pending = window._library_role_targets.get(origin_sid)
        assert pending is not None
        assert set(pending[1]) == {"r_alpha", "r_beta"}
        assert origin.panel.channel is not None
        assert origin.panel.channel.state is ChannelState.CLOSED

        _user_tab, ch_user = _open_user_tcp_channel(window, qtbot, ui_ctx, srv_user.port)
        assert prog.rebind_role("r_alpha", ch_user.session_id) is True
        after_manual = window._library_role_targets.get(origin_sid)
        assert after_manual is not None and set(after_manual[1]) == {"r_beta"}

        # Open both auto-target channels; role 1 must stay on user choice, role 2 auto-binds.
        _configure_tcp_client(origin, ui_ctx, srv1.port)
        ch_target_a = origin.panel.channel
        assert ch_target_a is not None
        QTest.mouseClick(origin.panel.connect_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: ch_target_a.state is ChannelState.OPEN, timeout=5000)

        other_session = next(
            s for s in window.sessions.sessions if s.id not in (origin_sid, _user_tab.session.id)
        )
        other_tab = window.tab_for(other_session)
        _configure_tcp_client(other_tab, ui_ctx, srv2.port)
        ch_target_b = other_tab.panel.channel
        assert ch_target_b is not None
        QTest.mouseClick(other_tab.panel.connect_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: ch_target_b.state is ChannelState.OPEN, timeout=5000)

        qtbot.waitUntil(
            lambda: (
                ch_target_b.session_id in prog._handles
                and prog.bindings().get("r_beta") == ch_target_b.session_id
            ),
            timeout=5000,
        )
        for _ in range(3):
            window._sync_program_sessions()
            QApplication.processEvents()

        assert prog.bindings().get("r_alpha") == ch_user.session_id
        assert prog.bindings().get("r_beta") == ch_target_b.session_id
        assert origin_sid not in window._library_role_targets
        assert modal_guard == []
    finally:
        _shutdown_window(qtbot, window)
        for srv in (srv1, srv2, srv_user):
            srv.close()


def test_stale_library_role_targets_pruned_on_program_replace_and_missing_tab(
    qtbot: QtBot,
    ui_ctx: UiContext,
    run_bundle: tuple[EditorFiles, Path, Any],
    modal_guard: list[tuple[Any, ...]],
    tmp_path: Path,
) -> None:
    from protobench.infrastructure.formats import ExperimentCodec

    _files, _lib_root, _entries = run_bundle
    window = _make_window(qtbot, ui_ctx)
    try:
        cur_session = window.sessions.current()
        assert cur_session is not None
        origin = window.tab_for(cur_session)
        _open_program_via_mouse(origin, "prog_simple")
        origin_sid = origin.session.id
        assert origin_sid in window._library_role_targets

        other_model = ExperimentDocument(
            id="prog_other_local",
            name="Other local program",
            app_version="0.1.0.0",
            roles=(
                Role(
                    "other_role",
                    ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                    response_timeout_ms=1000,
                ),
            ),
            program=(LogStep(id="l_only", message="nothing sent"),),
        )
        codec = ExperimentCodec(lazy.load)
        other_path = tmp_path / "other_local.json"
        other_path.write_bytes(codec.encode(codec.from_model(other_model)))
        assert origin.programs.open_from_path(other_path, discard=True) is True
        assert origin_sid not in window._library_role_targets

        # A stale entry whose origin tab or model no longer matches is dropped on sync.
        window._library_role_targets["s_missing_origin"] = (other_model, {"x": "y"})
        window._library_role_targets[origin_sid] = (other_model, {"stale_role": "s1"})
        window._sync_program_sessions()
        assert "s_missing_origin" not in window._library_role_targets
        assert origin_sid not in window._library_role_targets
        assert modal_guard == []
    finally:
        _shutdown_window(qtbot, window)
