"""W26 review fix Qt regression tests (timer, undo, prompts, wiring, tree, i18n)."""

from __future__ import annotations

import importlib
import json
from dataclasses import replace as dc_replace
import threading
import time
from pathlib import Path
from typing import Any, cast

import pytest
from PySide6.QtCore import Qt, qInstallMessageHandler
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QComboBox, QAbstractItemView, QApplication, QFileDialog

from protobench.application.experiment_editor import EditMode, ExperimentEditor
from protobench.application.experiment_editor_run import ProgramRunController
from protobench.application.programs import PerfCounterClock
from protobench.domain.model.experiment import LoopStep, OnError, RecordStep, SendStep, StepKind
from protobench.domain.program.runner import RunState
from protobench.domain.transport import TxStatus
from protobench.domain.validation import Level, issue
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation import messages
from protobench_ui.presentation.areas.programs import _ADD_KIND_ORDER, ProgramsArea
from protobench.presentation.context import UiContext
from protobench.presentation.main_window import MainWindow
from protobench.presentation.program_tab import qt_timer as qt_timer_mod
from protobench.presentation.program_tab.qt_timer import QtTimer
from protobench.presentation.program_tab.step_model import StepTreeModel
from unit.test_w25_support import FakeClock, FakeHandle, FakeTimer

from qt.test_w26_program_tab import s5_like_tree


def _codec() -> ExperimentCodec:
    return ExperimentCodec(importlib.import_module)


def _files() -> Files:
    return Files(_codec(), "0.1.0.0")


def _edit_mode(editor: ExperimentEditor) -> EditMode:
    return editor.mode


def _is_modified(editor: ExperimentEditor) -> bool:
    return editor.document.modified


def _pump(seconds: float) -> None:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.005)


def test_qt_timer_ceiling_after_close_and_cancel(
    qtbot: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_ms: list[int] = []
    created: list[Any] = []

    class Sig:
        def connect(self, fn: Any) -> None:
            self.fn = fn

    class FQT:
        def __init__(self, parent: Any = None) -> None:
            self.timeout = Sig()
            self.deleted = False
            created.append(self)

        def setSingleShot(self, value: bool) -> None:
            pass

        def setTimerType(self, value: Any) -> None:
            pass

        def start(self, ms: int) -> None:
            started_ms.append(ms)

        def stop(self) -> None:
            pass

        def deleteLater(self) -> None:
            self.deleted = True

    monkeypatch.setattr(qt_timer_mod, "QTimer", FQT)
    clock = FakeClock(1_000_000_000_000)
    qt = QtTimer(None, clock)
    qt.call_at(clock.now_ns + 1_500_000, lambda: None)
    qt.call_at(clock.now_ns + 500_000, lambda: None)
    qt.call_at(clock.now_ns, lambda: None)
    assert started_ms == [2, 1, 0]
    fired: list[int] = []
    pending = qt.call_at(clock.now_ns + 10_000_000, lambda: fired.append(1))
    pending.cancel()
    assert cast("Any", pending).done is True and created[-1].deleted
    qt.close()
    qt.close()
    n_before = len(created)
    late = qt.call_at(clock.now_ns, lambda: fired.append(2))
    assert cast("Any", late).done is True and len(created) == n_before
    _pump(0.02)
    assert fired == []


def test_qt_timer_real_deadline_cross_thread_and_no_warnings(qtbot: Any) -> None:
    clock = PerfCounterClock()
    qt = QtTimer(None, clock)
    warnings: list[str] = []

    def handler(mode: Any, context: Any, msg: str) -> None:
        warnings.append(msg)

    old = qInstallMessageHandler(handler)
    try:
        due_ns = clock.monotonic_ns() + 1_500_000
        fired_at: list[int] = []
        qt.call_at(due_ns, lambda: fired_at.append(clock.monotonic_ns()))
        qtbot.waitUntil(lambda: len(fired_at) == 1, timeout=2000)
        assert fired_at[0] >= due_ns

        main_ident = threading.get_ident()
        cb_threads: list[int] = []
        scheduled_done = threading.Event()
        handles: list[Any] = []

        def worker() -> None:
            handles.append(
                qt.call_at(clock.monotonic_ns(), lambda: cb_threads.append(threading.get_ident()))
            )
            handles.append(
                qt.call_at(clock.monotonic_ns() + 5_000_000_000, lambda: cb_threads.append(-1))
            )
            handles[1].cancel()
            scheduled_done.set()

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=2.0)
        assert scheduled_done.is_set()
        qtbot.waitUntil(lambda: len(cb_threads) == 1, timeout=2000)
        assert cb_threads[0] == main_ident
        handles[0].cancel()
        qt.close()
    finally:
        qInstallMessageHandler(old)
    bad = [w for w in warnings if "Timers cannot be started" in w or "Timers can only be used" in w]
    assert bad == [], bad


