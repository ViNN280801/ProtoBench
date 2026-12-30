"""Everything the windows need, built by the composition root (``app.py``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from protobench.application.photometer_example import ExampleServerPort
from protobench.application.protocol_editor import EditorFactory
from protobench.application.connection_profiles import ProfileFiles
from protobench.application.exchange import CaptureFactory
from protobench.application.devices.aliases import AliasBook
from protobench.application.devices.ports import DiscoveryService
from protobench.application.i18n.translator import Translator
from protobench.application.licences import Component
from protobench.application.settings.facade import Settings
from protobench.application.settings.profile import ProfileService
from protobench.application.shortcuts import ActionSpec
from protobench.application.transport.channel_state import ChannelKindBook, TlsPasswordBook
from protobench.application.transport.ports import TlsFileCheck
from protobench.application.transport.session import ChannelSession
from protobench.domain.formats.descriptors import Tree
from protobench.domain.validation import Issue
from protobench.presentation.icons import IconProvider
from protobench.presentation.theme_qt import ThemeManager

if TYPE_CHECKING:
    from protobench.application.experiment_editor import FilesPort, ProgramCodecPort
    from protobench.application.observation import TraceFiles
    from protobench.application.observation_external import External
    from protobench.application.run_recording import RunCoordinator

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
