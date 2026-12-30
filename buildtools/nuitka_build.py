"""Default Nuitka onefile builder.

This module builds
Nuitka ``--onefile`` with its own build work root (``build/nuitka``) and its own release root
(``build/release-nuitka``) separate from PyInstaller folders and AppImage staging.

Hidden imports come from ``package.hidden_imports`` (the same source of truth as PyInstaller).
Data files are collected at build time via PyInstaller's hooks and translated to Nuitka flags,
except native ``libusb_package`` shared libraries: Nuitka's built-in ``dlls`` package config
already bundles ``libusb-1.0.so`` as a DLL, and passing it again via ``--include-data-files``
is a fatal data-vs-DLL collision in Nuitka. PyInstaller and Nuitka are build-time tools only;
nothing under ``src/`` imports them.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import cast

from buildtools import frozen_serial_smoke, package, windows_inventory, workspace

ROOT = package.ROOT
WORK = package.BUILD / "nuitka"
RELEASE = package.BUILD / "release-nuitka"
BUILDER = "nuitka"
DEFAULT_JOBS = 4
BUILD_TIMEOUT_S = 2700
PATCHELF_BIN_DIR = Path("/opt/patchelf-0.19.1/bin")
RESOURCES_DEST = "protobench/resources"
QT_PLUGIN_PLATFORM_REL = PurePosixPath("PySide6/qt-plugins/platforms/libqxcb.so")

NOFOLLOW_IMPORTS = (
    "tests",
    "*.tests",
    "pytest",
    "_pytest",
    "pytestqt",
    "hypothesis",
    "mutmut",
    # --include-package=numpy also finds NumPy's optional plugin for the type checker.
    "numpy.typing.mypy_plugin",
    "mypy",
    "pyqtgraph.examples",
    "pyqtgraph.opengl",
)
SCHEMA_FILES = (
    "aliases-v1.json",
    "device-v1.json",
    "experiment-v1.json",
    "profile-v1.json",
    "protocol-v1.json",
)


def nuitka_version() -> str:
    """Installed Nuitka distribution version."""
    return metadata.version("nuitka")


def ensure_available() -> str:
    """Refuse cleanly when Nuitka is not importable; return its version. Never falls back."""
    if importlib.util.find_spec("nuitka") is None:
        raise ValueError(
            "nuitka is not installed in this Python environment (install the 'standalone' extra)"
        )
    try:
        return nuitka_version()
    except metadata.PackageNotFoundError as exc:
        raise ValueError("nuitka is importable but its distribution metadata is missing") from exc


def folder_name(target: package.Target, builder_version: str | None = None) -> str:
    """Release folder name ``ProtoBench-<ver>-nuitka-<nv>-python<py>-<os>-<arch>[suffix]``."""
    nv = nuitka_version() if builder_version is None else builder_version
    return (
        f"{package.NAME}-{target.version}-nuitka-{nv}"
        f"-python{target.python}-{target.os_name}-{target.arch}{target.suffix}"
    )


def built_binary(work: Path) -> Path:
    """Path of the onefile executable produced inside isolated ``work``."""
    return Path(work) / "dist" / package.exe_name()


def module_arguments(platform: str | None = None) -> list[str]:
    """Nuitka ``--include-module`` / ``--include-package`` flags from package hidden imports."""
    plat = sys.platform if platform is None else platform
    hidden = package.hidden_imports(plat)
    roots = sorted({name.split(".")[0] for name in hidden if name.split(".")[0] != "pyqtgraph"})
    args = [f"--include-package={root}" for root in roots]
    args.extend(f"--include-module={name}" for name in hidden)
    return args


def _pyinstaller_hook(name: str) -> Callable[[str], list[tuple[str, str]]]:
    module = importlib.import_module("PyInstaller.utils.hooks")
    return cast(Callable[[str], list[tuple[str, str]]], getattr(module, name))


def _collected_file_flags(extra_data: Sequence[tuple[Path, str]]) -> list[str]:
    """Non-code package data files translated to ``--include-data-files`` (no shared libs)."""
    collect_data_files = _pyinstaller_hook("collect_data_files")
    pairs: set[tuple[str, str]] = set()
    for pkg_name in ("pyqtgraph", "libusb_package"):
        for source, dest_dir in collect_data_files(pkg_name):
            pure_dest = PurePosixPath(Path(dest_dir).as_posix()) / Path(source).name
            if pure_dest.suffix in (".so", ".pyd", ".dll") or ".so." in pure_dest.name:
                continue
            pairs.add((str(Path(source).resolve()), pure_dest.as_posix()))
    flags = [
        f"--include-data-files={src}={dest}" for src, dest in sorted(pairs, key=lambda p: p[1])
    ]
    for src_dir, dest_name in extra_data:
        flags.append(f"--include-data-dir={Path(src_dir)}={PurePosixPath(dest_name)}")
    return flags


def data_arguments(extra_data: Sequence[tuple[Path, str]] = ()) -> list[str]:
    """``--include-data-dir`` and ``--include-data-files`` flags for Nuitka."""
    args = [f"--include-data-dir={package.RESOURCES}={RESOURCES_DEST}"]
    args.extend(_collected_file_flags(extra_data))
    return args


def nuitka_cmd(
    entry: Path,
    *,
    work: Path,
    extra_data: Sequence[tuple[Path, str]] = (),
    jobs: int = DEFAULT_JOBS,
    platform: str | None = None,
) -> list[str]:
    """Pure Nuitka onefile command list; never downloads build tools and isolates outputs."""
    if jobs < 1:
        raise ValueError(f"nuitka jobs must be a positive integer, got {jobs}")
    plat = sys.platform if platform is None else platform
    work_dir = Path(work)
    windows_flags = []
    if plat == "win32":
        version = metadata.version("protobench")
        windows_flags = [
            "--windows-console-mode=attach",
            # PDF export uses QtGui.QPdfWriter. There is no PDF image reader in the app.
            "--noinclude-dlls=PySide6/qt-plugins/imageformats/qpdf.dll",
            f"--user-plugin={Path(__file__).with_name('nuitka_entry_plugin.py')}",
            f"--windows-icon-from-ico={package.icon_options(plat)[1]}",
            f"--product-name={package.NAME}",
            f"--file-version={version}",
            f"--product-version={version}",
        ]
    return [
        sys.executable,
        "-m",
        "nuitka",
        "--onefile",
        "--onefile-no-compression",
        "--disable-ccache",
        f"--jobs={jobs}",
        "--remove-output",
        "--enable-plugin=pyside6",
        "--noinclude-qt-plugins=platformthemes",
        "--include-distribution-metadata=protobench",
        f"--output-dir={work_dir / 'dist'}",
        f"--output-filename={package.exe_name()}",
        *windows_flags,
        *(f"--nofollow-import-to={mod}" for mod in NOFOLLOW_IMPORTS),
        *module_arguments(plat),
        *data_arguments(extra_data),
        str(Path(entry)),
    ]


_ENTRY_ANCHOR_MAIN = "    from protobench.app import main\n"
_ENTRY_ANCHOR_IF = 'if __name__ == "__main__":'

_QT_ACTION_KEEPALIVE_HELPER = """def _install_qt_action_keepalive():
    # PySide6 C++ addAction(text, slot) convenience overloads bypass Nuitka's
    # SignalInstance.connect wrapper and over-release im_func on QAction teardown.
    # Balance that with Nuitka's official __nuitka_keep_alive__ ref on compiled methods.
    from PySide6.QtWidgets import QMenu, QMenuBar, QToolBar

    def keep_args(args):
        for arg in args:
            im_func = getattr(arg, "im_func", None)
            keep = getattr(im_func, "__nuitka_keep_alive__", None)
            if keep is not None:
                keep()

    def wrap(orig):
        def add(self, *args):
            keep_args(args)
            return orig(self, *args)
        return add

    for cls in (QMenu, QMenuBar, QToolBar):
        cls.addAction = wrap(cls.addAction)
