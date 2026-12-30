"""Release build: PyInstaller folder, OS package, start check, report (product spec 14.4).

- PyInstaller one-folder build, the program's files in ``_internal``; tests are never
  collected (only what ``protobench.app`` imports, plus the resources).
- Release folder ``build/release/ProtoBench-<version>-pyinstaller-<version>-python<version>
  -<os>-<arch>``.
- Packed per OS: AppImage on Linux (official appimagetool), zip on Windows, ``.app`` in a
  zip on macOS (DMG is a later step; Windows and macOS are checked by the user).
- Linux: the GTK platform theme plugin is dropped together with the system libraries only it
  needed (gtk, cairo, pango and the rest; decision on M0 point 13): the app draws its own
  themes, and those libraries would need licence records.
- ``--check-start`` of the built program (and of the AppImage). In M0 it paints the main
  window; the real exchange with the simulator joins with M1.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import importlib
import importlib.util
import io
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from buildtools import workspace

if TYPE_CHECKING:
    from protobench.application.library_programs import LibraryProgramEntry
    from protobench.application.protocol_editor import LibraryEntry
    from protobench.domain.model.experiment import ExperimentDocument
    from protobench.domain.model.protocol import Protocol

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
WORK = BUILD / "pyinstaller"
RELEASE = BUILD / "release"
TOOLS = BUILD / "tools"
NAME = "ProtoBench"
RESOURCES = ROOT / workspace.UI_RESOURCES
LIBRARY_DEST = "protobench/resources/library"
LIBRARY_MANIFESTS = ("manifest.json", "programs_manifest.json")
ICONS = ROOT / "packaging" / "icons"
APPIMAGETOOL_VERSION = "1.9.1"
APPIMAGETOOL_URL = (
    "https://github.com/AppImage/appimagetool/releases/download/"
    f"{APPIMAGETOOL_VERSION}/appimagetool-{{arch}}.AppImage"
)
APPIMAGETOOL_SHA256 = {
    "x86_64": "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0",
    "aarch64": "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158",
}
"""appimagetool release and the SHA-256 of its AppImage per architecture (the digests GitHub
publishes for the release assets, equal to the files downloaded and hashed by hand). The tool is
executed in every build, so only this release is accepted; a new release changes both here."""
#: Never in the build: test and development packages, and the packaging tools (the Windows
#: analysis pulled setuptools in although no module of the program imports it).
EXCLUDES = (
    "tkinter", "pytest", "hypothesis", "mutmut", "_pytest", "pytestqt", "xdist", "coverage",
    "setuptools", "_distutils_hack", "pkg_resources", "distutils",
)  # fmt: skip
RUNTIME_VERSION = "20251108"
RUNTIME_URL = (
    "https://github.com/AppImage/type2-runtime/releases/download/"
    f"{RUNTIME_VERSION}/runtime-{{arch}}"
)
RUNTIME_SHA256 = {
    "x86_64": "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d",
    "aarch64": "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444",
}
"""AppImage type2 runtime release and the SHA-256 of the file per architecture (the digests
GitHub publishes; for x86_64 the release's detached signature also verifies). The runtime is
embedded in every AppImage; its licences are the record ``appimage-runtime``."""
RUNTIME_GIT_URL = "https://github.com/AppImage/type2-runtime.git"
RUNTIME_COMMIT = "dd6cebedcbddde9c82f89b011e8e1d40b6e43868"
"""The commit the tag ``RUNTIME_VERSION`` of the runtime's repository must point to."""
LIBFUSE_VERSION = "3.15.0"
LIBFUSE_URL = (
    "https://github.com/libfuse/libfuse/releases/download/"
    f"fuse-{LIBFUSE_VERSION}/fuse-{LIBFUSE_VERSION}.tar.xz"
)
LIBFUSE_SHA256 = "70589cfd5e1cff7ccd6ac91c86c01be340b227285c5e200baa284e401eea2ca0"
SQUASHFUSE_VERSION = "0.5.2"
SQUASHFUSE_URL = f"https://github.com/vasi/squashfuse/archive/{SQUASHFUSE_VERSION}.tar.gz"
SQUASHFUSE_SHA256 = "db0238c5981dabbd80ee09ae15387f390091668ca060a7bc38047912491443d3"
"""Sources of what the runtime is built from, pinned like the runtime: its repository at the
commit of the tag, libfuse (statically linked, LGPL-2.1) and squashfuse. They go next to every
AppImage as a source bundle (``runtime_sources``); the licence text offers it."""
CHECK_OK = "CHECK-START OK"
#: Libraries the program imports through ``protobench.lazy`` (``importlib``), which PyInstaller
#: does not see. Protocol parsers, discovery and pyserial URL handlers ship on every OS.
#: Generic USB ships everywhere. Linux HID uses hidraw.
HIDDEN_IMPORTS = (
    "serial.tools.list_ports",
    "serial.urlhandler.protocol_loop",
    "serial.urlhandler.protocol_socket",
    "serial.urlhandler.protocol_rfc2217",
    "serial.rfc2217",
    "psutil",
    "regex",
    "yaml",
    "usb",
    "usb.backend.libusb1",
    "libusb_package",
    "pyqtgraph",
    "pyqtgraph.exporters",
    "numpy",
)
HIDDEN_IMPORTS_NOT_LINUX = ("hid",)
NOT_SHIPPED_YET: tuple[str, ...] = ()
"""No lazy modules remain unshipped; pyqtgraph and numpy ship from W32."""
DROPPED_PLUGINS = ("PySide6/Qt/plugins/platformthemes/libqgtk3.so",)
"""Plugins removed from a Linux build (paths inside ``_internal``)."""
HOST_LIBRARIES = (
    # Astra Linux only (mandatory access control, GOST crypto); Astra's builds of D-Bus,
    # systemd and Kerberos link them, so those come from the host as well.
    "libparsec-aux.so.", "libparsec-base.so.", "libpdp.so.", "libgost.so.", "libflygetexe.so.",
    # Part of every desktop's ABI; a bundled copy may not match the host's daemons and PAM.
    "libdbus-1.so.", "libsystemd.so.", "libpam.so.", "libaudit.so.", "libcap-ng.so.",
    "libgssapi_krb5.so.", "libkrb5.so.", "libk5crypto.so.", "libkrb5support.so.",
    "libcom_err.so.", "libkeyutils.so.",
    # AlmaLinux 8 (manylinux_2_28, the release build image): glib2 links gnutls and its chain
    # (gmp, hogweed, idn2, nettle, p11-kit, tasn1, unistring), freetype links bz2, selinux
    # links pcre2, the xcb libraries link Xau. Not shipped, so they need no licence record.
    "libXau.so.", "libbz2.so.", "libgmp.so.", "libgnutls.so.", "libhogweed.so.", "libidn2.so.",
    "libnettle.so.", "libp11-kit.so.", "libpcre2-8.so.", "libtasn1.so.", "libunistring.so.",
)  # fmt: skip
"""Libraries never shipped on Linux (name prefixes): the host's copy is used. Top-level
``_internal`` files, and the ``.hmac`` files of these libraries in subfolders, are dropped.
Everything they alone needed is dropped by the reachability walk."""
GLIBC_LOADERS = ("ld-linux", "ld64.so.")
"""Name prefixes of glibc's dynamic loader (``ld-linux-x86-64.so.2``, ``ld-linux-aarch64.so.1``,
``ld64.so.2``): libstdc++ lists it as needed; PyInstaller's own exclude list does not know it."""
OWN_LIBRARIES = ("libQt6", "libpyside6", "libshiboken6", "libpython")
"""Top-level ``_internal`` libraries that are always kept (the rest must be needed)."""
EXTENSION_MODULES = ("*.cpython-*.so", "*.abi3.so")
"""Top-level ``_internal`` files that are Python extension modules (the file name patterns):
the interpreter imports them by name, no ELF file lists them as needed, so they are roots."""
CTYPES_LIBRARIES = ("libusb-1.0.so",)
"""Top-level ``_internal`` libraries loaded at run time by name (name prefixes), so no ELF
file lists them as needed; they are roots. ``libusb-1.0.so``: pyusb finds it with
``ctypes.util.find_library`` and ``ctypes.CDLL``. A library the program loads with ctypes or
dlopen joins this list with the milestone that adds it."""


@dataclass(frozen=True)
class Target:
    """Names of one build."""

    version: str
    builder_version: str
    python: str
    os_name: str
    arch: str
    suffix: str = ""

    @property
    def folder(self) -> str:
        """Release folder name (product spec 14.4, plus optional edition suffix)."""
        return (
            f"{NAME}-{self.version}-pyinstaller-{self.builder_version}"
            f"-python{self.python}-{self.os_name}-{self.arch}{self.suffix}"
        )


def current_target() -> Target:
    """The build this machine makes."""
    os_name = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    machine = platform.machine().lower() or "unknown"
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    return Target(
        metadata.version("protobench"),
        metadata.version("pyinstaller"),
        f"{sys.version_info.major}.{sys.version_info.minor}",
        os_name,
        arch,
    )


def exe_name() -> str:
    """File name of the program in the folder."""
    return f"{NAME}.exe" if sys.platform == "win32" else NAME


def hidden_imports(platform: str) -> tuple[str, ...]:
    """The hidden imports of a build on ``platform`` (a ``sys.platform`` value)."""
    base = (
        HIDDEN_IMPORTS
        if platform.startswith("linux")
        else (*HIDDEN_IMPORTS, *HIDDEN_IMPORTS_NOT_LINUX)
    )
    return tuple(dict.fromkeys((*base, *_pyqtgraph_submodule_imports())))


def _pyqtgraph_submodule_imports() -> tuple[str, ...]:
    """Pure filesystem list of pyqtgraph module names for --hidden-import (no subprocess).

    PyInstaller's ``collect_submodules`` runs a Python subprocess, which breaks unit tests
    that monkeypatch ``subprocess.run`` and is slower than walking package ``.py`` files.
    Optional ``examples`` (create QApplication) and ``opengl`` (needs PyOpenGL) are skipped.
    """
    spec = importlib.util.find_spec("pyqtgraph")
    if spec is None or not spec.submodule_search_locations:
        return ()
    root = Path(next(iter(spec.submodule_search_locations)))
    names: list[str] = []
    for path in sorted(root.rglob("*.py")):
        parts = list(path.relative_to(root).parts)
        if parts and parts[0] in ("examples", "opengl"):
            continue
        if parts[-1] == "__init__.py":
            parts = parts[:-1]
        else:
            parts[-1] = parts[-1][:-3]
        if parts:
            names.append(".".join(("pyqtgraph", *parts)))
    return tuple(names)


def icon_options(platform: str) -> tuple[str, ...]:
    """PyInstaller arguments for the approved Windows or macOS application icon."""
    folder = {"win32": "windows", "darwin": "macos"}.get(platform)
    if folder is None:
        return ()
    suffix = "ico" if platform == "win32" else "icns"
    return ("--icon", str(ICONS / folder / f"protobench.{suffix}"))


def _windows_version_parts(version: str) -> tuple[int, ...]:
    """The PE fixed version contains four unsigned 16-bit words."""
    parts = version.split(".")
    if len(parts) != 4 or not all(
        p.isascii() and p.isdecimal() and len(p) <= 5 and int(p) <= 65535 for p in parts
    ):
        raise ValueError(f"invalid Windows version: {version!r}")
    return tuple(map(int, parts))


def windows_version_resource(version: str) -> str:
    """PyInstaller version file with one Unicode string table (0409, code page 1200)."""
    parts = _windows_version_parts(version)
    return f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={parts}, prodvers={parts}),
    kids=[
        StringFileInfo([StringTable('040904B0', [
            StringStruct('FileDescription', {NAME!r}),
            StringStruct('FileVersion', {version!r}),
            StringStruct('OriginalFilename', '{NAME}.exe'),
            StringStruct('ProductName', {NAME!r}),
            StringStruct('ProductVersion', {version!r}),
        ])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])]),
    ],
)
"""


def check_windows_version(program: Path) -> None:
    """Read back both numeric PE versions before running the Windows build."""
    version = metadata.version("protobench")
    major, minor, patch, tweak = _windows_version_parts(version)
    expected = ((major << 16) | minor, (patch << 16) | tweak)
    reader = importlib.import_module("PyInstaller.utils.win32.versioninfo")
    info = reader.read_version_info_from_executable(str(program))
    if info is None or info.ffi is None:
        raise RuntimeError(f"{program.name}: missing Windows version resource")
    fixed = info.ffi
    if (fixed.fileVersionMS, fixed.fileVersionLS) != expected or (
        fixed.productVersionMS,
        fixed.productVersionLS,
    ) != expected:
        raise RuntimeError(f"{program.name}: expected file and product version {version}")


def source_revision() -> str:
    """The source commit embedded in a frozen smoke build, or ``unknown`` outside git."""
    try:
        found = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "unknown"
    revision = found.stdout.strip()
    return revision if found.returncode == 0 and revision else "unknown"


def generated_entry() -> str:
    """The normal application entry plus an explicit, loopback-only Serial smoke mode."""
    return """SMOKE_BUILD_ID = __SMOKE_BUILD_ID__
