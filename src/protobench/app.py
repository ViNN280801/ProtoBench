"""Composition root: builds the infrastructure, injects the ports, starts Qt."""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from typing import Any, cast
from pathlib import Path

from PySide6.QtCore import QObject, QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication

from protobench.application.devices.aliases import DEVICE_KEYS, AliasBook
from protobench.application.i18n.catalogue import Catalogue, load_catalogue
from protobench.application.i18n.translator import FALLBACK_LANGUAGE, Translator, pick_language
from protobench.application.licences import load_licences
from protobench.application.settings.app_keys import LANGUAGES, THEME, build_registry
from protobench.application.ports import SettingsStore
from protobench.application.transport.channel_state import ChannelKindBook, TlsPasswordBook
from protobench.application.transport.delivery import SessionDelivery
from protobench.application.transport.network_settings import (
    NETWORK_KEYS,
    TcpSettingsFacade,
    UdpSettingsFacade,
)
from protobench.application.devices.ports import DeviceDiscovery
from protobench.application.transport.ports import Backend, WorkerBinding
from protobench.application.transport.policy import SwitchIntervalPolicy
from protobench.application.transport.usb_settings import USB_KEYS
from protobench.application.transport.ethernet_settings import ETHERNET_KEYS
from protobench.domain.ethernet import EthernetSettings
from protobench.infrastructure.transports.ethernet import EthernetBackend, EthernetError
from protobench.application.transport.serial_settings import SERIAL_KEYS, SerialSettingsFacade
from protobench.application.transport.session import ChannelSession
from protobench.application.settings.facade import CURRENT_FORMAT, FORMAT_KEY, Settings
from protobench.application.settings.memory_store import MemorySettingsStore
from protobench.application.settings.profile import ProfileService
from protobench.application.shortcuts import load_actions
from protobench.application.settings.profile import ProfileFormatError
from protobench.application.themes import (
    SYSTEM,
    THEME_ORDER,
    load_base_tokens,
    load_theme,
    resolve,
)
from protobench import lazy
from protobench.application.protocol_editor import ProtocolFiles
from protobench.domain.devices import ChannelKind
from protobench.domain.usb import UsbSettings, HidSettings
from protobench.infrastructure.transports.usb import UsbBackend, HidBackend, UsbError
from protobench.domain.validation import Issue, issue
from protobench.infrastructure.discovery.factory import build_discoveries
from protobench.infrastructure.discovery.poller import DiscoveryPoller
from protobench.infrastructure.connection_files import ConnectionFiles
from protobench.infrastructure.transports.worker import ReconnectPolicy
from protobench.infrastructure.paths import config_dir, settings_path
from protobench.application.photometer_example import ExampleServerPort
from protobench.infrastructure.profile_ini import (
    IniProfileFile,
    StartupCheck,
    check_settings_file,
    parse_ini,
    read_limited,
)
from protobench.infrastructure.qt_guard import (
    QT_FOLDER,
    install_pickle_guard,
    use_private_qt_folder,
)
from protobench.infrastructure.settings_qt import QSettingsStore
from protobench.infrastructure.single_instance import (
    MAX_ACK_PAYLOAD,
    MAX_PAYLOAD,
    ACK_FRAME,
    SingleInstanceError,
    SocketEndpoint,
    capture_socket_inode,
    encode_message,
    endpoint_for,
    is_safe_stale_socket,
    ensure_private_dir,
    make_open_session_request,
    remove_stale_socket_file,
    try_parse_ack_frame,
    try_parse_frame,
    unlink_if_same_socket,
)
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.serial.backend import PySerialBackend
from protobench.infrastructure.transports.tcp.tls import check_tls_files
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend, TcpServerBackend
from protobench.infrastructure.discovery.network import psutil_snapshot
from protobench.infrastructure.transports.udp.backend import UdpBackend
from protobench.infrastructure.transports.worker import ChannelWorker
from protobench.presentation.context import UiContext
from protobench.presentation.icons import IconProvider
from protobench.presentation.main_window import MainWindow
from protobench.presentation.splash import Splash
from protobench.presentation.theme_qt import ThemeManager, os_prefers_dark
from protobench.resource_files import read_licence_resource, read_resource, resources_dir
from protobench.version import version