def test_qt_timer_loop_churn_bounded_and_callbacks_not_early(qtbot: Any) -> None:
    clock = PerfCounterClock()
    qt = QtTimer(None, clock)
    calls: list[int] = []
    early: list[int] = []
    orig_call = qt.call_at

    def wrapped(t_ns: int, cb: Any) -> Any:
        calls.append(t_ns)

        def checked() -> None:
            if clock.monotonic_ns() < t_ns:
                early.append(t_ns)
            cb()

        return orig_call(t_ns, checked)

    qt.call_at = wrapped  # type: ignore[method-assign]
    tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "pt15",
        "name": "pt15",
        "roles": [{"id": "meter", "protocol": {"id": "meter_proto"}, "response_timeout_ms": 500}],
        "program": [
            {
                "id": "lp",
                "kind": "loop",
                "count": 15,
                "period_ms": 5,
                "steps": [
                    {
                        "id": "s",
                        "kind": "send",
                        "send": {"role": "meter", "command": "c", "timeout_ms": 500},
                    }
                ],
            }
        ],
    }
    doc = _codec().validate(tree)
    ctl = ProgramRunController(clock, qt)
    handle = FakeHandle("s1", auto_status=TxStatus.ANSWERED)
    assert ctl.start(doc.experiment, {"meter": "s1"}, {"s1": handle})
    qtbot.waitUntil(lambda: ctl.state is RunState.FINISHED, timeout=3000)
    qt.close()
    sent = sum(1 for s in handle.sent if s.command_id == "c")
    assert sent == 15
    assert early == []
    assert len(calls) < 15 * 8, f"timer churn too high: {len(calls)}"


def _make_area(qtbot: Any, ctx: UiContext, tree: dict[str, Any] | None = None) -> ProgramsArea:
    codec = _codec()
    files = _files()
    doc = codec.validate(tree or s5_like_tree())
    handle = FakeHandle("sess-1", auto_status=TxStatus.ANSWERED, finish_on_cancel=True)
    area = ProgramsArea(
        ctx,
        codec=codec,
        files=files,
        handles={"sess-1": handle},
        bindings={"meter": "sess-1"},
        editor=ExperimentEditor(doc.experiment, codec=codec, files=files),
    )
    qtbot.addWidget(area)
    return area