"""


def nuitka_entry() -> str:
    """Generated entry for Nuitka, adding the PySide6 ``addAction`` keep-alive guard.

    ``package.generated_entry()`` itself is untouched, so PyInstaller builds are identical.
    """
    base = package.generated_entry()
    if base.count(_ENTRY_ANCHOR_IF) != 1 or base.count(_ENTRY_ANCHOR_MAIN) != 1:
        raise RuntimeError("generated entry template anchors changed; review Nuitka entry shim")
    text = base.replace(
        _ENTRY_ANCHOR_IF, _QT_ACTION_KEEPALIVE_HELPER + "\n\n" + _ENTRY_ANCHOR_IF, 1
    )
    return text.replace(
        _ENTRY_ANCHOR_MAIN, "    _install_qt_action_keepalive()\n" + _ENTRY_ANCHOR_MAIN, 1
    )


def environment(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Subprocess environment with pinned patchelf directory on PATH and local src first."""
    env = dict(os.environ if base is None else base)
    patchelf = str(PATCHELF_BIN_DIR)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p and p != patchelf]
    env["PATH"] = os.pathsep.join([patchelf, *parts])
    return workspace.with_sources(ROOT, env)


def _check_work_isolated(work: Path) -> None:
    py_work = Path(package.WORK).resolve()
    py_release = Path(package.RELEASE).resolve()
    for forbidden in (py_work, py_release):
        if work == forbidden or forbidden in work.parents:
            raise ValueError(f"nuitka work directory must be separate from PyInstaller: {work}")