CHECK_START_OK = "CHECK-START OK"
CHECK_START_FAILED = "CHECK-START FAILED"
MAX_SERVER_CLIENTS = 32
CLIENT_DEADLINE_MS = 2000
_log = logging.getLogger(__name__)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    """Command line of the program."""
    parser = argparse.ArgumentParser(prog="protobench", add_help=True)
    parser.add_argument(
        "--settings-file", type=Path, help="settings profile INI instead of the per-user one"
    )
    parser.add_argument(
        "--check-start",
        action="store_true",
        help="start, paint the main window, print CHECK-START OK and exit (build check)",
    )
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    parser.add_argument(
        "files",
        nargs="*",
        type=Path,
        help="protocol files to open in a new session of the running instance",
    )
    return parser.parse_args(list(argv))


def _pump_until(predicate: Callable[[], bool], timeout_ms: int) -> bool:
    """Run a local Qt event loop until ``predicate`` or a hard timer timeout.

    Unlike ``QLocalSocket.waitForReadyRead``, a plain ``QEventLoop`` also dispatches
    other sockets on the same thread, so an in-process server can answer the client.
    """
    from PySide6.QtCore import QEventLoop

    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(2)

    def check() -> None:
        if predicate():
            loop.quit()

    timer.timeout.connect(check)
    timer.start()
    QTimer.singleShot(max(1, timeout_ms), loop, loop.quit)
    loop.exec()
    timer.stop()
    return bool(predicate())


def probe_local_server(name: str, timeout_ms: int = 400) -> bool:
    """Bounded probe: can a local client connect to a live listener at ``name`` right now?"""
    from PySide6.QtNetwork import QLocalSocket

    sock: Any = QLocalSocket()
    connected_state = QLocalSocket.LocalSocketState.ConnectedState
    try:
        sock.connectToServer(name)
        return _pump_until(lambda: sock.state() == connected_state, max(1, timeout_ms))
    finally:
        try:
            sock.abort()
            sock.close()
            sock.deleteLater()
        except RuntimeError:
            pass


def forward_request(
    name: str,
    message: dict[str, Any],
    *,
    connect_timeout_ms: int = 800,
    timeout_ms: int = 2000,
) -> bool:
    """Send one framed request from a second instance and wait at most ``timeout_ms`` for ack.

    Uses bounded non-blocking Qt event-loop pumps; never blocks indefinitely and never
    touches widgets, so it runs safely before a second instance's window is created.
    """
    from PySide6.QtNetwork import QLocalSocket

    try:
        data = encode_message(message)
    except ValueError:
        return False
    sock: Any = QLocalSocket()
    connected_state = QLocalSocket.LocalSocketState.ConnectedState
    connecting_state = QLocalSocket.LocalSocketState.ConnectingState
    deadline = time.monotonic() + max(1, timeout_ms) / 1000.0
    buf = bytearray()
    try:
        sock.connectToServer(name)
        _pump_until(
            lambda: sock.state() != connecting_state,
            min(connect_timeout_ms, max(1, _remaining_ms(deadline))),
        )
        if sock.state() != connected_state:
            return False
        sock.write(data)
        sock.flush()
        while (left := _remaining_ms(deadline)) > 0:
            available = int(sock.bytesAvailable())
            if available > 0:
                buf.extend(bytes(sock.read(min(available, MAX_ACK_PAYLOAD + 4))))
                if len(buf) > MAX_ACK_PAYLOAD + 4:
                    return False
                ok, _rest = try_parse_ack_frame(buf)
                if ok is not None:
                    return ok
                continue
            if sock.state() != connected_state and int(sock.bytesAvailable()) == 0:
                return False
            _pump_until(
                lambda: int(sock.bytesAvailable()) > 0 or sock.state() != connected_state,
                min(50, left),
            )
        return False
    except (OSError, RuntimeError):
        return False
    finally:
        try:
            sock.abort()
            sock.close()
            sock.deleteLater()
        except RuntimeError:
            pass