def test_editor_and_area_undo_modes_and_window_guard(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT

    ui_ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    try:
        session = win.sessions.sessions[0]
        tab = win.tab_for(session)
        area = tab.programs
        assert area.history is not tab.history
        assert area.undo_stack not in win.undo_group.stacks()
        proto_count = tab.history.stack.count()
        sid = area.add_step_of_kind(StepKind.SEND)
        assert sid is not None
        assert area.editor.set_send_param(sid, "wl", 500)
        assert tab.history.stack.count() == proto_count

        # Structural command on top in PARAMS_ONLY is refused; param command allowed.
        codec = _codec()
        doc = codec.validate(s5_like_tree())
        area._install_editor(ExperimentEditor(doc.experiment, codec=codec))
        assert area.editor.set_send_param("s_power", "on", 3)
        assert area.add_step_of_kind(StepKind.WAIT) is not None
        top_structural_model = area.editor.model
        area.editor.set_edit_mode(EditMode.PARAMS_ONLY)
        assert not area.editor.can_undo() and not area.undo_edit()
        assert area.editor.model == top_structural_model
        area.editor.set_edit_mode(EditMode.FREE)

        # Dirty Open with Cancel keeps old model and modified flag.
        other_path = tmp_path / "w26_other.json"
        _files().save(codec.validate(s5_like_tree()), other_path)
        area.editor.set_send_param("s_power", "on", 4)
        before_model = area.editor.model
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
        assert not area.open_from_path(other_path)
        assert area.editor.model == before_model and area.editor.document.modified

        # Start run -> LOCKED; window _undo and area undo cannot mutate program.
        area.set_handles({"sess-1": FakeHandle("sess-1")}, {"meter": "sess-1"})
        assert area.start_run()
        area._refresh_all()
        assert _edit_mode(area.editor) is EditMode.LOCKED
        locked_model = area.editor.model
        assert not area.undo_edit() and not area.redo_edit()
        assert not area.editor.undo() and not area.editor.redo()
        win._undo()
        win._redo()
        assert area.editor.model == locked_model
        assert not area.undo_button.isEnabled()

        # Pause -> PARAMS_ONLY; parameter edit undo/redo works on area.
        area.controller.pause()
        area._refresh_all()
        assert _edit_mode(area.editor) is EditMode.PARAMS_ONLY
        assert area.editor.set_send_param("s_power", "on", 7)
        paused_model = area.editor.model
        assert area.editor.can_undo()
        assert area.undo_edit()
        assert area.editor.model != paused_model
        assert area.redo_edit()
        assert area.editor.model == paused_model
        assert area.undo_button.isEnabled() == area.editor.can_undo()
        area.shutdown()
    finally:
        win.shutdown()
        win._closing_confirmed = True
        ui_ctx.translator.set_language("en")
        win.close()
        win.deleteLater()
        _pump(0.03)


def test_add_menu_kinds_record_properties_and_preflight(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Path
) -> None:
    area = _make_area(qtbot, ui_ctx)
    try:
        menu = area.add_step.menu()
        assert menu is not None
        actions = menu.actions()
        assert len(actions) == len(_ADD_KIND_ORDER)
        action_kinds = []
        for kind, action in area.add_kind_actions.items():
            assert isinstance(action, QAction)
            action_kinds.append(kind)
        assert action_kinds == list(_ADD_KIND_ORDER)
        # W27 kinds are enabled in the Add menu and offered by the area helper since W27.
        assert {StepKind.PARALLEL, StepKind.SETTLE, StepKind.WAIT_FRAME} <= set(_ADD_KIND_ORDER)

        added: list[str] = []
        for kind in _ADD_KIND_ORDER:
            sid = area.add_step_of_kind(kind)
            assert sid is not None, kind
            added.append(sid)
        record_id = next(sid for sid in added if isinstance(area.editor.find_step(sid), RecordStep))
        area._select_step(record_id)
        assert "series" in area.properties_panel.widgets
        assert [i for i in area.editor.static_issues() if i.level is Level.ERROR] == []
        res = area.save_to_path(tmp_path / "all_kinds.json")
        assert res.ok, res.issues
        area.set_handles({"sess-1": FakeHandle("sess-1")}, {"meter": "sess-1"})
        assert area.start_run()
        assert area.controller.state is not RunState.IDLE or area.controller.done is not None
    finally:
        area.shutdown()


def test_step_model_parallel_data_changed_and_inline_on_error(
    qtbot: Any, ui_ctx: UiContext
) -> None:
    t = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "p_tree",
        "name": "p_tree",
        "roles": [{"id": "meter", "protocol": {"id": "meter_proto"}, "response_timeout_ms": 500}],
        "program": [
            {
                "id": "lp",
                "kind": "loop",
                "count": 2,
                "steps": [
                    {
                        "id": "child1",
                        "kind": "send",
                        "send": {"role": "meter", "command": "c", "timeout_ms": 500},
                    }
                ],
            },
            {
                "id": "par",
                "kind": "parallel",
                "timeout_ms": 500,
                "branches": [{"id": "b1", "steps": []}, {"id": "b2", "steps": []}],
            },
        ],
    }
    doc = _codec().validate(t)
    area = ProgramsArea(
        ui_ctx, editor=ExperimentEditor(doc.experiment), codec=_codec(), files=_files()
    )
    qtbot.addWidget(area)
    try:
        m: StepTreeModel = area.steps_model
        idx_par = m.index_of_step("par", 0)
        labels = [m.data(m.index(0, 1, idx_par)), m.data(m.index(1, 1, idx_par))]
        assert ui_ctx.t("programs.branch.else") not in labels
        assert labels[0] != labels[1] and "b1" in labels[0] and "b2" in labels[1]

        child_idx = m.index_of_step("child1", 0)
        emitted: list[Any] = []
        m.dataChanged.connect(lambda tl, br, roles: emitted.append(tl))
        m.set_run_progress("child1", frozenset(), {"lp": (1, 2)})
        assert child_idx in emitted

        assert area.steps.editTriggers() != QAbstractItemView.EditTrigger.NoEditTriggers
        sidx = m.index_of_step("child1", 3)
        assert sidx.flags() & Qt.ItemFlag.ItemIsEditable
        assert not (m.index_of_step("child1", 1).flags() & Qt.ItemFlag.ItemIsEditable)
        assert m.setData(sidx, OnError.SKIP.value, Qt.ItemDataRole.EditRole)
        child_step = area.editor.find_step("child1")
        assert child_step is not None and child_step.on_error is OnError.SKIP
        assert not m.setData(m.index_of_step("child1", 1), "junk", Qt.ItemDataRole.EditRole)

        area.editor.set_edit_mode(EditMode.LOCKED)
        assert not (m.index_of_step("child1", 3).flags() & Qt.ItemFlag.ItemIsEditable)
        assert not m.setData(
            m.index_of_step("child1", 3), OnError.STOP.value, Qt.ItemDataRole.EditRole
        )
    finally:
        area.shutdown()