import argparse
import ipaddress
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

CHECK_SERIAL_SMOKE = "CHECK-SERIAL-SMOKE "
CHECK_SERIAL_SMOKE_IDENTITY = "CHECK-SERIAL-SMOKE-IDENTITY "


def _wait(delivery, predicate, deadline_ns, clock):
    events = []
    while clock.monotonic_ns() < deadline_ns:
        events.extend(delivery.drain_control())
        events.extend(delivery.drain_bulk(0, force=True))
        if predicate(events):
            return events
        time.sleep(0.001)
    raise TimeoutError("serial smoke deadline expired")


def _settings(path):
    from protobench.application.settings.facade import CURRENT_FORMAT, FORMAT_KEY, Settings
    from protobench.application.settings.keys import SettingsRegistry
    from protobench.application.transport.serial_settings import SERIAL_KEYS, SerialSettingsFacade
    from protobench.infrastructure.profile_ini import check_settings_file
    from protobench.infrastructure.settings_qt import QSettingsStore

    registry = SettingsRegistry(SERIAL_KEYS)
    checked = check_settings_file(path, registry.names() | {FORMAT_KEY.name}, CURRENT_FORMAT)
    if checked.format_error is not None or checked.unreadable is not None:
        raise ValueError("scratch settings were refused")
    return SerialSettingsFacade(Settings(QSettingsStore(path), registry)).load()


def _scheme(port):
    if port == "loop://":
        return "loop"
    parsed = urlsplit(port)
    if parsed.scheme == "socket" and parsed.port is not None:
        try:
            address = ipaddress.ip_address(parsed.hostname or "")
        except ValueError:
            pass
        else:
            if address.is_loopback:
                return "socket"
    raise ValueError("serial smoke endpoint is not loopback-only")