def _remaining_ms(deadline: float) -> int:
    return int((deadline - time.monotonic()) * 1000)


class SingleInstanceServer(QObject):
    """Non-blocking same-user local IPC server bound to one private socket endpoint.

    Each peer gets a bounded buffer (at most ``2 * MAX_PAYLOAD`` bytes) and a one-shot
    lifetime timer. One validated request per connection is acknowledged immediately,
    then delivered on the Qt event loop through ``request_received`` (queued connection
    to the window handler) so the client can exit without waiting on session work.
    """

    request_received = Signal(object)

    def __init__(
        self,
        endpoint: SocketEndpoint,
        *,
        parent: QObject | None = None,
        max_connections: int = MAX_SERVER_CLIENTS,
        client_timeout_ms: int = CLIENT_DEADLINE_MS,
    ) -> None:
        super().__init__(parent)
        self._endpoint = endpoint
        self._max_connections = max(1, max_connections)
        self._client_timeout_ms = max(50, client_timeout_ms)
        self._server: Any = None
        self._clients: dict[Any, tuple[bytearray, QTimer]] = {}
        self._identity: tuple[int, int] | None = None
        self._closed = False

    @property
    def is_listening(self) -> bool:
        return self._server is not None and bool(self._server.isListening())

    @property
    def pending_count(self) -> int:
        return len(self._clients)

    def start(self) -> bool:
        """Bind and listen; clean up a dead same-uid socket only after a failed probe."""
        from PySide6.QtNetwork import QLocalServer

        if self._server is not None or self._closed:
            return False
        if self._endpoint.path is not None:
            try:
                ensure_private_dir(self._endpoint.path.parent)
            except SingleInstanceError:
                return False
        if self._endpoint.path is not None:
            if os.path.lexists(self._endpoint.path):
                try:
                    st = os.lstat(self._endpoint.path)
                except OSError:
                    return False
                if not is_safe_stale_socket(st):
                    return False
                if probe_local_server(self._endpoint.name, 400):
                    return False
                remove_stale_socket_file(self._endpoint.path)
                if os.path.lexists(self._endpoint.path):
                    return False
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        server.newConnection.connect(self._on_new_connection)
        if not server.listen(self._endpoint.name):
            server.close()
            server.deleteLater()
            return False
        self._server = server
        self._identity = capture_socket_inode(self._endpoint.path)
        return True

    def _on_new_connection(self) -> None:
        server = self._server
        if server is None:
            return
        while server.hasPendingConnections():
            sock: Any = server.nextPendingConnection()
            if sock is None:
                return
            if len(self._clients) >= self._max_connections:
                sock.abort()
                sock.close()
                sock.deleteLater()
                continue
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(self._client_timeout_ms)
            timer.timeout.connect(partial(self._drop_client, sock))
            timer.start()
            self._clients[sock] = (bytearray(), timer)
            sock.readyRead.connect(partial(self._on_ready_read, sock))
            sock.disconnected.connect(partial(self._drop_client, sock))

    def _on_ready_read(self, sock: Any) -> None:
        state = self._clients.get(sock)
        if state is None:
            return
        buf, timer = state
        try:
            for _ in range(4):
                available = int(sock.bytesAvailable())
                if available <= 0:
                    break
                buf.extend(bytes(sock.read(min(available, MAX_PAYLOAD))))
                if len(buf) > 2 * MAX_PAYLOAD:
                    self._drop_client(sock)
                    return
            result = try_parse_frame(buf)
            if result.rejected:
                self._drop_client(sock)
                return
            if result.message is None:
                return
            self._clients.pop(sock, None)
            timer.stop()
            timer.deleteLater()
            sock.write(ACK_FRAME)
            sock.flush()
            self.request_received.emit(dict(result.message))
            QTimer.singleShot(0, sock, partial(self._finish_client, sock))
        except Exception:
            _log.warning("local IPC client handling failed", exc_info=True)
            self._drop_client(sock)

    def _finish_client(self, sock: Any) -> None:
        try:
            sock.flush()
            sock.disconnectFromServer()
        except RuntimeError:
            pass
        finally:
            try:
                sock.deleteLater()
            except RuntimeError:
                pass

    def _drop_client(self, sock: Any) -> None:
        state = self._clients.pop(sock, None)
        if state is None:
            return
        state[1].stop()
        state[1].deleteLater()
        try:
            sock.blockSignals(True)
            sock.abort()
            sock.close()
            sock.deleteLater()
        except RuntimeError:
            pass

    def close(self) -> None:
        """Stop listening, drop pending peers and unlink only our own socket inode."""
        if self._closed:
            return
        self._closed = True
        for sock in list(self._clients):
            self._drop_client(sock)
        self._clients.clear()
        if self._server is not None:
            self._close_listener_preserving_replacements()
            self._server.deleteLater()
            self._server = None
        if self._endpoint.path is not None:
            unlink_if_same_socket(self._endpoint.path, self._identity)
        self._identity = None

    def _close_listener_preserving_replacements(self) -> None:
        """Close the Qt listener without letting Qt unlink a replacement file.

        ``QLocalServer.close`` removes its socket path unconditionally on POSIX; move
        a changed or non-socket entry aside atomically inside our private dir first.
        """
        path = self._endpoint.path
        aside: Path | None = None
        server = self._server
        if server is None:
            return
        if path is not None:
            try:
                current = capture_socket_inode(path)
                if current is None or current != self._identity:
                    if os.path.lexists(path):
                        aside = path.with_name(f"{path.name}.old-{id(self):x}")
                        os.rename(path, aside)
            except OSError:
                aside = None
        try:
            server.close()
        finally:
            if aside is not None and path is not None and os.path.lexists(aside):
                try:
                    os.rename(aside, path)
                except OSError:
                    pass


