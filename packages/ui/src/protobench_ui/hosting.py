"""Build the same workbench for an existing Qt application's window or layout."""

from __future__ import annotations

from importlib import metadata
from pathlib import Path

from PySide6.QtCore import QLocale, QTemporaryDir, QThread, Qt
from PySide6.QtWidgets import QApplication, QWidget

from protobench_storage.formats import ExperimentCodec
from protobench_transports.backends.tcp.tls import check_tls_files
from protobench_ui import lazy
from protobench_ui.application.connection_profiles import ProfileFiles
from protobench_ui.application.devices.aliases import DEVICE_KEYS, AliasBook
from protobench_ui.application.i18n.catalogue import load_catalogue
from protobench_ui.application.i18n.translator import Translator, pick_language
from protobench_ui.application.licence_modules import ui_licences
from protobench_ui.application.licences import load_licences
from protobench_ui.application.ports import ProfileFile, SettingsStore
from protobench_ui.application.protocol_editor import EditorFactory, ProtocolFiles
from protobench_ui.application.settings.app_keys import (
    LANGUAGES,
    THEME,
    build_registry,
    language_key,
)
from protobench_ui.application.settings.facade import Settings
from protobench_ui.application.settings.keys import SettingsRegistry
from protobench_ui.application.settings.memory_store import (
    MemorySettingsStore as MemorySettingsStore,
)
from protobench_ui.application.settings.profile import ProfileService
from protobench_ui.application.shortcuts import ActionSpec, load_actions
from protobench_ui.application.themes import SYSTEM, THEME_ORDER, load_base_tokens, load_theme
from protobench_ui.application.transport.channel_state import ChannelKindBook, TlsPasswordBook
from protobench_ui.application.transport.ethernet_settings import ETHERNET_KEYS
from protobench_ui.application.transport.network_settings import NETWORK_KEYS
from protobench_ui.application.transport.serial_settings import SERIAL_KEYS
from protobench_ui.application.transport.usb_settings import USB_KEYS
from protobench_ui.infrastructure.connection_files import ConnectionFiles
from protobench_ui.infrastructure.formats.files import Files
from protobench_ui.infrastructure.profile_ini import IniProfileFile
from protobench_ui.presentation.context import UiContext as UiContext
from protobench_ui.presentation.icons import IconProvider
from protobench_ui.presentation.main_window import MainWindow as MainWindow
from protobench_ui.presentation.theme_qt import ThemeManager
from protobench_ui.resource_files import read_licence_resource, read_resource, resources_dir


def settings_registry(language: str, specs: tuple[ActionSpec, ...]) -> SettingsRegistry:
    """Register the same settings for the desktop profile and the hosted editor."""
    registry = build_registry(language, (spec.id for spec in specs))
    for key in (*DEVICE_KEYS, *SERIAL_KEYS, *NETWORK_KEYS, *USB_KEYS, *ETHERNET_KEYS):
        registry.register(key)
    return registry


def load_themes(choice: str, *, application_wide: bool) -> ThemeManager:
    """Read the shared palette definitions and choose their scope before applying them."""
    themes = {
        tid: load_theme(read_resource("themes", f"{tid}.toml"), tid)
        for tid in THEME_ORDER
        if tid != SYSTEM
    }
    base = load_base_tokens(read_resource("themes", "tokens.base.toml"))
    manager = ThemeManager(themes, base, application_wide=application_wide)
    manager.apply(choice)
    return manager


def _require_gui_thread() -> None:
    app = QApplication.instance()
    if not isinstance(app, QApplication) or app.thread() != QThread.currentThread():
        raise RuntimeError("Create the workbench on the GUI thread of an existing QApplication")


def _writer_version() -> str:
    # Documents store four numeric components, including for a development wheel.
    try:
        return ".".join(metadata.version("protobench-ui").split(".")[:4])
    except metadata.PackageNotFoundError:
        return "0.0.0.0"