def _serial_smoke(settings_path, payload_hex):
    from protobench.application.transport.delivery import SessionDelivery
    from protobench.domain.transport import ChannelState, SendRequest, TransactionDone, TxStatus
    from protobench.infrastructure.transports.clock import PerfCounterClock
    from protobench.infrastructure.transports.serial.backend import PySerialBackend
    from protobench.infrastructure.transports.worker import ChannelWorker
    from protobench import lazy

    payload = bytes.fromhex(payload_hex)
    if not 1 <= len(payload) <= 64:
        raise ValueError("payload must contain 1..64 bytes")
    settings = _settings(settings_path)
    scheme = _scheme(settings.port)
    clock = PerfCounterClock()
    delivery = SessionDelivery(lambda _lane: None)
    worker = ChannelWorker(
        lambda: PySerialBackend(settings, lazy.serial, platform=sys.platform, clock=clock),
        delivery,
        clock,
        read_quantum_s=0.005,
    )
    try:
        worker.start()
        _wait(
            delivery,
            lambda events: any(
                isinstance(event, ChannelState) is False
                and getattr(event, "state", None) is ChannelState.OPEN
                for event in events
            ),
            clock.monotonic_ns() + 5_000_000_000,
            clock,
        )
        worker.submit(SendRequest(1, payload, expect_response=True, timeout_ms=2000))
        events = _wait(
            delivery,
            lambda found: any(isinstance(event, TransactionDone) for event in found),
            clock.monotonic_ns() + 5_000_000_000,
            clock,
        )
        done = next(event for event in events if isinstance(event, TransactionDone))
        if done.status is not TxStatus.ANSWERED or done.response != payload:
            raise RuntimeError(f"serial exchange failed: {done.status.value}")
        worker.close()
        if not worker.join(2.0) or worker.is_alive():
            raise RuntimeError("serial worker did not stop")
        return {
            "status": "OK",
            "build_id": SMOKE_BUILD_ID,
            "scheme": scheme,
            "tx_hex": payload.hex(),
            "rx_hex": done.response.hex(),
            "sent_at_ns": done.sent_at_ns,
            "received_at_ns": done.received_at_ns,
            "closed": not worker.is_alive(),
            "worker_alive": worker.is_alive(),
        }
    finally:
        worker.close()
        worker.join(2.0)