def load_catalogues() -> dict[str, Catalogue]:
    """The shipped dictionaries."""
    return {lang: load_catalogue(read_resource("locales", f"{lang}.toml")) for lang in LANGUAGES}


def startup_issues(
    found: tuple[Issue, ...], format_error: Issue | None, unreadable: OSError | None = None
) -> tuple[Issue, ...]:
    """What the user is told about a settings file that was refused at start."""
    if unreadable is not None:
        reason = unreadable.strerror or type(unreadable).__name__
        return (issue("settings.startup.unreadable", reason=reason),)
    if format_error is not None:
        return (issue("settings.startup.reset"),)
    if found:
        return (issue("settings.startup.dropped", count=len(found)),)
    return ()


def open_store(path: Path, check: StartupCheck) -> SettingsStore:
    """``QSettings`` on the checked file; values in memory when the file could not be
    checked (``QSettings`` never opens an unchecked file)."""
    if check.unreadable is not None:
        return MemorySettingsStore()
    return QSettingsStore(path)


def _libusb_backend() -> object | None:
    """The libusb backend of libusb-package for pyusb."""
    module: Any = lazy.libusb_package()
    if module.get_library_path() is None:
        raise ImportError("libusb")
    backend: object | None = module.get_libusb1_backend()
    if backend is None:
        raise ImportError("libusb")
    return backend


def splash_choices(path: Path) -> tuple[str | None, str | None]:
    """The language and the theme stored in ``path`` for the splash, read with the
    pre-parser only (``QSettings`` never sees an unchecked file); ``None`` for a value that is
    absent, not valid or not readable. Anything but a regular file is not opened."""
    try:
        if not path.is_file():
            return None, None
        entries = parse_ini(read_limited(path)).entries
    except (OSError, ProfileFormatError):
        return None, None
    language = entries.get("ui/language")
    theme = entries.get("ui/theme")
    return (
        language if language in LANGUAGES else None,
        theme if theme in THEME_ORDER else None,
    )