def is_linux() -> bool:
    """Select the ELF and native Linux dependency checks at run time."""
    return sys.platform.startswith("linux")


def _ensure_libusb_binary() -> None:
    if not is_linux():
        return
    collect_dynamic_libs = _pyinstaller_hook("collect_dynamic_libs")
    found = collect_dynamic_libs("libusb_package")
    if not any(Path(src).name.startswith("libusb") for src, _dest in found):
        raise RuntimeError("libusb_package native libusb shared library is not installed")


def run_nuitka(
    target: package.Target,
    *,
    extra_data: Sequence[tuple[Path, str]] = (),
    work_root: Path | None = None,
    entry_digest: Path | None = None,
    jobs: int = DEFAULT_JOBS,
) -> Path:
    """Compile the onefile binary in isolated ``work`` and return its absolute path.

    Errors of the subprocess (non-zero exit, timeout, missing executable) become RuntimeError
    so ``deploy.py main`` reports a single clean line and never a traceback.
    """
    ensure_available()
    work = (WORK if work_root is None else Path(work_root)).expanduser().resolve()
    _check_work_isolated(work)
    _ensure_libusb_binary()
    work.mkdir(parents=True, exist_ok=True)
    entry = work / "protobench_entry.py"
    entry.write_text(nuitka_entry(), "utf-8")
    out = built_binary(work)
    out.unlink(missing_ok=True)
    cmd = nuitka_cmd(entry, work=work, extra_data=extra_data, jobs=jobs)
    env = environment()
    if target.os_name == "windows":
        if entry_digest is None or os.path.lexists(entry_digest):
            raise RuntimeError("expected a fresh destination for the compiled entry digest")
        env["PROTOBENCH_ENTRY_DIGEST"] = str(entry_digest.resolve())
    try:
        subprocess.run(
            cmd,
            cwd=ROOT,
            env=env,
            check=True,
            timeout=BUILD_TIMEOUT_S,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"nuitka build failed with exit code {exc.returncode}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"nuitka build timed out after {exc.timeout} seconds") from exc
    except OSError as exc:
        raise RuntimeError(f"cannot start nuitka: {exc}") from exc
    if not out.is_file():
        raise RuntimeError(f"nuitka reported success but produced no onefile: {out}")
    return out.resolve()


def check_elf(exe: Path) -> list[str]:
    """ELF and shared-library dependency check of a Nuitka onefile executable (no ``_internal``)."""
    program = Path(exe).resolve()
    if not program.is_file():
        raise RuntimeError(f"onefile executable missing: {program}")
    if not is_linux():
        return [f"executable present: {program.name}"]
    if not package.is_elf(program):
        raise RuntimeError(f"onefile is not an ELF executable: {program}")
    try:
        needed = package.needed_libraries(program)
        done = subprocess.run(
            ["ldd", str(program)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"ELF dependency check failed: {exc}") from exc
    missing = package.missing_libraries(done.stdout)
    if done.returncode != 0 or missing:
        raise RuntimeError(
            f"onefile has unresolved shared libraries: {', '.join(missing) or done.stderr.strip()}"
        )
    return [
        f"elf: {program.name} ({program.stat().st_size / 1048576:.1f} MiB), "
        f"{len(needed)} direct NEEDED entries",
        f"ldd: all {program.name} libraries resolved",
    ]


def _check_unpacked_licences(res: Path) -> str:
    """Compare the actual onefile notices with the source tree used for packaging."""
    source = package.RESOURCES
    texts = sorted((source / "licences").rglob("*.txt"))
    for original in [source / "licences.toml", *texts]:
        relative = original.relative_to(source)
        actual = res / relative
        if not actual.is_file() or actual.read_bytes() != original.read_bytes():
            raise RuntimeError(f"missing or changed onefile licence: {relative.as_posix()}")
    return f"resources: licence catalogue and {len(texts)} licence texts verified"


def _check_unpacked_data_resources(res: Path) -> list[str]:
    from protobench.application.i18n.catalogue import load_catalogue
    from protobench.application.themes import SYSTEM, THEME_ORDER, load_base_tokens, load_theme

    try:
        licence_note = _check_unpacked_licences(res)
        ru = load_catalogue((res / "locales" / "ru.toml").read_bytes())
        en = load_catalogue((res / "locales" / "en.toml").read_bytes())
        if ru.language != "ru" or en.language != "en" or not ru.messages or not en.messages:
            raise RuntimeError(
                "unpacked locale catalogues have wrong language headers or are empty"
            )
        if "common.close" not in ru.messages or "common.close" not in en.messages:
            raise RuntimeError("unpacked locale catalogues are missing common.close")
        theme_ids = [tid for tid in THEME_ORDER if tid != SYSTEM]
        for tid in theme_ids:
            load_theme((res / "themes" / f"{tid}.toml").read_bytes(), tid)
        load_base_tokens((res / "themes" / "tokens.base.toml").read_bytes())
        for name in SCHEMA_FILES:
            raw = json.loads((res / "schemas" / name).read_bytes())
            if not isinstance(raw, dict) or "$schema" not in raw:
                raise RuntimeError(f"unpacked schema {name} is not a JSON schema object")
    except RuntimeError:
        raise
    except (OSError, ValueError, KeyError) as exc:
        raise RuntimeError(f"unpacked resources check failed: {exc}") from exc
    return [
        licence_note,
        f"resources: ru and en catalogues loaded ({len(en.messages)} keys in en)",
        f"resources: {len(theme_ids)} themes plus base tokens loaded",
        f"resources: {len(SCHEMA_FILES)} JSON schemas present",
    ]


def _check_unpacked_native_qt(root: Path, check_qt_ldd: bool, platform: str) -> list[str]:
    if platform == "win32":
        for name in ("libusb-1.0.dll", "qwindows.dll"):
            if not any(path.is_file() for path in root.rglob(name)):
                raise RuntimeError(f"{name} missing from onefile payload")
        return ["native: libusb-1.0.dll and qwindows.dll present"]
    if not platform.startswith("linux"):
        return []
    libusb = root / "libusb_package" / "libusb-1.0.so"
    if not libusb.is_file():
        raise RuntimeError(f"native libusb missing from onefile payload: {libusb}")
    notes = ["native: libusb_package/libusb-1.0.so present"]
    xcb = root.joinpath(*QT_PLUGIN_PLATFORM_REL.parts)
    if not xcb.is_file():
        found = next(root.rglob("libqxcb.so"), None)
        if found is None:
            raise RuntimeError("Qt platform plugin libqxcb.so missing from onefile payload")
        xcb = found
    if check_qt_ldd:
        lib_dirs = sorted(
            {root, *(p.parent for p in root.rglob("*.so*") if p.is_file())},
            key=lambda p: str(p),
        )
        missing = package.missing_libraries(package.run_ldd(xcb, lib_dirs))
        if missing:
            raise RuntimeError(f"libqxcb.so missing libraries: {', '.join(missing)}")
        notes.append("qt: libqxcb.so present and every ldd library resolved")
    return notes


def check_unpacked_resources(unpacked: Path, *, check_qt_ldd: bool = True) -> list[str]:
    """Verify locales, themes and schemas unpacked from the onefile plus Qt/libusb presence."""
    root = Path(unpacked)
    notes = _check_unpacked_data_resources(root / "protobench" / "resources")
    if next(root.rglob("CET-C1.csv"), None) is None:
        raise RuntimeError("pyqtgraph colormap data CET-C1.csv missing from onefile payload")
    notes.append("resources: pyqtgraph colormap data files present")
    return [*notes, *_check_unpacked_native_qt(root, check_qt_ldd, sys.platform)]


def check_unpacked_library(
    unpacked: Path,
    plan: package.LibraryBundlePlan | None,
    *,
    edition: str,
) -> None:
    """Client cleanliness or extended library allowlist/bytes/reader checks on unpacked dir."""
    package.verify_built_library(unpacked, plan, edition=edition, internal_root=unpacked)


def _find_unpacked(candidates_dirs: Sequence[Path], pid: int) -> Path | None:
    for base in candidates_dirs:
        found = [p for p in base.glob(f"onefile_{pid}_*") if p.is_dir()]
        if len(found) > 1:
            raise RuntimeError("multiple unpack directories for the same onefile process")
        if found:
            if found[0].is_symlink() or found[0].is_junction():
                raise RuntimeError("unexpected link in onefile unpack directory")
            return found[0]
    return None


def _unpacked_ready(path: Path) -> bool:
    return (
        (path / "protobench" / "resources" / "locales" / "en.toml").is_file()
        and (path / "protobench" / "resources" / "themes" / "dark.toml").is_file()
        and (path / "protobench" / "resources" / "licences.toml").is_file()
    )


def _stop_child_group(
    proc: subprocess.Popen[bytes], killpg: Callable[[int, int], None], sigkill: int
) -> None:
    if proc.poll() is not None:
        return
    try:
        killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        try:
            killpg(proc.pid, sigkill)
        except ProcessLookupError:
            pass
        proc.wait(timeout=10)


def _finish_windows_check(proc: subprocess.Popen[bytes], timeout_s: float) -> None:
    """Let the onefile bootstrap clean its payload after the diagnostic child exits."""
    try:
        code = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        # Windows has no killpg. Stop only the bootstrap we started and its children.
        if proc.poll() is None:
            taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
            try:
                subprocess.run(
                    [str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    check=True,
                )
                proc.wait(timeout=10)
            except (OSError, subprocess.SubprocessError) as cleanup:
                raise RuntimeError("cannot stop the onefile inspection process tree") from cleanup
        raise RuntimeError("onefile inspection timed out on Windows") from exc
    if code:
        raise RuntimeError(f"onefile inspection failed on Windows (exit {code})")


def _wait_for_payload(
    proc: subprocess.Popen[bytes],
    scratch: Path,
    deadline: float,
    *,
    windows: bool,
    wait_for_child: bool,
) -> Path:
    tmp = scratch / "tmp"
    roots = (tmp,) if windows else (tmp, Path(tempfile.gettempdir()))
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            logs = [
                (scratch / name).read_text("utf-8", errors="replace")[-1500:]
                for name in ("stdout.log", "stderr.log")
            ]
            raise RuntimeError(
                f"onefile exited before inspection (exit {proc.returncode}): {' '.join(logs)}"
            )
        candidate = _find_unpacked(roots, proc.pid)
        if candidate is not None and _unpacked_ready(candidate):
            if not wait_for_child:
                return candidate
            # Resource files can precede DLLs in the stream. The Windows bootstrap
            # starts its child only once the entire payload has been written.
            psutil = importlib.import_module("psutil")
            try:
                if psutil.Process(proc.pid).children():
                    return candidate
            except psutil.Error as exc:
                raise RuntimeError("cannot verify onefile child startup") from exc
        time.sleep(0.02 if wait_for_child else 0.2)
    raise RuntimeError("onefile unpack directory did not become ready before timeout")


def inspect_running_onefile(
    exe: Path,
    plan: package.LibraryBundlePlan | None,
    *,
    edition: str,
    timeout_s: float = 120.0,
    capture: Callable[[Path], None] | None = None,
) -> list[str]:
    """Run the onefile with isolated TMPDIR/HOME, verify its live unpacked payload and stop it.

    Nuitka unpacks into ``$TMPDIR/onefile_<bootstrap pid>_*`` and removes it on clean exit. We
    pin ``TMPDIR`` to our scratch directory, inspect only that tree while our child is alive,
    and stop our own process group on POSIX. Windows uses a finite diagnostic run.
    """
    killpg = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", None)
    windows = sys.platform == "win32"
    if not windows and (killpg is None or sigkill is None):
        raise RuntimeError("onefile inspection requires POSIX process group cleanup")
    program = Path(exe).resolve()
    with tempfile.TemporaryDirectory(prefix="protobench-nuitka-inspect-") as scratch_s:
        scratch = Path(scratch_s)
        tmp_dir = scratch / "tmp"
        home = scratch / "home"
        cfg = scratch / "xdg"
        for folder in (tmp_dir, home, cfg):
            folder.mkdir()
        env = dict(
            os.environ,
            QT_QPA_PLATFORM="offscreen",
            TMPDIR=str(tmp_dir),
            TEMP=str(tmp_dir),
            TMP=str(tmp_dir),
            HOME=str(home),
            XDG_CONFIG_HOME=str(cfg),
        )
        env.pop("LD_LIBRARY_PATH", None)
        out_path = scratch / "stdout.log"
        err_path = scratch / "stderr.log"
        with out_path.open("wb") as out_f, err_path.open("wb") as err_f:
            command = [str(program), "--settings-file", str(scratch / "settings.ini")]
            if windows:
                command.append("--check-start")
            try:
                proc = subprocess.Popen(
                    command,
                    cwd=scratch,
                    env=env,
                    stdout=out_f,
                    stderr=err_f,
                    start_new_session=not windows,
                )
            except OSError as exc:
                raise RuntimeError(f"cannot start onefile {program}: {exc}") from exc
            deadline = time.monotonic() + timeout_s
            inspected = False
            try:
                unpacked = _wait_for_payload(
                    proc,
                    scratch,
                    deadline,
                    windows=windows,
                    wait_for_child=windows and capture is not None,
                )
                if capture is not None:
                    capture(unpacked)
                check_unpacked_library(unpacked, plan, edition=edition)
                notes = check_unpacked_resources(unpacked)
                if windows and proc.poll() is not None:
                    raise RuntimeError("Windows onefile exited during payload inspection")
                inspected = True
                kind = "client clean" if edition == "client" else "extended library verified"
                return [f"onefile unpacked library: {kind}", *notes]
            finally:
                if windows and (inspected or proc.poll() is None):
                    _finish_windows_check(proc, max(1.0, deadline - time.monotonic()))
                elif not windows and killpg is not None and sigkill is not None:
                    _stop_child_group(proc, killpg, sigkill)


def _verify_locale_theme_start(exe: Path, scratch: Path) -> list[str]:
    from protobench.application.settings.facade import CURRENT_FORMAT, FORMAT_KEY
    from protobench.infrastructure.profile_ini import parse_ini, render_ini

    notes: list[str] = []
    for lang, theme_id in (("ru", "dark"), ("en", "ocean")):
        ini = scratch / f"check-{lang}-{theme_id}.ini"
        entries = {
            FORMAT_KEY.name: str(CURRENT_FORMAT),
            "ui/language": lang,
            "ui/theme": theme_id,
        }
        ini.write_text(render_ini(entries), encoding="utf-8")
        line = package.check_start(
            [str(exe), "--settings-file", str(ini)], {"QT_QPA_PLATFORM": "offscreen"}
        )
        stored = parse_ini(ini.read_bytes()).entries
        if stored.get("ui/language") != lang or stored.get("ui/theme") != theme_id:
            raise RuntimeError(f"--check-start did not keep requested locale/theme in {ini.name}")
        notes.append(f"frozen locale/theme start {lang}/{theme_id}: {line}")
    return notes


def _verify_and_place(
    built: Path,
    target: package.Target,
    nv: str,
    plan: package.LibraryBundlePlan | None,
    edition: str,
    release_root: Path | None,
    no_package: bool,
    scratch: Path,
) -> Path:
    """Verify the compiled binary before touching the release directory."""
    exe = built.resolve()
    if target.os_name == "windows":
        package.check_windows_version(exe)
    for note in check_elf(exe):
        print(note, flush=True)
    snapshot = None
    if target.os_name == "windows":
        snapshot = windows_inventory.Snapshot(scratch / "windows-payload")
        notes = inspect_running_onefile(exe, plan, edition=edition, capture=snapshot.capture)
    else:
        notes = inspect_running_onefile(exe, plan, edition=edition)
    for note in notes:
        print(note, flush=True)
    print(package.check_start([str(exe)]), flush=True)
    for note in _verify_locale_theme_start(exe, scratch):
        print(note, flush=True)
    for evidence in frozen_serial_smoke.run([str(exe)], timeout_s=60.0):
        print(evidence.render(), flush=True)

    out_root = (RELEASE if release_root is None else release_root).resolve()
    folder = out_root / folder_name(target, nv)
    if folder.name == target.folder or "pyinstaller" in folder.name:
        raise RuntimeError(f"refusing to overwrite a PyInstaller release folder: {folder}")
    py_work = Path(package.WORK).resolve()
    if folder == py_work or py_work in folder.parents:
        raise RuntimeError(f"refusing to place Nuitka output inside PyInstaller work: {folder}")
    dest_exe = folder / package.exe_name()
    if snapshot is not None:
        windows_inventory.check_destination(folder)
        out_root.mkdir(parents=True, exist_ok=True)
        report = windows_inventory.report_path(folder)
        entry_sha256 = (scratch / "entry.sha256").read_text(encoding="ascii")
        count = snapshot.write(exe, report, nv, entry_sha256=entry_sha256)
        print(f"{report.name}: {count} problems, run the licences stage before release", flush=True)
        dest_exe.unlink(missing_ok=True)
    elif folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy2(exe, dest_exe)
    dest_exe.chmod(dest_exe.stat().st_mode | 0o111)
    packages = [] if no_package else [package.zip_folder(folder)]
    package.report(folder, packages)
    return folder


def build_edition(
    edition: str = "client",
    library_input: Path | None = None,
    release_root: Path | None = None,
    *,
    no_package: bool = False,
    jobs: int = DEFAULT_JOBS,
) -> int:
    """Build and verify the Nuitka onefile edition, then place it into an isolated folder.

    All input validation and the Nuitka availability check run before any build. All build
    verification (ELF/ldd, live unpacked resources/library, ``--check-start``, locale/theme
    starts, serial smoke) runs on the binary in the isolated work tree before any file is
    written under ``release_root``: a failed build or check leaves zero release artifacts.
    """
    if jobs < 1:
        raise ValueError(f"nuitka jobs must be a positive integer, got {jobs}")
    root = Path(release_root).expanduser().resolve() if release_root is not None else None
    if edition == "client":
        if library_input is not None:
            raise ValueError("library_input is only allowed for the extended edition")
        nv = ensure_available()
        target = package.current_target()
        with tempfile.TemporaryDirectory(prefix="protobench-nuitka-client-") as scratch_s:
            scratch = Path(scratch_s)
            built = run_nuitka(target, jobs=jobs, entry_digest=scratch / "entry.sha256")
            _verify_and_place(built, target, nv, None, "client", root, no_package, scratch)
        return 0
    if edition != "extended":
        raise ValueError(f"unknown edition: {edition!r}")
    if library_input is None:
        raise ValueError("--library-input is required for the extended edition")
    nv = ensure_available()
    lib_input = Path(library_input).expanduser().resolve()
    plan = package.validate_library_input(lib_input)
    target = replace(package.current_target(), suffix="-extended")
    work_root = WORK.parent / "nuitka-extended"
    with tempfile.TemporaryDirectory(prefix="protobench-nuitka-library-") as scratch_s:
        scratch = Path(scratch_s)
        staged, dest = package.stage_library_input(plan, scratch / "library")
        built = run_nuitka(
            target,
            extra_data=[(staged, dest)],
            work_root=work_root,
            jobs=jobs,
            entry_digest=scratch / "entry.sha256",
        )
        _verify_and_place(built, target, nv, plan, "extended", root, no_package, scratch)
    return 0