def _serial_smoke_main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-serial-smoke", action="store_true")
    parser.add_argument("--settings-file", type=Path, required=True)
    parser.add_argument("--payload-hex", required=True)
    args = parser.parse_args(argv[1:])
    try:
        evidence = _serial_smoke(args.settings_file, args.payload_hex)
    except Exception as exc:
        evidence = {"status": "ERROR", "error": type(exc).__name__, "build_id": SMOKE_BUILD_ID}
        print(CHECK_SERIAL_SMOKE + json.dumps(evidence, sort_keys=True), flush=True)
        return 1
    print(CHECK_SERIAL_SMOKE + json.dumps(evidence, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    if "--check-serial-smoke-identity" in sys.argv[1:]:
        print(
            CHECK_SERIAL_SMOKE_IDENTITY
            + json.dumps({"status": "OK", "build_id": SMOKE_BUILD_ID}, sort_keys=True),
            flush=True,
        )
        sys.exit(0)
    if "--check-serial-smoke" in sys.argv[1:]:
        sys.exit(_serial_smoke_main(sys.argv))
    from protobench.app import main
    sys.exit(main())
""".replace("__SMOKE_BUILD_ID__", repr(source_revision()), 1)


def _pyinstaller_cmd(
    entry: Path,
    extra_data: Sequence[tuple[Path, str]] = (),
    *,
    work: Path | None = None,
) -> list[str]:
    """PyInstaller command list; default ``extra_data=()`` is identical to the client build."""
    work_dir = WORK if work is None else work
    sep = ";" if sys.platform == "win32" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--name", NAME, "--contents-directory", "_internal",
        "--distpath", str(work_dir / "dist"), "--workpath", str(work_dir / "work"),
        "--specpath", str(work_dir),
        *(f"--paths={path}" for path in workspace.source_roots(ROOT)),
        "--add-data", f"{RESOURCES}{sep}protobench/resources",
        "--copy-metadata", "protobench",
        *icon_options(sys.platform),
        *(f"--exclude-module={m}" for m in EXCLUDES),
        *(f"--hidden-import={m}" for m in hidden_imports(sys.platform)),
        f"--additional-hooks-dir={ROOT / 'buildtools' / 'hooks'}",
        "--collect-binaries=libusb_package",
    ]  # fmt: skip
    for src, dest in extra_data:
        cmd.extend(["--add-data", f"{src}{sep}{dest}"])
    if sys.platform == "win32":
        cmd.extend(["--version-file", str(work_dir / "version.txt")])
    if sys.platform in ("win32", "darwin"):
        cmd.append("--windowed")
    cmd.append(str(entry))
    return cmd


# Windows 10 and later provide the UCRT. PyInstaller may collect additional
# forwarders from unrelated programs on PATH. Never copy them to the release.
# https://learn.microsoft.com/en-us/cpp/windows/universal-crt-deployment
_WINDOWS_OMISSIONS = {
    "ucrtbase.dll",
    # The app uses local Qt sockets and raster plots. Skip the Qt hook's host
    # OpenSSL pair and Mesa fallback, keeping CPython SSL and Qt's Schannel plugin.
    "libcrypto-3-x64.dll",
    "libssl-3-x64.dll",
    "pyside6/opengl32sw.dll",
    "pyside6/plugins/imageformats/qpdf.dll",
    *(
        f"api-ms-win-core-{name}.dll"
        for name in (
            "console-l1-1-0", "datetime-l1-1-0", "debug-l1-1-0", "errorhandling-l1-1-0",
            "file-l1-1-0", "file-l1-2-0", "file-l2-1-0", "handle-l1-1-0", "heap-l1-1-0",
            "interlocked-l1-1-0", "libraryloader-l1-1-0", "localization-l1-2-0",
            "memory-l1-1-0", "namedpipe-l1-1-0", "processenvironment-l1-1-0",
            "processthreads-l1-1-0", "processthreads-l1-1-1", "profile-l1-1-0",
            "rtlsupport-l1-1-0", "string-l1-1-0", "synch-l1-1-0", "synch-l1-2-0",
            "sysinfo-l1-1-0", "timezone-l1-1-0", "util-l1-1-0",
        )
    ),
    *(
        f"api-ms-win-crt-{name}-l1-1-0.dll"
        for name in (
            "conio", "convert", "environment", "filesystem", "heap", "locale", "math",
            "private", "process", "runtime", "stdio", "string", "time", "utility",
        )
    ),
}  # fmt: skip


# PyInstaller collects metadata for the standalone UI factories. The desktop supplies
# its own version. Keep any unexpected contents visible to the release file audit.
_UI_EGG_INFO = "protobench_ui.egg-info"
_UI_FILES = {"PKG-INFO", "SOURCES.txt", "dependency_links.txt", "requires.txt", "top_level.txt"}


def _editable_ui_metadata(path: Path) -> bool:
    if path.is_symlink() or path.is_junction() or not path.is_dir():
        return False
    entries = list(path.iterdir())
    return {p.name for p in entries} == _UI_FILES and all(
        stat.S_ISREG(p.lstat().st_mode) for p in entries
    )


def pyinstaller(
    target: Target,
    *,
    extra_data: Sequence[tuple[Path, str]] = (),
    release_root: Path | None = None,
    work_root: Path | None = None,
) -> Path:
    """Build the one-folder program; return the release folder.

    ``extra_data`` pairs ``(source_dir, bundle_dest)`` are appended as extra ``--add-data``
    arguments after ``RESOURCES``; ``release_root`` and ``work_root`` override ``RELEASE``
    and ``WORK`` for this call only (global paths are never mutated).
    """
    work = WORK if work_root is None else work_root
    out_root = RELEASE if release_root is None else release_root
    work.mkdir(parents=True, exist_ok=True)
    entry = work / "protobench_entry.py"
    entry.write_text(generated_entry(), "utf-8")
    if sys.platform == "win32":
        (work / "version.txt").write_text(windows_version_resource(target.version), "utf-8")
    cmd = _pyinstaller_cmd(entry, extra_data, work=work)
    subprocess.run(cmd, cwd=ROOT, check=True)
    folder = out_root / target.folder
    if folder.exists():
        shutil.rmtree(folder)
    out_root.mkdir(parents=True, exist_ok=True)
    built = work / "dist" / (f"{NAME}.app" if sys.platform == "darwin" else NAME)

    def skip_files(directory: str, names: list[str]) -> set[str]:
        relative = Path(directory).relative_to(built)
        skip = {name for name in names if (relative / name).as_posix().lower() in omissions}
        if relative == Path("_internal") and _UI_EGG_INFO in names:
            if _editable_ui_metadata(Path(directory) / _UI_EGG_INFO):
                skip.add(_UI_EGG_INFO)
        return skip

    binaries = _WINDOWS_OMISSIONS if sys.platform == "win32" else set()
    omissions = {"_internal/" + name for name in binaries}
    shutil.copytree(
        built,
        folder / built.name if sys.platform == "darwin" else folder,
        symlinks=True,
        ignore=skip_files if sys.platform.startswith(("linux", "win32")) else None,
    )
    if sys.platform.startswith("linux"):
        dropped = prune_linux(folder)
        print(f"pruned {len(dropped)} files: {' '.join(dropped)}")
    return folder


@dataclass(frozen=True)
class LibraryBundlePlan:
    """Validated flat library input and the exact files an extended bundle must contain."""

    source_dir: Path
    protocols: tuple[LibraryEntry, ...]
    programs: tuple[LibraryProgramEntry, ...]
    protocol_paths: tuple[str, ...]
    program_paths: tuple[str, ...]
    expected_files: frozenset[str]
    manifest_bytes: bytes
    programs_manifest_bytes: bytes
    staged_target: str = LIBRARY_DEST

    @property
    def protocol_count(self) -> int:
        """Number of bundled protocol manifest entries."""
        return len(self.protocols)

    @property
    def program_count(self) -> int:
        """Number of bundled program manifest entries."""
        return len(self.programs)


def _flat_relative(value: str) -> bool:
    return bool(value) and PurePosixPath(value).name == value and value not in (".", "..")


def _check_library_dir(library_input: Path) -> None:
    if library_input.is_symlink() or library_input.is_junction():
        raise ValueError(f"library input must not be a symlink or junction: {library_input}")
    if not library_input.exists() or not library_input.is_dir():
        raise ValueError(f"library input is not a directory: {library_input}")
    for child in sorted(library_input.iterdir()):
        if child.is_symlink() or child.is_junction() or not child.is_file():
            raise ValueError(f"unexpected non-file entry in library input: {child.name}")
    for name in LIBRARY_MANIFESTS:
        if not (library_input / name).is_file():
            raise ValueError(f"missing {name} in library input: {library_input}")


def _verify_program_refs(
    model: ExperimentDocument,
    program_key: str,
    entries: tuple[LibraryEntry, ...],
    proto_models: dict[str, Protocol],
) -> None:
    from protobench.domain.model.experiment_preflight import BoundProtocol, preflight
    from protobench.domain.validation import Level

    proto_by_key = {entry.key: entry for entry in entries}
    bound: dict[str, BoundProtocol] = {}
    for role in model.roles:
        ref = role.protocol
        if ref.id not in proto_by_key:
            raise ValueError(
                f"program {program_key} role {role.id} references unbundled protocol {ref.id!r}"
            )
        expected_file = proto_by_key[ref.id].relative
        if ref.file != expected_file:
            raise ValueError(
                f"program {program_key} role {role.id} protocol file {ref.file!r}"
                f" does not match bundled {expected_file!r}"
            )
        bound[role.id] = BoundProtocol(proto_models[ref.id])
    errors = [item for item in preflight(model, protocols=bound) if item.level is Level.ERROR]
    if errors:
        detail = ", ".join(f"{item.code}@{item.path}" for item in errors)
        raise ValueError(f"program {program_key} failed preflight: {detail}")


def validate_library_input(library_input: Path) -> LibraryBundlePlan:
    """Validate a flat extended library directory against Frozen contracts A and B.

    Every protocol entry must pass ``EditorFiles.read_entry`` and every program entry
    ``read_program_entry``; every role reference must resolve to a bundled protocol with a
    matching flat ``file`` basename and pass ``preflight`` with zero ERROR issues; and the
    directory's files must equal ``{manifest.json, programs_manifest.json}`` plus the exact
    declared entry paths (nothing undeclared, no subdirectories or symlinks).
    """
    from protobench import lazy
    from protobench.infrastructure.protocol_editor import EditorFiles

    library_input = Path(library_input)
    _check_library_dir(library_input)
    editor_files = EditorFiles(lazy.load, "0.1.0.0", library_input)
    entries = tuple(sorted(editor_files.entries(), key=lambda e: e.relative))
    programs = tuple(sorted(editor_files.program_entries(), key=lambda e: e.relative))
    if not entries:
        raise ValueError("library input manifest has no protocol entries")
    if not programs:
        raise ValueError("library input programs_manifest.json has no program entries")
    protocol_paths = tuple(entry.relative for entry in entries)
    program_paths = tuple(entry.relative for entry in programs)
    for rel in (*protocol_paths, *program_paths):
        if not _flat_relative(rel):
            raise ValueError(f"library file path must be a flat filename: {rel}")
    overlap = set(protocol_paths) & set(program_paths)
    if overlap:
        raise ValueError(f"protocol and program share a file path: {sorted(overlap)}")
    expected = frozenset({*LIBRARY_MANIFESTS, *protocol_paths, *program_paths})
    actual = frozenset(path.name for path in library_input.iterdir())
    if actual != expected:
        raise ValueError(
            "library input files differ from manifest allowlist: "
            f"extra={sorted(actual - expected)}, missing={sorted(expected - actual)}"
        )
    proto_models: dict[str, Protocol] = {}
    for entry in entries:
        stored = editor_files.read_entry(entry)
        proto_models[entry.key] = editor_files.codec.validate(stored.draft.tree()).protocol
    for pentry in programs:
        item = editor_files.read_program_entry(pentry)
        _verify_program_refs(item.model, pentry.key, entries, proto_models)
    return LibraryBundlePlan(
        source_dir=library_input,
        protocols=entries,
        programs=programs,
        protocol_paths=protocol_paths,
        program_paths=program_paths,
        expected_files=expected,
        manifest_bytes=(library_input / "manifest.json").read_bytes(),
        programs_manifest_bytes=(library_input / "programs_manifest.json").read_bytes(),
    )


def stage_library_input(plan: LibraryBundlePlan, staging_dir: Path) -> tuple[Path, str]:
    """Byte-copy only the plan's allowlisted files into an empty ``staging_dir``.

    Returns ``(staging_dir, "protobench/resources/library")`` for ``pyinstaller``'s
    ``extra_data`` parameter.
    """
    staging_dir = Path(staging_dir)
    if staging_dir.is_symlink() or staging_dir.is_junction():
        raise ValueError(f"staging dir must not be a symlink: {staging_dir}")
    if staging_dir.exists() and (not staging_dir.is_dir() or any(staging_dir.iterdir())):
        raise ValueError(f"staging dir is not empty: {staging_dir}")
    staging_dir.mkdir(parents=True, exist_ok=True)
    for rel in sorted(plan.expected_files):
        src = plan.source_dir / rel
        if src.is_symlink() or not src.is_file():
            raise RuntimeError(f"library input file vanished or is a symlink: {src}")
        shutil.copy2(src, staging_dir / rel)
    return staging_dir, LIBRARY_DEST


def _bundle_internal_dir(bundle_folder: Path, internal_root: Path | None) -> Path:
    if internal_root is not None:
        return internal_root
    candidates = (
        bundle_folder / "_internal",
        bundle_folder / f"{NAME}.app" / "Contents" / "Frameworks",
        bundle_folder / f"{NAME}.app" / "Contents" / "MacOS",
        bundle_folder / "Contents" / "Frameworks",
        bundle_folder / "Contents" / "MacOS",
    )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return bundle_folder / "_internal"


def _check_client_library(lib_dir: Path) -> None:
    if lib_dir.is_symlink():
        raise RuntimeError(f"client bundle library path is a symlink: {lib_dir}")
    if not lib_dir.is_dir():
        return
    found = [path for path in lib_dir.rglob("*") if path.name in LIBRARY_MANIFESTS]
    if found:
        raise RuntimeError(f"client bundle unexpectedly contains library manifest(s): {found}")


def _check_built_file_set(lib_dir: Path, plan: LibraryBundlePlan) -> None:
    if not lib_dir.is_dir() or lib_dir.is_symlink():
        raise RuntimeError(f"extended bundle library directory missing: {lib_dir}")
    actual: set[str] = set()
    for path in lib_dir.rglob("*"):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"unexpected non-file or symlink in built library: {path}")
        actual.add(path.relative_to(lib_dir).as_posix())
    if actual != set(plan.expected_files):
        raise RuntimeError(
            "built extended library file set mismatch: "
            f"extra={sorted(actual - plan.expected_files)}, "
            f"missing={sorted(plan.expected_files - actual)}"
        )


def _check_built_bytes(lib_dir: Path, plan: LibraryBundlePlan) -> None:
    expected_bytes = {
        "manifest.json": plan.manifest_bytes,
        "programs_manifest.json": plan.programs_manifest_bytes,
    }
    for rel in sorted(plan.expected_files):
        built_bytes = (lib_dir / rel).read_bytes()
        source = expected_bytes.get(rel)
        if source is None:
            source = (plan.source_dir / rel).read_bytes()
        if built_bytes != source:
            raise RuntimeError(f"built extended library bytes differ for {rel}")


def _check_built_readers(lib_dir: Path, plan: LibraryBundlePlan) -> None:
    from protobench import lazy
    from protobench.infrastructure.protocol_editor import EditorFiles

    try:
        editor_files = EditorFiles(lazy.load, "0.1.0.0", lib_dir)
        entries = editor_files.entries()
        programs = editor_files.program_entries()
        if {e.relative for e in entries} != set(plan.protocol_paths) or {
            e.relative for e in programs
        } != set(plan.program_paths):
            raise RuntimeError("built extended manifests do not match the validated plan")
        for entry in entries:
            editor_files.read_entry(entry)
        for pentry in programs:
            editor_files.read_program_entry(pentry)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"built extended library failed reader checks: {exc}") from exc


def _check_extended_library(lib_dir: Path, plan: LibraryBundlePlan) -> None:
    _check_built_file_set(lib_dir, plan)
    _check_built_bytes(lib_dir, plan)
    _check_built_readers(lib_dir, plan)


def verify_built_library(
    bundle_folder: Path,
    plan: LibraryBundlePlan | None = None,
    *,
    edition: str,
    internal_root: Path | None = None,
) -> None:
    """Post-build check of the bundled library inside the actual release folder.

    For ``client`` the internal ``protobench/resources/library`` must not contain any
    library manifest; for ``extended`` its files and bytes must match ``plan`` exactly and
    pass the official ``EditorFiles`` readers on the built files. Raises ``RuntimeError``
    on any mismatch.
    """
    if edition not in ("client", "extended"):
        raise ValueError(f"unknown edition: {edition!r}")
    internal = _bundle_internal_dir(Path(bundle_folder), internal_root)
    lib_dir = internal / "protobench" / "resources" / "library"
    if edition == "client":
        _check_client_library(lib_dir)
        return
    if plan is None:
        raise ValueError("plan is required to verify an extended build")
    _check_extended_library(lib_dir, plan)


def is_elf(path: Path) -> bool:
    """True for a regular ELF file (symlinks are not followed)."""
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as handle:
        return handle.read(4) == b"\x7fELF"


def needed_libraries(path: Path) -> list[str]:
    """DT_NEEDED names of an ELF file (``readelf -d``)."""
    done = subprocess.run(
        ["readelf", "-d", "--wide", str(path)], capture_output=True, text=True, check=True
    )
    names: list[str] = []
    for line in done.stdout.splitlines():
        if "(NEEDED)" in line and "[" in line:
            names.append(line.rsplit("[", 1)[1].rstrip("]"))
    return names


def is_loaded_by_name(name: str) -> bool:
    """True for a top-level ``_internal`` file the program loads by name: an extension module
    or a ``CTYPES_LIBRARIES`` library."""
    return name.startswith(CTYPES_LIBRARIES) or any(
        fnmatch.fnmatch(name, pattern) for pattern in EXTENSION_MODULES
    )


def drop_host_libraries(internal: Path) -> list[str]:
    """Remove the top-level ``HOST_LIBRARIES`` of ``internal`` and their ``.hmac`` files in
    subfolders (``fipscheck/libgmp.so.10.hmac``), then the subfolders left empty. Returns the
    removed names, relative to ``internal``."""
    removed: list[str] = []
    for path in sorted(internal.iterdir()):
        if path.name.startswith(HOST_LIBRARIES):
            path.unlink()
            removed.append(path.name)
    for path in sorted(internal.rglob("*.hmac")):
        if path.parent != internal and path.name.startswith(HOST_LIBRARIES):
            path.unlink()
            removed.append(path.relative_to(internal).as_posix())
            for parent in path.parents:
                if parent == internal or any(parent.iterdir()):
                    break
                parent.rmdir()
    return removed


def prune_linux(folder: Path) -> list[str]:
    """Drop ``DROPPED_PLUGINS``, ``HOST_LIBRARIES`` (with their ``.hmac`` files in subfolders,
    and the folders that stay empty) and every top-level ``_internal`` library nothing else
    needs.

    Roots are the program, every ELF file below ``_internal``'s subfolders, the libraries
    named by ``OWN_LIBRARIES``, the top-level extension modules (``EXTENSION_MODULES``) and
    the libraries loaded by name (``CTYPES_LIBRARIES``); a top-level library stays when a
    root needs it, directly or through other kept libraries. Returns the removed names,
    sorted."""
    internal = folder / "_internal"
    removed: list[str] = []
    for rel in DROPPED_PLUGINS:
        plugin = internal / rel
        if plugin.exists():
            plugin.unlink()
            removed.append(rel)
    removed += drop_host_libraries(internal)
    candidates = {
        p.name: p
        for p in internal.iterdir()
        if (p.is_file() or p.is_symlink()) and ".so" in p.name
        and not p.name.startswith(OWN_LIBRARIES) and not is_loaded_by_name(p.name)
    }  # fmt: skip
    roots = [folder / NAME]  # a Linux program has no suffix, whatever OS runs this
    roots += [p for p in internal.iterdir() if p.name.startswith(OWN_LIBRARIES) and is_elf(p)]
    roots += [p for p in internal.iterdir() if is_loaded_by_name(p.name) and is_elf(p)]
    roots += [p for p in internal.rglob("*") if p.parent != internal and is_elf(p)]
    kept: set[str] = set()
    queue = list(roots)
    while queue:
        current = queue.pop()
        for name in needed_libraries(current.resolve()):
            if name in candidates and name not in kept:
                kept.add(name)
                queue.append(candidates[name])
    for name, path in sorted(candidates.items()):
        if name not in kept:
            path.unlink()
            removed.append(name)
    return sorted(removed)


def run_ldd(plugin: Path, dirs: Sequence[Path]) -> str:
    """Output of ``ldd`` on ``plugin`` with ``LD_LIBRARY_PATH`` set to ``dirs`` only."""
    env = dict(os.environ, LD_LIBRARY_PATH=os.pathsep.join(str(d) for d in dirs))
    done = subprocess.run(
        ["ldd", str(plugin)], capture_output=True, text=True, env=env, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(f"ldd {plugin.name} failed (exit {done.returncode}): {done.stderr}")
    return done.stdout


def missing_libraries(ldd_output: str) -> list[str]:
    """Names ``ldd`` could not find (the ``=> not found`` lines)."""
    return [
        line.split("=>")[0].strip()
        for line in ldd_output.splitlines()
        if line.rstrip().endswith("=> not found")
    ]


def library_dirs(folder: Path) -> list[Path]:
    """``_internal`` and every folder below it that holds a shared library."""
    internal = folder / "_internal"
    below = [
        d
        for d in sorted(internal.rglob("*"))
        if d.is_dir() and any(".so" in f.name for f in d.iterdir() if f.is_file())
    ]
    return [internal, *below]


def is_host_library(name: str) -> bool:
    """True for a library the program may take from the computer it runs on: what PyInstaller
    itself leaves to the system (glibc, libGL, libxcb.so.1, the Wayland libraries and so on),
    glibc's loader (``GLIBC_LOADERS``) and ``HOST_LIBRARIES``."""
    exclude_list = importlib.import_module("PyInstaller.depend.dylib").exclude_list
    return name.startswith((*HOST_LIBRARIES, *GLIBC_LOADERS)) or bool(
        exclude_list.check_library(name)
    )


def ldd_paths(ldd_output: str) -> dict[str, str | None]:
    """Library name to the path ``ldd`` resolved it to (``None``: ``not found``)."""
    paths: dict[str, str | None] = {}
    for line in ldd_output.splitlines():
        if "=>" in line:
            name, _, rest = line.partition("=>")
            found = rest.strip().rsplit(" (", 1)[0].strip()
            paths[name.strip()] = None if found == "not found" else found
        elif line.strip().startswith("/"):  # the dynamic loader: no "=>"
            path = line.strip().rsplit(" (", 1)[0]
            paths[Path(path).name] = path
    return paths


def host_libraries_needed(
    folder: Path,
    plugin: Path,
    ldd_output: str,
    needed: Callable[[Path], list[str]] | None = None,
    allowed: Callable[[str], bool] | None = None,
) -> list[str]:
    """Libraries that a library inside ``folder`` needs, that ``ldd_output`` (of ``plugin``)
    resolves outside ``folder`` and that ``allowed`` does not accept; one text per library.
    The defaults are ``needed_libraries`` and ``is_host_library``.

    The walk starts at ``plugin`` and follows the needed libraries (``needed``: DT_NEEDED names
    of a file) that resolve inside the folder. A library outside the folder is not followed:
    what only an allowed host library needs is the host's concern."""
    needed = needed or needed_libraries
    allowed = allowed or is_host_library
    root = folder.resolve()
    paths = ldd_paths(ldd_output)
    problems: dict[str, str] = {}
    seen = {plugin.resolve()}
    queue = [plugin]
    while queue:
        current = queue.pop()
        for name in needed(current.resolve()):
            found = paths.get(name)
            if found is None:  # not found (reported on its own) or not listed
                continue
            real = Path(found).resolve()
            if real.is_relative_to(root):
                if real not in seen:
                    seen.add(real)
                    queue.append(real)
            elif not allowed(name):
                problems.setdefault(name, f"{name} ({found}) needed by {current.name}")
    return sorted(problems.values())


def check_platform_plugin(folder: Path) -> None:
    """Fail when a Qt platform plugin (the xcb plugin, and the Wayland plugins that the build
    has) needs a library found neither in the folder nor on the system (``ldd`` with the
    folder's library folders as ``LD_LIBRARY_PATH``), or when a library inside the folder
    needs one from the build computer that is not an allowed host library
    (``host_libraries_needed``): the prune must not have removed it, and a bundled library
    must not need a missing one."""
    platforms = folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms"
    xcb = platforms / "libqxcb.so"
    if not xcb.is_file():
        raise RuntimeError(f"the platform plugin is not in the build: {xcb}")
    dirs = library_dirs(folder)
    for plugin in (xcb, *sorted(platforms.glob("libqwayland*.so"))):
        output = run_ldd(plugin, dirs)
        missing = missing_libraries(output)
        if missing:
            raise RuntimeError(
                f"{plugin.name} needs libraries that are not found: {' '.join(missing)}"
            )
        outside = host_libraries_needed(folder, plugin, output)
        if outside:
            raise RuntimeError(
                f"{plugin.name}: libraries of the build computer that a library of the folder"
                f" needs (the folder lacks them, and they are not allowed host libraries):"
                f" {'; '.join(outside)}"
            )


def pyz_names(pyz: Path) -> set[str]:
    """Module names in a PyInstaller ``PYZ`` archive file."""
    readers = importlib.import_module("PyInstaller.archive.readers")  # PyInstaller has no stubs
    return {str(name) for name in readers.ZlibArchiveReader(str(pyz), 0).toc}


def pyz_module_names(program: Path) -> set[str]:
    """Module names in the PYZ archive packed into the built program."""
    readers = importlib.import_module("PyInstaller.archive.readers")
    archive = readers.CArchiveReader(str(program))
    entry = next((name for name in archive.toc if str(name).endswith(".pyz")), None)
    if entry is None:
        return set()
    with tempfile.TemporaryDirectory(prefix="protobench-pyz-") as scratch:
        pyz = Path(scratch) / "PYZ.pyz"
        pyz.write_bytes(archive.extract(entry))
        return pyz_names(pyz)


def bundled_modules(folder: Path) -> set[str]:
    """Module names in the built program, dotted: the PYZ archive with every parent package
    of its names, and the folders, extension modules and ``.py`` files under ``_internal``."""
    names: set[str] = set()
    for name in pyz_module_names(folder / exe_name()):
        parts = name.split(".")
        names.update(".".join(parts[: i + 1]) for i in range(len(parts)))
    internal = folder / "_internal"
    for path in internal.rglob("*"):
        if path.is_dir() or path.suffix in (".so", ".pyd", ".py"):
            *parents, last = path.relative_to(internal).parts
            names.add(".".join([*parents, last.split(".")[0]]))
    return names


def lazy_problems(
    modules: Sequence[str],
    hidden: Sequence[str],
    elsewhere: Sequence[str],
    bundled: set[str],
) -> tuple[list[str], list[str]]:
    """Problems of the lazy modules (``protobench.lazy``) in a build, and a note per name.

    The application finds these modules by name at run time, so PyInstaller carries one only
    as a hidden import. Each lazy module must be named in ``NOT_SHIPPED_YET``, be the root of
    a hidden import of this build (``hidden``) or belong to another platform's build only
    (``elsewhere``); each hidden import of this build must be in the program."""
    problems: list[str] = []
    notes: list[str] = []
    roots = {name.split(".")[0] for name in hidden}
    other = {name.split(".")[0] for name in elsewhere} - roots
    for name in modules:
        if name in NOT_SHIPPED_YET:
            notes.append(f"{name}: a later milestone, not in the build yet")
        elif name in other:
            notes.append(f"{name}: not used on this platform")
        elif name not in roots:
            problems.append(f"{name}: a lazy module without a hidden import")
    for name in hidden:
        if name in bundled:
            notes.append(f"{name}: in the program")
        else:
            problems.append(f"{name}: MISSING from the program")
    return problems, notes


def check_lazy_modules(folder: Path) -> list[str]:
    """Check the program carries every lazy module it needs; return one note per module."""
    sys.path[:0] = [str(path) for path in workspace.source_roots(ROOT)]
    from protobench.lazy import LAZY_MODULES
    from protobench_ui.lazy import LAZY_MODULES as UI_LAZY_MODULES

    hidden = hidden_imports(sys.platform)
    everywhere = (*HIDDEN_IMPORTS, *HIDDEN_IMPORTS_NOT_LINUX)
    required = tuple(dict.fromkeys((*LAZY_MODULES, *UI_LAZY_MODULES)))
    problems, notes = lazy_problems(required, hidden, everywhere, bundled_modules(folder))
    if problems:
        raise RuntimeError(
            f"lazy modules: {'; '.join(problems)} (the PyInstaller hidden imports must name"
            f" them); {'; '.join(notes)}"
        )
    return notes


def check_build(folder: Path) -> list[str]:
    """Checks of the built folder before it is started (Windows and Linux; on macOS the
    program sits inside the ``.app``): lazy modules, Windows versions and Linux platform plugin."""
    if sys.platform == "darwin":
        return ["build checks skipped on macOS"]
    notes = check_lazy_modules(folder)
    if sys.platform == "win32":
        from buildtools.licences_check import verify_windows_folder

        check_windows_version(folder / exe_name())
        verify_windows_folder(folder)
    if sys.platform.startswith("linux"):
        check_platform_plugin(folder)
        notes.append("libqxcb.so: every library found")
    return notes


def check_start(command: list[str], env_extra: dict[str, str] | None = None) -> str:
    """Run ``command --check-start``; return its CHECK-START line or raise."""
    env = dict(os.environ, **(env_extra or {}))
    if sys.platform.startswith("linux"):
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        done = subprocess.run(
            [*command, "--check-start"],
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"--check-start timed out after {exc.timeout} seconds; the startup stage did not exit"
        ) from exc
    line = next((ln for ln in done.stdout.splitlines() if ln.startswith(CHECK_OK)), "")
    if done.returncode != 0 or not line:
        raise RuntimeError(
            f"--check-start failed (exit {done.returncode}):"
            f" {done.stdout[-2000:]} {done.stderr[-2000:]}"
        )
    return line


def appimagetool() -> Path:
    """appimagetool from PATH when its SHA-256 is the pin of this architecture, otherwise the
    pinned download from the tools cache (fetched once into it)."""
    arch = _pinned_arch(APPIMAGETOOL_SHA256)
    found = shutil.which("appimagetool")
    if found:
        if _sha256(Path(found)) == APPIMAGETOOL_SHA256[arch]:
            return Path(found)
        print(f"{found}: not the pinned appimagetool {APPIMAGETOOL_VERSION}, using the pinned one")
    return _download(
        APPIMAGETOOL_URL.format(arch=arch),
        TOOLS / f"appimagetool-{arch}.AppImage",
        APPIMAGETOOL_SHA256[arch],
    )


def _pinned_arch(hashes: dict[str, str]) -> str:
    """This machine's architecture; refused when no hash is pinned for it."""
    arch = platform.machine()
    if arch not in hashes:
        raise RuntimeError(
            f"no pinned download for architecture {arch} (pinned: {', '.join(sorted(hashes))})"
        )
    return arch


def _download(url: str, target: Path, sha256: str) -> Path:
    """Fetch ``url`` into ``target`` (made executable) unless it is already there with the
    SHA-256 ``sha256``. A cached file with another hash (the old unpinned download) is
    deleted and fetched again; a download with another hash is deleted and refused."""
    if target.exists() and _sha256(target) != sha256:
        print(f"{target.name}: not the pinned release, fetching it again")
        target.unlink()
    if not target.exists():
        TOOLS.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        partial = target.with_name(target.name + ".part")
        with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URL
            partial.write_bytes(response.read())
        found = _sha256(partial)
        if found != sha256:
            partial.unlink()
            raise RuntimeError(f"{url}: SHA-256 {found} differs from the pinned {sha256}")
        partial.replace(target)
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return target


def _sha256(path: Path) -> str:
    """SHA-256 of a file, as lower-case hex."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def appimage_runtime() -> Path:
    """The AppImage type2 runtime from the tools cache, downloaded once into it (otherwise
    appimagetool downloads it on every build)."""
    arch = _pinned_arch(RUNTIME_SHA256)
    return _download(RUNTIME_URL.format(arch=arch), TOOLS / f"runtime-{arch}", RUNTIME_SHA256[arch])


def _runtime_checkout() -> Path:
    """A bare cache of the runtime's repository in the tools cache with the pinned commit in it
    (the tag ``RUNTIME_VERSION`` is fetched unless the commit is there already). The tag must
    point to ``RUNTIME_COMMIT``, otherwise it is refused."""
    repo = TOOLS / "type2-runtime.git"
    git = ["git", "-C", str(repo)]
    if not repo.is_dir():
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "--bare", "--quiet", str(repo)], check=True)
    have = subprocess.run(
        [*git, "cat-file", "-e", f"{RUNTIME_COMMIT}^{{commit}}"], capture_output=True, check=False
    )
    if have.returncode != 0:
        print(f"fetching {RUNTIME_GIT_URL} tag {RUNTIME_VERSION}")
        subprocess.run(
            [*git, "fetch", "--quiet", "--depth", "1", RUNTIME_GIT_URL, "tag", RUNTIME_VERSION],
            check=True,
        )
        fetched = subprocess.run(
            [*git, "rev-parse", "FETCH_HEAD^{commit}"], capture_output=True, text=True, check=True
        ).stdout.strip()
        if fetched != RUNTIME_COMMIT:
            raise RuntimeError(
                f"{RUNTIME_GIT_URL}: tag {RUNTIME_VERSION} is commit {fetched}, not the pinned"
                f" {RUNTIME_COMMIT}"
            )
    return repo


def _sources_readme(target: Target) -> str:
    """The README of the source bundle: what is in it and how to rebuild the runtime."""
    return f"""Sources of the AppImage runtime in {NAME} {target.version}
=============================================================

The AppImage of {NAME} {target.version} starts with the AppImage type2 runtime {RUNTIME_VERSION}.
The runtime is one static program that contains libfuse {LIBFUSE_VERSION} (LGPL-2.1, modified by
patches/libfuse/mount.c.diff), squashfuse {SQUASHFUSE_VERSION} and other libraries. This file is the
source offered with it. The licences and the written offer are in appimage-runtime.txt
(the licence list of {NAME}).

Files
-----
type2-runtime-{RUNTIME_VERSION}.tar.gz
    git archive of https://github.com/AppImage/type2-runtime at commit {RUNTIME_COMMIT}
    (tag {RUNTIME_VERSION}): runtime.c, Makefile, build scripts, patches/libfuse/mount.c.diff,
    BUILD.md, LICENSE
fuse-{LIBFUSE_VERSION}.tar.xz
    libfuse {LIBFUSE_VERSION}, SHA-256 {LIBFUSE_SHA256}
squashfuse-{SQUASHFUSE_VERSION}.tar.gz
    squashfuse {SQUASHFUSE_VERSION}, SHA-256 {SQUASHFUSE_SHA256}

Build the runtime
-----------------
Unpack type2-runtime-{RUNTIME_VERSION}.tar.gz and follow its BUILD.md. With Docker:

    ARCH=x86_64 scripts/docker/build-with-docker.sh

or build in a chroot with the script named in BUILD.md. The build downloads libfuse and
squashfuse itself (scripts/common/install-dependencies.sh); the two archives here are the
same files. The musl, zstd, zlib and mimalloc sources come from the Alpine Linux packages named
in scripts/docker/Dockerfile.

Use a modified runtime
----------------------
    appimagetool --runtime-file <your runtime> <AppDir> <new.AppImage>

repacks an AppImage with a runtime of your own. ./{NAME}-<version>.AppImage --appimage-extract
unpacks the payload (the AppDir) of an AppImage to squashfs-root/.
"""


def runtime_sources(target: Target, *, release_root: Path | None = None) -> Path:
    """Write ``<NAME>-<version>-appimage-runtime-<runtime version>-sources.tar.xz`` into the
    release folder (or ``release_root``): the source of the runtime inside every AppImage
    (LGPL-2.1 libfuse, ``appimage-runtime`` in the licence record). The runtime repository at
    the pinned commit, libfuse and squashfuse (downloads checked against their pins) and a
    README with the build command. Returns the file."""
    repo = _runtime_checkout()
    libfuse = _download(LIBFUSE_URL, TOOLS / f"fuse-{LIBFUSE_VERSION}.tar.xz", LIBFUSE_SHA256)
    squashfuse = _download(
        SQUASHFUSE_URL, TOOLS / f"squashfuse-{SQUASHFUSE_VERSION}.tar.gz", SQUASHFUSE_SHA256
    )
    out_root = RELEASE if release_root is None else release_root
    base = f"{NAME}-{target.version}-appimage-runtime-{RUNTIME_VERSION}-sources{target.suffix}"
    out_root.mkdir(parents=True, exist_ok=True)
    output = out_root / f"{base}.tar.xz"
    output.unlink(missing_ok=True)
    runtime = TOOLS / f"type2-runtime-{RUNTIME_VERSION}.tar.gz"
    subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar.gz", f"--output={runtime}",
         f"--prefix=type2-runtime-{RUNTIME_VERSION}/", RUNTIME_COMMIT],
        check=True,
    )  # fmt: skip
    readme = _sources_readme(target).encode("utf-8")

    def plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mtime = 0
        info.mode = 0o644
        return info

    with tarfile.open(output, "w:xz") as bundle:
        info = tarfile.TarInfo(f"{base}/README")
        info.size = len(readme)
        bundle.addfile(plain(info), io.BytesIO(readme))
        for path in (runtime, libfuse, squashfuse):
            bundle.add(path, f"{base}/{path.name}", filter=plain)
    runtime.unlink()
    return output


def write_icon(path: Path) -> None:
    """Copy the approved 256 px AppImage icon without rendering a substitute."""
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ICONS / "linux" / "appimage" / "protobench.png", path)


def install_appimage_icons(appdir: Path) -> None:
    """Install the AppImage root icon, .DirIcon and the complete hicolor theme."""
    write_icon(appdir / "protobench.png")
    shutil.copy2(ICONS / "linux" / "appimage" / ".DirIcon", appdir / ".DirIcon")
    shutil.copytree(
        ICONS / "linux" / "hicolor",
        appdir / "usr" / "share" / "icons" / "hicolor",
        dirs_exist_ok=True,
    )


@contextlib.contextmanager
def appimage_scratch() -> Generator[Path, None, None]:
    """A fresh folder under ``build/`` for ``TMPDIR`` of a run with
    ``APPIMAGE_EXTRACT_AND_RUN=1``: the runtime leaves ``appimage_extracted_<hash>``
    (160 MiB) there for good; the folder is removed afterwards, also on failure."""
    scratch = BUILD / "appimage-check-tmp"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir(parents=True)
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def appimage(
    folder: Path,
    target: Target,
    *,
    release_root: Path | None = None,
    work_root: Path | None = None,
) -> Path:
    """Pack the release folder as ``<folder>.AppImage`` (into ``release_root`` if given),
    staging in ``work_root/AppDir`` when ``work_root`` is given and ``WORK/AppDir`` otherwise."""
    appdir = (WORK if work_root is None else work_root) / "AppDir"
    if appdir.exists():
        shutil.rmtree(appdir)
    shutil.copytree(folder, appdir / "usr" / "lib" / NAME, symlinks=True)
    (appdir / "AppRun").write_text(
        '#!/bin/sh\nHERE="$(dirname "$(readlink -f "$0")")"\n'
        f'exec "$HERE/usr/lib/{NAME}/{NAME}" "$@"\n',
        "utf-8",
    )
    (appdir / "AppRun").chmod(0o755)
    (appdir / "protobench.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName={NAME}\nExec={NAME}\n"
        "Icon=protobench\nCategories=Development;\nTerminal=false\n",
        "utf-8",
    )
    install_appimage_icons(appdir)
    out_root = RELEASE if release_root is None else release_root
    out_root.mkdir(parents=True, exist_ok=True)
    output = out_root / f"{target.folder}.AppImage"
    output.unlink(missing_ok=True)
    command = [str(appimagetool()), "--runtime-file", str(appimage_runtime())]
    with appimage_scratch() as scratch:  # appimagetool is an AppImage: it extracts itself
        env = dict(
            os.environ, APPIMAGE_EXTRACT_AND_RUN="1", ARCH=platform.machine(), TMPDIR=str(scratch)
        )
        subprocess.run([*command, str(appdir), str(output)], env=env, check=True)
    return output


def zip_folder(folder: Path) -> Path:
    """Pack the release folder as ``<folder>.zip`` (Windows, macOS)."""
    return Path(shutil.make_archive(str(folder), "zip", folder.parent, folder.name))


def report(folder: Path, packages: list[Path]) -> None:
    """Post-deploy report: top of the release folder, sizes."""
    total = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    print(f"\nrelease folder {folder} ({total / 1048576:.1f} MiB)")
    for entry in sorted(folder.iterdir()):
        size = (
            sum(p.stat().st_size for p in entry.rglob("*") if p.is_file())
            if entry.is_dir()
            else entry.stat().st_size
        )
        print(f"  {entry.name}{'/' if entry.is_dir() else ''}  {size / 1048576:.1f} MiB")
    for package in packages:
        print(f"package {package.name} ({package.stat().st_size / 1048576:.1f} MiB)")