def make_splash(path: Path) -> Splash:
    """The splash, made before :func:`build` loads the dictionaries, the settings and the
    themes (UX74): one dictionary and one theme, chosen as the settings in ``path`` say."""
    stored_language, stored_theme = splash_choices(path)
    language = stored_language or pick_language(QLocale.system().name(), frozenset(LANGUAGES))
    catalogues = {
        lang: load_catalogue(read_resource("locales", f"{lang}.toml"))
        for lang in {language, FALLBACK_LANGUAGE}
    }
    translator = Translator(catalogues, language)
    theme_id = resolve(stored_theme or SYSTEM, os_prefers_dark())
    theme = load_theme(read_resource("themes", f"{theme_id}.toml"), theme_id)
    icons = IconProvider(resources_dir() / "icons", theme)
    app = QApplication.instance()
    if isinstance(app, QApplication):
        app.setWindowIcon(icons.app_icon())
    return Splash(
        translator.t("app.name"),
        translator.t("splash.version", version=version()),
        theme,
        icons,
    )


def _device_factory(
    session_id: str,
    kind: ChannelKind,
    channel_kinds: ChannelKindBook,
    discoveries: dict[ChannelKind, DeviceDiscovery],
    platform: str,
) -> Callable[[], Backend]:
    """Capture one selection per session. The worker resolves it on every open."""
    if kind is ChannelKind.ETHERNET:
        ethernet_selection = channel_kinds.device(session_id)

        def ethernet_backend() -> EthernetBackend:
            if ethernet_selection is None:
                raise EthernetError("ethernet.error.missing", permanent=True)
            draft, info = ethernet_selection
            assert isinstance(draft.settings, EthernetSettings)
            return EthernetBackend(
                draft.settings, info, draft.device, discoveries[kind].scan, platform
            )

        return ethernet_backend

    selected = channel_kinds.device_for_open(session_id)
    location = channel_kinds.usb_location(session_id)

    def usb_backend() -> UsbBackend | HidBackend:
        if selected is None:
            raise UsbError("usb.error.missing")
        draft, info = selected
        scan = discoveries[kind].scan
        if isinstance(draft.settings, UsbSettings):
            return UsbBackend(
                draft.settings,
                info,
                scan,
                platform,
                lazy.usb,
                _libusb_backend,
                key=draft.device,
                location=location,
            )
        assert isinstance(draft.settings, HidSettings)
        return HidBackend(draft.settings, info, scan, platform, lazy.hid, key=draft.device)

    return usb_backend


