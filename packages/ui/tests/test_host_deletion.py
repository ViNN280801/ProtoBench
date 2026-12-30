"""A Qt host can dispose of a view directly after resolving unsaved work."""

from unittest.mock import create_autospec

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QWidget

from protobench_ui import create_context, create_window, create_workspace
from protobench_ui.application.devices.ports import DiscoveryService
from protobench_ui.application.settings import app_keys as keys


@pytest.mark.parametrize("embedded", [True, False])
def test_deferred_deletion_detaches_host_services(qapp: QApplication, embedded: bool) -> None:
    host = QWidget()
    context = create_context(language="en")
    discovery = create_autospec(DiscoveryService, instance=True)
    context.discovery = discovery
    view = create_workspace(context, host) if embedded else create_window(context)
    view.deleteLater()
    qapp.sendPostedEvents(view, QEvent.Type.DeferredDelete)
    discovery.stop.assert_called_once()
    discovery.set_listener.assert_called_with(None)
    context.discovery = None
    context.settings.set(keys.language_key("en"), "ru")
    replacement = create_workspace(context, host)
    try:
        assert context.translator.language == "ru"
    finally:
        replacement.shutdown()
        replacement.deleteLater()
