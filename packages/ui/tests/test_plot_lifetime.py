"""A host may reuse a context after a plot, tab or workbench has been deleted."""

from collections.abc import Callable

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QApplication, QWidget
from pytestqt.qtbot import QtBot

from protobench_ui import create_context, create_window
from protobench_ui.application.i18n.translator import Listener
from protobench_ui.application.settings.app_keys import PLOT_DEFAULT_SETTINGS
from protobench_ui.domain.plot_settings import PlotSettings
from protobench_ui.presentation.areas.plots import REFRESH_INTERVAL_MS, PlotsArea


def _delete(qapp: QApplication, widget: QWidget) -> None:
    widget.deleteLater()
    qapp.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(widget)


def test_reusing_context_after_plot_window_shutdown(qapp: QApplication) -> None:
    context = create_context(language="en")
    window = create_window(context)
    area = window.tab_for(window.sessions.sessions[0]).plots
    canvas = area.add_plot_widget()
    window.shutdown()
    window.shutdown()
    _delete(qapp, window)
    assert not shiboken6.isValid(canvas.widget)
    context.translator.set_language("ru")
    assert context.translator.language == "ru"


def test_direct_deletion_detaches_all_plot_listeners(qapp: QApplication) -> None:
    context = create_context(language="en")
    area = PlotsArea(context)
    area.add_plot_widget()
    area.add_plot_widget()
    _delete(qapp, area)
    context.translator.set_language("ru")
    assert area.ingest_values("series_1", [(1.0, 1.0)]) == 0


def test_parent_deletion_releases_live_and_export_subscriptions(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = create_context(language="en")
    active: set[Listener] = set()
    subscribe = context.translator.subscribe

    def track(listener: Listener) -> Callable[[], None]:
        active.add(listener)
        unsubscribe = subscribe(listener)

        def release() -> None:
            active.discard(listener)
            unsubscribe()

        return release

    monkeypatch.setattr(context.translator, "subscribe", track)
    parent = QWidget()
    area = PlotsArea(context, parent)
    area.add_plot_widget()
    area.open_live_plot()
    area.open_export_dialog()
    assert active
    _delete(qapp, parent)
    assert not active
    context.translator.set_language("ru")


def test_shutdown_stops_updates_and_closes_export_before_deletion(qtbot: QtBot) -> None:
    window = create_window(create_context())
    qtbot.addWidget(window, before_close_func=lambda _: window.shutdown())
    area = window.tab_for(window.sessions.sessions[0]).plots
    area.add_plot_widget()
    timers = area.findChildren(QTimer, options=Qt.FindChildOption.FindDirectChildrenOnly)
    refreshing = [t for t in timers if t.interval() == REFRESH_INTERVAL_MS and t.isActive()]
    assert refreshing
    dialog = area.open_export_dialog()
    assert dialog.isVisible()
    window.shutdown()
    assert not any(timer.isActive() for timer in refreshing)
    assert not shiboken6.isValid(dialog) or not dialog.isVisible()
    assert area.ingest_values("series_1", [(1.0, 1.0)]) == 0


def test_untouched_tab_preserves_other_tabs_plot_preferences(qtbot: QtBot) -> None:
    context = create_context()
    untouched = PlotsArea(context)
    qtbot.addWidget(untouched)
    assert not context.settings.has(PLOT_DEFAULT_SETTINGS)
    settings = PlotSettings(title_text="Temperature")
    assert untouched.templates.save_last_look(settings).ok
    untouched.shutdown()
    assert untouched.templates.load_last_look().settings == settings