def build(app: QApplication, path: Path) -> UiContext:
    """Load resources and settings and build the presentation context."""
    del app
    catalogues = load_catalogues()
    specs = load_actions(read_resource("actions.toml"))
    default_language = pick_language(QLocale.system().name(), frozenset(catalogues))
    registry = build_registry(default_language, (s.id for s in specs))
    for device_key in (*DEVICE_KEYS, *SERIAL_KEYS, *NETWORK_KEYS, *USB_KEYS, *ETHERNET_KEYS):
        registry.register(device_key)
    check = check_settings_file(path, registry.names() | {FORMAT_KEY.name}, CURRENT_FORMAT)
    settings = Settings(open_store(path, check), registry)
    settings.migrate()
    language_setting = registry.get("ui/language")
    language = (
        settings.text_of(language_setting) if language_setting is not None else default_language
    )
    translator = Translator(catalogues, language)
    themes = {
        tid: load_theme(read_resource("themes", f"{tid}.toml"), tid)
        for tid in THEME_ORDER
        if tid != SYSTEM
    }
    manager = ThemeManager(themes, load_base_tokens(read_resource("themes", "tokens.base.toml")))
    manager.apply(settings.get(THEME))
    icons = IconProvider(resources_dir() / "icons", manager.theme)
    aliases = AliasBook(settings)
    discoveries = build_discoveries(
        lambda: aliases.registry,
        lazy.usb,
        lazy.hid,
        lazy.serial_list_ports,
        lazy.psutil,
        sys.platform,
        usb_backend=_libusb_backend,
    )
    discovery = DiscoveryPoller(discoveries)
    serial_settings = SerialSettingsFacade(settings)
    tcp_settings = TcpSettingsFacade(settings)
    udp_settings = UdpSettingsFacade(settings)
    channel_kinds = ChannelKindBook()
    tls_passwords = TlsPasswordBook()
    clock = PerfCounterClock()

    def make_channel_session(session_id: str) -> ChannelSession:
        def make_worker(delivery: SessionDelivery) -> ChannelWorker | WorkerBinding:
            platform = sys.platform
            kind = channel_kinds.get(session_id)
            retry = channel_kinds.policy(session_id)
            enabled = retry.enabled if retry else False
            policy = (
                ReconnectPolicy(retry.initial_ms * 1_000_000, retry.maximum_ms * 1_000_000)
                if retry
                else ReconnectPolicy()
            )
            if kind is ChannelKind.TCP_CLIENT:
                tcp_current = replace(tcp_settings.load(), role="client")
                delivery.configure(kind, tcp_current.tls.enabled)
                worker = ChannelWorker(
                    lambda: TcpClientBackend(
                        tcp_current,
                        platform=platform,
                        clock=clock,
                        password=tls_passwords.provider(session_id),
                    ),
                    delivery,
                    clock,
                    reconnect=policy,
                )
                return WorkerBinding(worker, auto_reconnect=tcp_current.auto_reconnect)
            if kind is ChannelKind.TCP_SERVER:
                server_current = replace(tcp_settings.load(), role="server")
                delivery.configure(kind, server_current.tls.enabled)
                worker = ChannelWorker(
                    lambda: TcpServerBackend(
                        server_current,
                        platform=platform,
                        clock=clock,
                        password=tls_passwords.provider(session_id),
                    ),
                    delivery,
                    clock,
                    reconnect=policy,
                )
                return WorkerBinding(
                    worker,
                    auto_reconnect=enabled,
                    target_required=server_current.send_target == "selected",
                )
            if kind is ChannelKind.UDP:
                udp_current = udp_settings.load()
                delivery.configure(kind, False)
                return WorkerBinding(
                    ChannelWorker(
                        lambda: UdpBackend(
                            udp_current,
                            platform=platform,
                            clock=clock,
                            network=psutil_snapshot(lazy.psutil),
                        ),
                        delivery,
                        clock,
                        reconnect=policy,
                    ),
                    auto_reconnect=enabled,
                )
            if kind in (ChannelKind.USB, ChannelKind.HID, ChannelKind.ETHERNET):
                factory = _device_factory(session_id, kind, channel_kinds, discoveries, platform)
                delivery.configure(kind, False)
                return WorkerBinding(
                    ChannelWorker(factory, delivery, clock, reconnect=policy),
                    auto_reconnect=enabled,
                )
            serial_current = serial_settings.load()
            delivery.configure(ChannelKind.SERIAL, False)
            return WorkerBinding(
                ChannelWorker(
                    lambda: PySerialBackend(
                        serial_current, lazy.serial, platform=platform, clock=clock
                    ),
                    delivery,
                    clock,
                    reconnect=policy,
                ),
                auto_reconnect=enabled,
            )

        return ChannelSession(session_id, make_worker, clock)

    from protobench.infrastructure.capture import Writer
    from protobench.infrastructure.formats import ExperimentCodec
    from protobench.infrastructure.formats.files import Files

    experiment_files = Files(ExperimentCodec(importlib.import_module), version())

    def protocol_files() -> ProtocolFiles:
        from protobench.infrastructure.protocol_editor import EditorFiles

        return EditorFiles(
            lazy.load, version(), resources_dir() / "library", path.parent / "drafts"
        )

    def photometer_server_factory() -> ExampleServerPort:
        from protobench.infrastructure.photometer_example_server import (
            PhotometerExampleServer,
        )

        return PhotometerExampleServer()

    return UiContext(
        protocol_files=protocol_files,
        capture_factory=lambda options: Writer(
            options, Translator(catalogues, translator.language)
        ),
        translator=translator,
        settings=settings,
        profiles=ProfileService(settings, IniProfileFile()),
        themes=manager,
        icons=icons,
        action_specs=specs,
        licences=load_licences(read_resource("licences.toml")),
        licence_text=lambda name: read_licence_resource(name).decode("utf-8"),
        connection_files=ConnectionFiles(path.parent / "profiles", version()),
        settings_path=path,
        version=version(),
        startup_issues=startup_issues(check.dropped, check.format_error, check.unreadable),
        discovery=discovery,
        aliases=aliases,
        channel_sessions=make_channel_session,
        channel_kinds=channel_kinds,
        tls_passwords=tls_passwords,
        check_tls_files=check_tls_files,
        experiment_codec_factory=lambda: ExperimentCodec(importlib.import_module),
        experiment_files=experiment_files,
        photometer_server_factory=photometer_server_factory,
    )


