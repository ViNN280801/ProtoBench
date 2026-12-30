"""Embed a workbench as a child of the application's own window."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMainWindow

from protobench_ui import create_context, create_workspace


class Host(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.workspace = create_workspace(create_context(), self)
        self.setCentralWidget(self.workspace)
        self.resize(1280, 800)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        if self.workspace.close():
            event.accept()
        else:
            event.ignore()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="open the editor and exit")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    host = Host()

    def check() -> None:
        workspace = host.workspace
        workspace.actions_["view_protocol"].trigger()
        desktop = workspace.desktop
        app.exit(0 if desktop is not None and desktop.section == "protocol" else 1)

    if args.check:
        host.workspace.first_painted.connect(check)
        QTimer.singleShot(30_000, host, lambda: app.exit(2))
    try:
        host.show()
        return app.exec()
    finally:
        host.workspace.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