def test_problem_banner_retranslates_ru_en_ru(qtbot: Any, ui_ctx: UiContext) -> None:
    area = _make_area(qtbot, ui_ctx)
    try:
        ui_ctx.translator.set_language("en")
        area._show_problem_key("programs.no_handles_reason")
        p_en = area.problem_label.text()
        assert p_en == ui_ctx.t("programs.no_handles_reason")
        ui_ctx.translator.set_language("ru")
        area.retranslate()
        p_ru = area.problem_label.text()
        assert p_ru == ui_ctx.t("programs.no_handles_reason") and p_ru != p_en

        ui_ctx.translator.set_language("en")
        iss = issue("program.error.missing_binding", role="meter", step="s1")
        area._show_preflight_issues((iss,))
        iss_en = area.problem_label.text()
        ui_ctx.translator.set_language("ru")
        area.retranslate()
        iss_ru = area.problem_label.text()
        assert not area.problem_banner.isHidden()
        assert iss_ru != iss_en
        ui_ctx.translator.set_language("en")
        area.retranslate()
        assert area.problem_label.text() == iss_en
    finally:
        ui_ctx.translator.set_language("en")
        area.shutdown()


def test_dirty_close_buttons_and_clean_close_via_main_window(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT

    ui_ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    try:
        win.new_session()
        assert len(win.sessions.sessions) >= 2

        def dirty_tab() -> tuple[Any, Any]:
            session = win.sessions.sessions[-1]
            tab = win.tab_for(session)
            tab.programs.add_step_of_kind(StepKind.SEND)
            assert tab.programs.editor.document.modified
            return session, tab

        # Cancel keeps tab and edits.
        session, tab = dirty_tab()
        n_before = len(win.sessions.sessions)
        model_before = tab.programs.editor.model
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
        win.close_session(win.sessions.sessions.index(session))
        assert len(win.sessions.sessions) == n_before
        assert win._tab_of[session.id].programs.editor.model == model_before

        # Save that fails/cancelled keeps tab open and edits intact.
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 2)
        monkeypatch.setattr(tab.programs, "save_dialog", lambda: False)
        win.close_session(win.sessions.sessions.index(session))
        assert len(win.sessions.sessions) == n_before

        # Save success closes tab and writes file.
        dest = tmp_path / "closed_saved.json"
        monkeypatch.setattr(tab.programs, "save_dialog", lambda: tab.programs.save_to_path(dest).ok)
        win.close_session(win.sessions.sessions.index(session))
        assert len(win.sessions.sessions) == n_before - 1
        assert dest.exists()

        # Discard closes without saving.
        session, tab = dirty_tab()
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
        win.close_session(win.sessions.sessions.index(session))
        assert all(s.id != session.id for s in win.sessions.sessions)

        # Clean close never asks.
        session = win.sessions.sessions[-1]
        monkeypatch.setattr(
            messages,
            "ask",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected prompt")),
        )
        win.close_session(win.sessions.sessions.index(session))
        assert all(s.id != session.id for s in win.sessions.sessions)
        win.shutdown()
    finally:
        win._closing_confirmed = True
        win.close()
        win.deleteLater()
        _pump(0.02)


