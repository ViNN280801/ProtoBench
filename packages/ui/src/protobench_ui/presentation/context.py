"""Services and settings supplied by a workbench host."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from protobench_ui.application.photometer_example import ExampleServerPort
from protobench_ui.application.protocol_editor import EditorFactory
from protobench_ui.application.connection_profiles import ProfileFiles
from protobench_observation.exchange import CaptureFactory
from protobench_ui.application.devices.aliases import AliasBook
from protobench_ui.application.devices.ports import DiscoveryService
from protobench_ui.application.i18n.translator import Translator
from protobench_ui.application.licences import Component
from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.profile import ProfileService
from protobench_ui.application.shortcuts import ActionSpec
from protobench_ui.application.transport.channel_state import ChannelKindBook, TlsPasswordBook
from protobench_transports.ports import TlsFileCheck
from protobench_engine.session import ChannelSession
from protobench_storage.formats.descriptors import Tree
from protobench_core.validation import Issue
from protobench_ui.presentation.icons import IconProvider
from protobench_ui.presentation.theme_qt import ThemeManager

if TYPE_CHECKING:
    from PySide6.QtCore import QTemporaryDir
    from protobench_ui.application.experiment_editor import FilesPort, ProgramCodecPort
    from protobench_observation.observation import TraceFiles
    from protobench_ui.application.observation_external import External
    from protobench_engine.run_recording import RunCoordinator

_CHECKSUM_FIELD_KEYS = frozenset(
    {"checksum.field.poly", "checksum.field.init", "checksum.field.xorout"}
)


@dataclass
class UiContext:
    """Ports and services for the presentation layer (it never imports infrastructure)."""

    translator: Translator
    settings: Settings
    profiles: ProfileService
    themes: ThemeManager
    icons: IconProvider
    action_specs: tuple[ActionSpec, ...]
    licences: tuple[Component, ...]
    licence_text: Callable[[str], str]
    settings_path: Path
    version: str
    check_tls_files: TlsFileCheck
    connection_files: ProfileFiles
    protocol_files: EditorFactory
    protocol_clipboard: tuple[Tree, ...] = ()
    clipboard_source: object | None = None
    startup_issues: tuple[Issue, ...] = field(default=())
    #: Device discovery (A79) and the alias registry (A77); ``None`` in tests without them.
    discovery: DiscoveryService | None = None
    aliases: AliasBook | None = None
    channel_sessions: Callable[[str], ChannelSession] | None = None
    #: Chosen channel kind and one-shot TLS key passwords of open sessions (not persisted).
    channel_kinds: ChannelKindBook | None = None
    tls_passwords: TlsPasswordBook | None = None
    capture_factory: CaptureFactory | None = None
    experiment_codec_factory: Callable[[], ProgramCodecPort] | None = None
    experiment_files: FilesPort | None = None
    photometer_server_factory: Callable[[], ExampleServerPort] | None = None

    runs: RunCoordinator | None = None
    trace_files: TraceFiles | None = None
    external: External | None = None
    # Keep default drafts and profiles alive for as long as their context.
    temporary_workspace: QTemporaryDir | None = field(default=None, repr=False)
    # Hosts may use settings_path only to locate sibling drafts and templates.
    settings_path_is_file: bool = True

    def t(self, key: str, /, **args: object) -> str:
        """Shortcut for ``translator.t``."""
        return self.translator.t(key, **args)

    def issue_text(self, found: Issue) -> str:
        """Translated text of a validation issue."""
        args = found.arguments()
        field = args.get("field")
        if found.code == "checksum.error.range" and field in _CHECKSUM_FIELD_KEYS:
            args["field"] = self.translator.t(field)
        return self.translator.t(found.code, **args)