def create_context(
    *,
    language: str | None = None,
    theme: str | None = None,
    workspace_dir: Path | None = None,
    settings_store: SettingsStore | None = None,
    profile_file: ProfileFile | None = None,
    connection_files: ProfileFiles | None = None,
    protocol_files: EditorFactory | None = None,
) -> UiContext:
    """Build an offline editor with optional host storage.

    Supply one context per live workbench. With no arguments preferences stay in
    memory and a temporary directory holds drafts, profiles and plot templates.
    Explicit language and theme choices override the stored values. Attach live
    services such as channel_sessions or discovery before creating the view.
    """
    _require_gui_thread()
    if language is not None and language not in LANGUAGES:
        raise ValueError("Unknown language")
    if theme is not None and theme not in THEME_ORDER:
        raise ValueError("Unknown theme")

    temporary = None
    if workspace_dir is None:
        temporary = QTemporaryDir()
        if not temporary.isValid():
            raise OSError(temporary.errorString())
        workspace_dir = Path(temporary.path())
    root = workspace_dir.resolve()
    writer = _writer_version()
    catalogues = {
        lang: load_catalogue(read_resource("locales", f"{lang}.toml")) for lang in LANGUAGES
    }
    default = pick_language(QLocale.system().name(), frozenset(catalogues))
    specs = load_actions(read_resource("actions.toml"))
    store = settings_store if settings_store is not None else MemorySettingsStore()
    settings = Settings(store, settings_registry(default, specs))
    settings.migrate()
    if language is not None:
        settings.set(language_key(default), language)
    if theme is not None:
        settings.set(THEME, theme)
    manager = load_themes(settings.get(THEME), application_wide=False)

    def editor() -> ProtocolFiles:
        from protobench_ui.infrastructure.protocol_editor import EditorFiles

        return EditorFiles(lazy.load, writer, resources_dir() / "library", root / "drafts")

    if connection_files is None:
        connection_files = ConnectionFiles(root / "profiles", writer)
    if profile_file is None:
        profile_file = IniProfileFile()
    notices = ui_licences(load_licences(read_resource("licences.toml")))
    return UiContext(
        translator=Translator(catalogues, settings.get(language_key(default))),
        settings=settings,
        profiles=ProfileService(settings, profile_file),
        themes=manager,
        icons=IconProvider(resources_dir() / "icons", manager.theme),
        action_specs=specs,
        licences=notices.components,
        licence_text=lambda name: read_licence_resource(name).decode("utf-8"),
        settings_path=root / "settings.ini",
        version=writer,
        check_tls_files=check_tls_files,
        connection_files=connection_files,
        protocol_files=protocol_files if protocol_files is not None else editor,
        aliases=AliasBook(settings),
        channel_kinds=ChannelKindBook(),
        tls_passwords=TlsPasswordBook(),
        experiment_codec_factory=lambda: ExperimentCodec(lazy.load),
        experiment_files=Files(ExperimentCodec(lazy.load), writer),
        temporary_workspace=temporary,
        settings_path_is_file=False,
    )


def _prepare_view(context: UiContext) -> None:
    # Hosts can import a profile before the first view or between two views.
    settings = context.settings
    key = settings.registry.get("ui/language")
    if key is not None:
        language = settings.text_of(key)
        if language in context.translator.languages():
            context.translator.set_language(language)
    context.themes.prepare_workspace(settings.get(THEME))
    context.icons.set_theme(context.themes.theme)


def create_window(context: UiContext) -> MainWindow:
    """Return an unshown workbench. The host owns the event loop and its exit policy."""
    _require_gui_thread()
    _prepare_view(context)
    window = MainWindow(context, hosted=True)
    window.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
    window.setWindowIcon(context.icons.app_icon())
    window.use_desktop()
    return window


def _parent_widget(parent: object) -> QWidget:
    # A null parent would silently create another top-level window.
    if not isinstance(parent, QWidget):
        raise TypeError("A workspace needs a parent widget")
    return parent


def create_workspace(context: UiContext, parent: QWidget) -> MainWindow:
    """Return a workbench child for a host layout. Call shutdown before removing it."""
    _require_gui_thread()
    owner = _parent_widget(parent)
    _prepare_view(context)
    workspace = MainWindow(context, owner, hosted=True)
    workspace.use_desktop()
    return workspace