def test_dirty_open_save_discard_cancel_and_clean_open(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    area = _make_area(qtbot, ui_ctx)
    try:
        other = tmp_path / "other.json"
        _files().save(_codec().validate(s5_like_tree(count=7)), other)

        assert area.editor.add_step(StepKind.WAIT) is not None
        assert _is_modified(area.editor)
        old_model = area.editor.model

        monkeypatch.setattr(messages, "ask", lambda *a, **k: 1)
        assert not area.open_from_path(other)
        assert area.editor.model == old_model

        # Save choice with failing save keeps old doc.
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 2)
        monkeypatch.setattr(area, "save_dialog", lambda: False)
        assert not area.open_from_path(other)
        assert area.editor.model == old_model

        # Discard choice replaces doc with opened file.
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 0)
        assert area.open_from_path(other)
        loops = [s for s in area.editor.model.program if isinstance(s, LoopStep)]
        assert len(loops) == 1 and loops[0].count == 7
        assert not _is_modified(area.editor)

        # Dirty Save choice on unsaved-path document writes to chosen path and then opens.
        area2 = _make_area(qtbot, ui_ctx)
        assert area2.editor.add_step(StepKind.WAIT) is not None
        save_dest = tmp_path / "saved_before_open.json"
        monkeypatch.setattr(area2, "_ask_save_path", lambda: save_dest)
        monkeypatch.setattr(messages, "ask", lambda *a, **k: 2)
        assert area2.open_from_path(other)
        assert save_dest.exists() and area2.editor.path == other
        area2.shutdown()

        # Clean open does not prompt.
        clean_path = tmp_path / "clean_open.json"
        _files().save(_codec().validate(s5_like_tree(count=3)), clean_path)
        monkeypatch.setattr(
            messages,
            "ask",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("prompt on clean")),
        )
        assert area.open_from_path(clean_path)
    finally:
        area.shutdown()


def test_production_main_window_wiring_and_dry_run_never_uses_real_handles(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT

    ui_ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    try:
        tab = win.tab_for(win.sessions.sessions[0])
        area = tab.programs
        assert area._codec is not None and area._files is not None
        # Default unopened channel is closed: excluded from run handles and compatible choices.
        assert area._handles == {}
        assert area._choices() == ()
        assert area._bindings == {}
        combo = area.binding_panel.table.cellWidget(0, 2)
        assert isinstance(combo, QComboBox) and not combo.isEnabled()
        compat_item = area.binding_panel.table.item(0, 5)
        assert compat_item is not None and compat_item.text() != ui_ctx.t("programs.bind.compat.ok")

        p = tmp_path / "prod_open.json"
        _files().save(_codec().validate(s5_like_tree(count=2)), p)
        monkeypatch.setattr(
            QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(p), ""))
        )
        assert area.open_dialog()
        assert area.save_to_path(tmp_path / "prod_save.json").ok

        # Missing real handles reason uses binding message, not file-services message.
        saved_handles = dict(area._handles)
        area.set_handles({}, {})
        assert not area.start_run()
        assert area.problem_label.text() == ui_ctx.t("programs.no_handles_reason")
        assert area.problem_label.text() != ui_ctx.t("programs.file.no_services")

        # Dry run on production area never touches real channel lease or wire.
        area.set_handles(saved_handles, area.bindings())
        win._sync_program_sessions()
        channel = tab.panel.channel
        assert channel is not None
        area.dry_run.setChecked(True)
        assert area.start_run()
        assert channel._experiment_running is False
        assert channel.manual_allowed
        assert ui_ctx.t("programs.tab.dry_suffix") in area.tab_suffix()
        assert area.problem_label.text() == ""
        assert area._state.text() == ui_ctx.t("programs.outcome.completed")
        area.dry_run.setChecked(False)
        assert ui_ctx.t("programs.tab.dry_suffix") not in area.tab_suffix()

        # Closed session run refuses cleanly with accurate binding reason, never enters run/hold.
        assert not area.start_run()
        assert area.controller.state is RunState.IDLE
        assert area.problem_label.text() == ui_ctx.t("programs.no_handles_reason")
        area.shutdown()
    finally:
        win.shutdown()
        win._closing_confirmed = True
        win.close()
        win.deleteLater()
        _pump(0.05)