def _report_single_instance_error(path: Path, key: str) -> int:
    """One localized stderr line, in the profile's stored language, without a traceback."""
    stored_language, _theme = splash_choices(path)
    language = stored_language or pick_language(QLocale.system().name(), frozenset(LANGUAGES))
    translator = Translator(load_catalogues(), language)
    message = translator.t(key)
    stream = getattr(sys, "stderr", None)
    if stream is not None:
        stream.write(message + "\n")
        stream.flush()
    else:
        os.write(2, (message + "\n").encode("utf-8", errors="replace"))
    return 2


def _single_instance_entry(
    args: argparse.Namespace, path: Path
) -> tuple[int | None, SocketEndpoint | None, dict[str, Any]]:
    """Early second-instance check: exit code when forwarded/invalid, else server inputs."""
    if args.check_start:
        return None, None, {}
    endpoint = endpoint_for(path)
    try:
        request = make_open_session_request(getattr(args, "files", None) or ())
    except ValueError:
        code = _report_single_instance_error(path, "single_instance.forward_failed")
        return code, None, {}
    if forward_request(endpoint.name, request, connect_timeout_ms=250, timeout_ms=1500):
        return 0, None, request
    return None, endpoint, request


def _attach_server(
    endpoint: SocketEndpoint,
    request: dict[str, Any],
    handler: Callable[[dict[str, Any]], None],
) -> tuple[SingleInstanceServer | None, str | None]:
    """Bind the single-instance server, or forward/announce a lost cold-start race.

    Returns ``(server, None)`` on listen, ``(None, "forwarded")`` when a concurrent cold
    starter won the bind and took our request, or ``(None, error_key)`` on failure.
    """

    def deliver(message: object) -> None:
        try:
            if isinstance(message, dict):
                handler(cast("dict[str, Any]", message))
        except Exception:
            _log.warning("forwarded session delivery failed", exc_info=True)

    server = SingleInstanceServer(endpoint)
    if server.start():
        server.request_received.connect(deliver, Qt.ConnectionType.QueuedConnection)
        return server, None
    server.close()
    if forward_request(endpoint.name, request, connect_timeout_ms=400, timeout_ms=1500):
        return None, "forwarded"
    return None, "single_instance.listen_failed"


