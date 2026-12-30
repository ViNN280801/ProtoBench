# ProtoBench UI

Embed the session workspace in a PySide6 application or open it in a
separate window. It uses the same protocol editor, program editor,
plots, themes, keyboard actions and English and Russian dictionaries
as the ProtoBench desktop application. The desktop package, device
drivers and an external device catalogue are optional.

## Install and try

Use Python 3.12 or 3.13. Put the seven matching ProtoBench wheels
in `dist`. The following command also installs the required Qt and
Python dependencies from your configured package index.

```sh
python -m pip install --find-links dist protobench-ui==0.1.0.0.dev0
python -I packages/ui/examples/embed.py
```

The example runs from the source checkout with the installed packages.
Add `--check` to open the protocol editor on the first paint and exit.
The package uses PySide6 Essentials 6.9.3 or a later 6.9 release.

## Embed in an existing window

Call the factories on the GUI thread after creating a `QApplication`.
Use one `UiContext` per active workbench. The caller owns the event
loop, the parent widget and the decision to quit.

```python
from protobench_ui import create_context, create_workspace

context = create_context(language="en", theme="lagoon")
workspace = create_workspace(context, parent)
layout.addWidget(workspace)
```

The returned `MainWindow` acts as a child widget. The parent controls
its size. The workspace applies its own palette and style sheet,
limits shortcuts to focused descendants and leaves the top-level
window geometry alone.

Forward a request to close the host to `workspace.close()`. If it
returns false, cancel the host close so the user can continue editing.
After the host has resolved any unsaved work, call
`workspace.shutdown()` before discarding the widget. It stops the
attached services and flushes settings without asking for confirmation.
Repeated calls are safe. Deleting the parent or using `deleteLater()`
also shuts down the workbench. Neither path prompts for unsaved work.
Use `close()` first if the user needs a chance to cancel. See
`examples/embed.py` for the interactive close and explicit shutdown paths.

## Open a separate window

```python
from protobench_ui import create_context, create_window

window = create_window(create_context(language="ru", theme="dark"))
window.show()
```

Keep a reference to the window. Closing it leaves the host running.
For a program whose only window is the workbench, enable
`window.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, True)` before
starting the event loop. Import `Qt` from `PySide6.QtCore`.

## Storage and live services

By default preferences live in a separate `MemorySettingsStore`.
A temporary directory belongs to the context and holds drafts,
connection profiles and plot templates. For persistent operation pass
a host-owned `settings_store` and a dedicated `workspace_dir` of type
`pathlib.Path`. Explicit `language` and `theme` override stored choices.
Documents saved to a path outside the temporary directory survive
the context. A directory alone does not enable settings persistence.

The offline editor can build a frame preview, save and reopen a
protocol and edit program documents. The optional `profile_file`,
`connection_files` and `protocol_files` parameters replace the profile
serializer, connection repository and protocol editor factory.

The host can supply `context.channel_sessions`, `context.discovery`,
`context.runs`, `context.capture_factory`, `context.trace_files` and
`context.external` before creating the window. Without these services
there is no device scanning, live channel, run recorder or external
capture. A workbench stops its own attached services on shutdown.
Give each concurrent workbench independent services.

## Tests and licence

Install `pytest` and `pytest-qt` alongside the wheel dependencies and run
`python -m pytest -c packages/ui/pyproject.toml packages/ui/tests` from
the checkout. The tests use offline documents and an existing Qt host.

The code is licensed under MIT. See `LICENSE` and the bundled notices
for components and artwork.