def test_window_undo_protocol_undoable_while_program_locked_focus_routed(
    qtbot: Any, ui_ctx: UiContext
) -> None:
    from protobench.application.edits import Document, EditCommand
    from protobench.application.settings.app_keys import CONFIRM_EXIT

    ui_ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    try:
        win.show()
        win.activateWindow()
        tab = win.tab_for(win.sessions.sessions[0])
        d = Document("p0")
        tab.history.push(EditCommand(d, "p1", "programs.undo.edit_step", {}))
        tab.work.setCurrentWidget(tab.protocol)
        tab.protocol.table.setFocus(Qt.FocusReason.OtherFocusReason)
        QApplication.processEvents()
        win._refresh_undo()
        assert win.actions_["edit_undo"].isEnabled()
        win._undo()
        assert d.snapshot == "p0"
        win._redo()
        assert d.snapshot == "p1"

        area = tab.programs
        tree = s5_like_tree(count=2)
        tree["roles"][0]["protocol"] = {"id": "meter_proto"}
        ed = ExperimentEditor(_codec().validate(tree).experiment)
        area._install_editor(ed)
        area.set_handles(
            {"sess-1": FakeHandle("sess-1", auto_status=None, finish_on_cancel=True)},
            {"meter": "sess-1"},
        )
        assert area.start_run()
        area._refresh_all()
        assert area.editor.mode is EditMode.LOCKED
        program_before = area.editor.model

        # Protocol focus: protocol undo works while program stays LOCKED and unchanged.
        tab.work.setCurrentWidget(tab.protocol)
        tab.protocol.table.setFocus(Qt.FocusReason.OtherFocusReason)
        QApplication.processEvents()
        win._refresh_undo()
        assert win._focused_programs_area() is None
        assert win.actions_["edit_undo"].isEnabled()
        win._undo()
        assert d.snapshot == "p0"
        assert area.editor.model == program_before and area.editor.mode is EditMode.LOCKED

        # Program area focus: window undo routes to locked area and mutates neither stack.
        tab.work.setCurrentWidget(area)
        area.steps.setFocus(Qt.FocusReason.OtherFocusReason)
        QApplication.processEvents()
        win._refresh_undo()
        assert win._focused_programs_area() is area
        assert not win.actions_["edit_undo"].isEnabled()
        win._undo()
        win._redo()
        assert d.snapshot == "p0"
        assert area.editor.model == program_before
        area.shutdown()
    finally:
        win.shutdown()
        win._closing_confirmed = True
        win.close()
        win.deleteLater()
        _pump(0.03)