def run(args: argparse.Namespace, started: float) -> int:
    """Start the GUI, or forward a second interactive launch to the running instance."""
    install_pickle_guard()
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        app = QApplication(sys.argv[:1])
    app.setApplicationName("ProtoBench")
    app.setApplicationVersion(version())
    with tempfile.TemporaryDirectory(prefix="protobench-check-") as scratch:
        path = args.settings_file or (
            Path(scratch) / "check.ini" if args.check_start else settings_path()
        )
        early_code, endpoint, request = _single_instance_entry(args, path)
        if early_code is not None:
            return early_code
        use_private_qt_folder((Path(scratch) if args.check_start else config_dir()) / QT_FOLDER)
        splash = make_splash(path)
        splash.start()
        ctx = build(app, path)
        window = MainWindow(ctx)
        window.first_painted.connect(splash.finish)
        failed = False
        previous_hook = sys.excepthook
        if args.check_start:

            def finish() -> None:
                if failed:
                    app.exit(1)
                    return
                elapsed = (time.perf_counter() - started) * 1000
                _check_simulator()
                _write_check_start_output(
                    f"{CHECK_START_OK} first_paint_ms={elapsed:.1f} simulator=ok protocol=ok\n"
                )
                app.exit(0)

            def event_loop_failure(
                _kind: type[BaseException], exc: BaseException, _traceback: object
            ) -> None:
                nonlocal failed
                failed = True
                _report_check_start_failure(exc)
                app.exit(1)

            window.first_painted.connect(finish)
            QTimer.singleShot(60_000, window, lambda: app.exit(3))
            sys.excepthook = event_loop_failure
        single_server: SingleInstanceServer | None = None
        server_state: str | None = None
        if endpoint is not None:
            single_server, server_state = _attach_server(
                endpoint, request, window.handle_forwarded_launch
            )
        try:
            if server_state == "forwarded":
                return 0
            if server_state is not None:
                return _report_single_instance_error(path, "single_instance.listen_failed")
            window.show()
            with SwitchIntervalPolicy().scoped():
                code = app.exec()
        finally:
            if single_server is not None:
                single_server.close()
            if args.check_start:
                sys.excepthook = previous_hook
            window.shutdown()
            window.hide()
            window.deleteLater()
        return 1 if failed else code


def _check_simulator() -> None:
    """Exercise raw and protocol loopback without opening a physical channel."""
    from protobench.infrastructure.simulator_check import check_protocol
    from protobench.domain.simulator import Echo, Scheduler
    from protobench.infrastructure.transports.loopback import LoopbackBackend

    backend = LoopbackBackend(Echo(), Scheduler())
    message = b"\x00\x16\x5b\xff"
    backend.open()
    try:
        sent = backend.write(message, 1)
        reply = backend.read(len(message), 1)
        if sent != len(message) or reply is None or reply.data != message:
            raise RuntimeError("simulator exchange failed")
    finally:
        backend.close()
    if not check_protocol(lazy.load, version()):
        raise RuntimeError("simulator exchange failed")


def _write_check_start_output(text: str) -> None:
    """Write the success line through Python or the captured stdout descriptor."""
    stream = getattr(sys, "stdout", None)
    if stream is not None:
        stream.write(text)
        stream.flush()
        return
    os.write(1, text.encode("utf-8", errors="replace"))


def _report_check_start_failure(exc: BaseException) -> None:
    """Report outside PyInstaller's modal traceback hook, including in windowed builds."""
    text = f"{CHECK_START_FAILED} {type(exc).__name__}: {exc}\n"
    stream = getattr(sys, "stderr", None)
    try:
        if stream is not None:
            stream.write(text)
            stream.flush()
            return
    except (AttributeError, OSError, ValueError):
        pass
    try:
        os.write(2, text.encode("utf-8", errors="replace"))
    except OSError:
        pass


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of ``protobench`` and ``python -m protobench``."""
    started = time.perf_counter()
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.version:
        # A windowed build started without a console has no stdout.
        if sys.stdout is not None:  # pyright: ignore[reportUnnecessaryComparison]
            sys.stdout.write(version() + "\n")
        return 0
    try:
        return run(args, started)
    except Exception as exc:
        if not args.check_start:
            raise
        _report_check_start_failure(exc)
        return 1
