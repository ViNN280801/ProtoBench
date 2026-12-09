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
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
WORK = BUILD / "pyinstaller"
RELEASE = BUILD / "release"
TOOLS = BUILD / "tools"
NAME = "ProtoBench"
RESOURCES = ROOT / "src" / "protobench" / "resources"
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
CHECK_OK = "CHECK-START OK"
#: Libraries the program imports through ``protobench.lazy`` (``importlib``), which PyInstaller
#: does not see: device discovery on every OS, plus USB and HID outside Linux.
HIDDEN_IMPORTS = ("serial.tools.list_ports", "psutil")
HIDDEN_IMPORTS_NOT_LINUX = ("usb", "usb.backend.libusb1", "hid", "libusb_package")
NOT_SHIPPED_YET = ("pyqtgraph", "numpy", "yaml")
"""Lazy modules of later milestones: not dependencies yet, so no build carries them."""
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
)  # fmt: skip
"""Top-level ``_internal`` libraries never shipped on Linux (name prefixes): the host's copy
is used. Everything they alone needed is dropped by the reachability walk."""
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

    @property
    def folder(self) -> str:
        """Release folder name (product spec 14.4)."""
        return (
            f"{NAME}-{self.version}-pyinstaller-{self.builder_version}"
            f"-python{self.python}-{self.os_name}-{self.arch}"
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
    if platform.startswith("linux"):
        return HIDDEN_IMPORTS
    return (*HIDDEN_IMPORTS, *HIDDEN_IMPORTS_NOT_LINUX)


def pyinstaller(target: Target) -> Path:
    """Build the one-folder program; return the release folder."""
    WORK.mkdir(parents=True, exist_ok=True)
    entry = WORK / "protobench_entry.py"
    entry.write_text("import sys\nfrom protobench.app import main\n\nsys.exit(main())\n", "utf-8")
    sep = ";" if sys.platform == "win32" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--name", NAME, "--contents-directory", "_internal",
        "--distpath", str(WORK / "dist"), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
        "--add-data", f"{RESOURCES}{sep}protobench/resources",
        "--copy-metadata", "protobench",
        *(f"--exclude-module={m}" for m in EXCLUDES),
        *(f"--hidden-import={m}" for m in hidden_imports(sys.platform)),
    ]  # fmt: skip
    if sys.platform in ("win32", "darwin"):
        cmd.append("--windowed")
    cmd.append(str(entry))
    subprocess.run(cmd, cwd=ROOT, check=True)
    folder = RELEASE / target.folder
    if folder.exists():
        shutil.rmtree(folder)
    RELEASE.mkdir(parents=True, exist_ok=True)
    built = WORK / "dist" / (f"{NAME}.app" if sys.platform == "darwin" else NAME)
    shutil.copytree(
        built, folder / built.name if sys.platform == "darwin" else folder, symlinks=True
    )
    if sys.platform.startswith("linux"):
        dropped = prune_linux(folder)
        print(f"pruned {len(dropped)} files: {' '.join(dropped)}")
    return folder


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


def prune_linux(folder: Path) -> list[str]:
    """Drop ``DROPPED_PLUGINS``, ``HOST_LIBRARIES`` and every top-level ``_internal`` library
    nothing else needs.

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
    for path in sorted(internal.iterdir()):
        if path.name.startswith(HOST_LIBRARIES):
            path.unlink()
            removed.append(path.name)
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


def check_platform_plugin(folder: Path) -> None:
    """Fail when the xcb platform plugin needs a library found neither in the folder nor on
    the system (``ldd`` with the folder's library folders as ``LD_LIBRARY_PATH``): the prune
    must not have removed it, and a bundled library must not need a missing one."""
    plugin = folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms" / "libqxcb.so"
    if not plugin.is_file():
        raise RuntimeError(f"the platform plugin is not in the build: {plugin}")
    missing = missing_libraries(run_ldd(plugin, library_dirs(folder)))
    if missing:
        raise RuntimeError(f"{plugin.name} needs libraries that are not found: {' '.join(missing)}")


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
    as a hidden import. Each lazy module must be a later milestone's (``NOT_SHIPPED_YET``),
    the root of a hidden import of this build (``hidden``) or of another platform's build
    only (``elsewhere``); each hidden import of this build must be in the program."""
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
    sys.path.insert(0, str(ROOT / "src"))
    from protobench.lazy import LAZY_MODULES

    hidden = hidden_imports(sys.platform)
    everywhere = (*HIDDEN_IMPORTS, *HIDDEN_IMPORTS_NOT_LINUX)
    problems, notes = lazy_problems(LAZY_MODULES, hidden, everywhere, bundled_modules(folder))
    if problems:
        raise RuntimeError(
            f"lazy modules: {'; '.join(problems)} (the PyInstaller hidden imports must name"
            f" them); {'; '.join(notes)}"
        )
    return notes


def check_build(folder: Path) -> list[str]:
    """Checks of the built folder before it is started (Windows and Linux; on macOS the
    program sits inside the ``.app``): the lazy modules, and on Linux the platform plugin."""
    if sys.platform == "darwin":
        return ["build checks skipped on macOS"]
    notes = check_lazy_modules(folder)
    if sys.platform.startswith("linux"):
        check_platform_plugin(folder)
        notes.append("libqxcb.so: every library found")
    return notes


def check_start(command: list[str], env_extra: dict[str, str] | None = None) -> str:
    """Run ``command --check-start``; return its CHECK-START line or raise."""
    env = dict(os.environ, **(env_extra or {}))
    if sys.platform.startswith("linux"):
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
    done = subprocess.run(
        [*command, "--check-start"],
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
        check=False,
    )
    line = next((ln for ln in done.stdout.splitlines() if ln.startswith(CHECK_OK)), "")
    if done.returncode != 0 or not line:
        raise RuntimeError(
            f"--check-start failed (exit {done.returncode}):"
            f" {done.stdout[-2000:]} {done.stderr[-2000:]}"
        )
    return line


def appimagetool() -> Path:
    """appimagetool from PATH, the tools cache, or downloaded once into it."""
    found = shutil.which("appimagetool")
    if found:
        return Path(found)
    arch = _pinned_arch(APPIMAGETOOL_SHA256)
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


def write_icon(path: Path) -> None:
    """The AppImage icon: the program icon (a neutral placeholder until it is approved)."""
    sys.path.insert(0, str(ROOT / "src"))
    from PySide6.QtCore import QByteArray, QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    from protobench.presentation.icons import PLACEHOLDER_24

    app = QGuiApplication.instance() or QGuiApplication(["package"])
    svg = (
        (RESOURCES / "icons" / "app.svg").read_text("utf-8")
        if (RESOURCES / "icons" / "app.svg").exists()
        else PLACEHOLDER_24
    )
    image = QImage(256, 256, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    QSvgRenderer(QByteArray(svg.replace("currentColor", "#262a86").encode())).render(
        painter, QRectF(0, 0, 256, 256)
    )
    painter.end()
    image.save(str(path))
    del app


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


def appimage(folder: Path, target: Target) -> Path:
    """Pack the release folder as ``<folder>.AppImage``."""
    appdir = WORK / "AppDir"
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
    write_icon(appdir / "protobench.png")
    output = RELEASE / f"{target.folder}.AppImage"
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