def test_controller_update_pending_params_preflight_issues_synced() -> None:
    clock = FakeClock(1_000_000_000)
    timer = FakeTimer(clock)
    tree = s5_like_tree(count=5, period_ms=100)
    tree["roles"][0]["protocol"] = {"id": "meter_proto"}
    doc = _codec().validate(tree)
    ctl = ProgramRunController(clock, timer)
    handle = FakeHandle("sess-1", auto_status=TxStatus.ANSWERED, finish_on_cancel=True)
    assert ctl.start(doc.experiment, {"meter": "sess-1"}, {"sess-1": handle})
    timer.advance_to(clock.now_ns + 1_000_000)
    assert ctl.pause()
    timer.advance_to(clock.now_ns + 100_000_000)

    loop = next(s for s in doc.experiment.program if isinstance(s, LoopStep))
    target = next(s for s in loop.steps if isinstance(s, SendStep))
    pname = next(iter(dict(target.send.params).keys()))
    tid = target.id
    bad_steps = tuple(
        dc_replace(s, send=dc_replace(s.send, params=(), params_expr=((pname, "1 +"),)))
        if isinstance(s, SendStep) and s.id == tid
        else s
        for s in loop.steps
    )
    bad_doc = dc_replace(
        doc.experiment,
        program=tuple(
            dc_replace(loop, steps=bad_steps) if s.id == loop.id else s
            for s in doc.experiment.program
        ),
    )
    assert not ctl.update_pending_params(bad_doc)
    assert ctl.preflight_issues and tuple(ctl.preflight_issues) == tuple(
        ctl.service.preflight_issues
    )
    good_steps = tuple(
        dc_replace(s, send=dc_replace(s.send, params=((pname, 2),), params_expr=()))
        if isinstance(s, SendStep) and s.id == "s_power"
        else s
        for s in loop.steps
    )
    good_doc = dc_replace(
        doc.experiment,
        program=tuple(
            dc_replace(loop, steps=good_steps) if s.id == loop.id else s
            for s in doc.experiment.program
        ),
    )
    assert ctl.update_pending_params(good_doc)
    assert ctl.preflight_issues == ()


def test_closed_channel_excluded_from_handles_choices_until_open(
    qtbot: Any, ui_ctx: UiContext, tmp_path: Path
) -> None:
    from protobench.application.settings.app_keys import CONFIRM_EXIT
    from integration.w26_s5_fixtures import (
        RealTcpSessionRig,
        SpectroSimDevice,
        load_protocol,
        protocol_tree,
        s5_experiment_tree,
    )

    ui_ctx.settings.set(CONFIRM_EXIT, False)
    win = MainWindow(ui_ctx)
    qtbot.addWidget(win)
    area = win.tab_for(win.sessions.sessions[0]).programs
    rig = None
    try:
        assert area._handles == {} and area._choices() == ()
        assert not area.start_run()
        assert area.problem_label.text() == ui_ctx.t("programs.no_handles_reason")

        rig = RealTcpSessionRig(SpectroSimDevice(reply_delay_ns=0), load_protocol())
        rig.open()
        tab = win.tab_for(win.sessions.sessions[0])
        protocol_path = tmp_path / "spectro_demo.json"
        protocol_path.write_text(json.dumps(protocol_tree()), encoding="utf-8")
        assert tab.protocol.open_path(protocol_path, confirm=False)
        tab.panel.channel = rig.session
        model = _codec().validate(s5_experiment_tree(count=1, period_ms=None)).experiment
        area._install_editor(ExperimentEditor(model, codec=_codec(), files=_files()))
        win._sync_program_sessions()
        assert rig.session.session_id in area._handles
        assert any(c.session_id == rig.session.session_id for c in area._choices())
        item = area.binding_panel.table.item(0, 5)
        assert item is not None and item.text() == ui_ctx.t("programs.bind.compat.ok")
        assert area.start_run()
        area.controller.stop(emergency=True)
        qtbot.waitUntil(lambda: area.controller.state is RunState.FINISHED, timeout=8000)

        # Closing the channel removes it from handles and choices via EventKind.STATE hook.
        rig.session.close()
        qtbot.waitUntil(lambda: rig.session.state.value == "closed", timeout=3000)
        QApplication.processEvents()
        assert rig.session.session_id not in area._handles
        assert all(c.session_id != rig.session.session_id for c in area._choices())
        assert not area.start_run()
        assert area.problem_label.text() == ui_ctx.t("programs.no_handles_reason")
        area.shutdown()
    finally:
        win.shutdown()
        win._closing_confirmed = True
        win.close()
        win.deleteLater()
        if rig is not None:
            rig.close()
        _pump(0.05)
