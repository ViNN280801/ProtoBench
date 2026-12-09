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

import os
import platform
import shutil
import stat
import subprocess
import sys
import urllib.request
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
APPIMAGETOOL_URL = "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-{arch}.AppImage"
#: Never in the build: test and development packages.
EXCLUDES = ("tkinter", "pytest", "hypothesis", "mutmut", "_pytest", "pytestqt", "xdist", "coverage")
RUNTIME_URL = (
    "https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-{arch}"
)
CHECK_OK = "CHECK-START OK"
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


def prune_linux(folder: Path) -> list[str]:
    """Drop ``DROPPED_PLUGINS``, ``HOST_LIBRARIES`` and every top-level ``_internal`` library
    nothing else needs.

    Roots are the program, every ELF file below ``_internal``'s subfolders and the libraries
    named by ``OWN_LIBRARIES``; a top-level library stays when a root needs it, directly or
    through other kept libraries. Returns the removed names, sorted."""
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
        and not p.name.startswith(OWN_LIBRARIES)
    }  # fmt: skip
    roots = [folder / exe_name()]
    roots += [p for p in internal.iterdir() if p.name.startswith(OWN_LIBRARIES) and is_elf(p)]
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
    arch = platform.machine()
    return _download(APPIMAGETOOL_URL.format(arch=arch), TOOLS / f"appimagetool-{arch}.AppImage")


def _download(url: str, target: Path) -> Path:
    """Fetch ``url`` into ``target`` (made executable) unless it is already there."""
    if not target.exists():
        TOOLS.mkdir(parents=True, exist_ok=True)
        print(f"downloading {url}")
        partial = target.with_name(target.name + ".part")
        with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - fixed https URL
            partial.write_bytes(response.read())
        partial.replace(target)
        target.chmod(target.stat().st_mode | stat.S_IXUSR)
    return target


def appimage_runtime() -> Path:
    """The AppImage type2 runtime from the tools cache, downloaded once into it (otherwise
    appimagetool downloads it on every build)."""
    arch = platform.machine()
    return _download(RUNTIME_URL.format(arch=arch), TOOLS / f"runtime-{arch}")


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
    env = dict(os.environ, APPIMAGE_EXTRACT_AND_RUN="1", ARCH=platform.machine())
    command = [str(appimagetool()), "--runtime-file", str(appimage_runtime())]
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
