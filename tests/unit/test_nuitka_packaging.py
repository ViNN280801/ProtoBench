"""Nuitka onefile builder, builder selection and frozen resource paths."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from types import ModuleType

import pytest

from protobench_ui import resource_files
from protobench.application.i18n.catalogue import load_catalogue

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ci  # noqa: E402
import deploy  # noqa: E402
from buildtools import licences_check, nuitka_build, package, workspace  # noqa: E402

pytestmark = pytest.mark.unit


def _target(suffix: str = "") -> package.Target:
    return package.Target("0.1.0.0", "6.22.3", "3.12", "linux", "x86_64", suffix=suffix)


def _data_dest(cmd: list[str], flag: str = "--include-data-files=") -> set[str]:
    return {part.split("=", 1)[1].split("=", 1)[1] for part in cmd if part.startswith(flag)}


@pytest.mark.parametrize(
    "flag", ["--builder", "--edition", "--library-input", "--release-root", "--no-package"]
)
def test_deploy_option_help_without_build(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert deploy.main(["--help", flag]) == 0
    out = capsys.readouterr().out
    assert flag in out and "python deploy.py" in out
    assert flag in out.split("python deploy.py")[-1]


def test_deploy_help_shows_extended_command(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        deploy.main(["--help"])
    assert result.value.code == 0
    out = capsys.readouterr().out
    assert "python deploy.py --edition extended --library-input" in out
    assert "build/release-nuitka" in out


def test_command_safety_flags_and_pyinstaller_defaults_unchanged() -> None:
    work = Path("/tmp/nuitka-only-work")
    entry = work / "protobench_entry.py"
    cmd = nuitka_build.nuitka_cmd(entry, work=work, platform="linux")
    assert cmd[0] == sys.executable
    assert cmd[1:3] == ["-m", "nuitka"]
    assert cmd[-1] == str(entry)
    for expected in (
        "--onefile",
        "--disable-ccache",
        "--remove-output",
        "--enable-plugin=pyside6",
        f"--jobs={nuitka_build.DEFAULT_JOBS}",
        "--include-distribution-metadata=protobench",
    ):
        assert expected in cmd
    assert nuitka_build.DEFAULT_JOBS == 4
    assert "--assume-yes-for-downloads" not in cmd
    assert all("download" not in part.lower() for part in cmd)
    assert f"--output-dir={work / 'dist'}" in cmd
    assert f"--output-filename={package.exe_name()}" in cmd
    out_values = [part for part in cmd if part.startswith("--output-dir=")]
    assert all("pyinstaller" not in part for part in out_values)
    assert "--onedir" not in cmd

    py_cmd = package._pyinstaller_cmd(Path("/tmp/entry.py"))
    assert "--onedir" in py_cmd
    assert package.WORK.name == "pyinstaller" and package.WORK.parent.name == "build"


def test_command_hidden_imports_from_package_source_of_truth() -> None:
    cmd = nuitka_build.nuitka_cmd(Path("/tmp/w/entry.py"), work=Path("/tmp/w"), platform="linux")
    hidden = package.hidden_imports("linux")
    for name in hidden:
        assert f"--include-module={name}" in cmd
    for name in (
        "usb",
        "usb.backend.libusb1",
        "libusb_package",
        "pyqtgraph",
        "numpy",
        "yaml",
        "serial.tools.list_ports",
        "serial.urlhandler.protocol_loop",
        "serial.urlhandler.protocol_socket",
        "serial.urlhandler.protocol_rfc2217",
        "psutil",
        "regex",
    ):
        assert f"--include-module={name}" in cmd
    assert "--include-package=libusb_package" in cmd
    assert "--include-package=serial" in cmd
    assert "--include-package=pyqtgraph" not in cmd
    assert "--nofollow-import-to=pyqtgraph.examples" in cmd
    assert "--nofollow-import-to=pyqtgraph.opengl" in cmd


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_nuitka_keeps_numpy_without_bundling_the_type_checker(platform: str) -> None:
    cmd = nuitka_build.nuitka_cmd(Path("entry.py"), work=Path("build"), platform=platform)
    assert "--include-package=numpy" in cmd
    assert "--nofollow-import-to=numpy.typing.mypy_plugin" in cmd
    assert "--nofollow-import-to=mypy" in cmd
    assert "--nofollow-import-to=numpy.typing" not in cmd
    assert {"mypy", "librt", "ast-serialize"}.isdisjoint(licences_check.runtime_closure())


def test_command_data_files_and_isolated_extra_data() -> None:
    cmd = nuitka_build.nuitka_cmd(Path("/tmp/w/entry.py"), work=Path("/tmp/w"), platform="linux")
    assert f"--include-data-dir={package.RESOURCES}=protobench/resources" in cmd
    dests = _data_dest(cmd)
    assert "libusb-1.0.so" not in {Path(d).name for d in dests}
    assert any(d.startswith("pyqtgraph/colors/") for d in dests)
    assert all("\\" not in d and ":" not in d for d in dests)
    stage = Path("/tmp/staged-library")
    ext = nuitka_build.nuitka_cmd(
        Path("/tmp/w/entry.py"),
        work=Path("/tmp/w"),
        extra_data=[(stage, package.LIBRARY_DEST)],
        platform="linux",
    )
    assert f"--include-data-dir={stage}=protobench/resources/library" in ext
    assert f"--include-data-dir={package.RESOURCES}=protobench/resources" in ext
    assert nuitka_build.built_binary(Path("/tmp/w")) == Path("/tmp/w/dist") / package.exe_name()

    with pytest.raises(ValueError):
        nuitka_build.nuitka_cmd(Path("/tmp/e.py"), work=Path("/tmp/w"), jobs=0)


def test_environment_patchelf_and_pythonpath() -> None:
    base = {"PATH": f"/usr/bin{os.pathsep}{nuitka_build.PATCHELF_BIN_DIR}", "PYTHONPATH": "/other"}
    env = nuitka_build.environment(base)
    assert str(nuitka_build.PATCHELF_BIN_DIR) in env["PATH"].split(os.pathsep)
    assert "/usr/bin" in env["PATH"].split(os.pathsep)
    assert env["PATH"].count(str(nuitka_build.PATCHELF_BIN_DIR)) == 1
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(nuitka_build.ROOT / "src")
    assert "/other" in env["PYTHONPATH"].split(os.pathsep)
    assert base["PYTHONPATH"] == "/other"

    clean = nuitka_build.environment({"PATH": "/bin"})
    assert clean["PATH"].split(os.pathsep)[0] == str(nuitka_build.PATCHELF_BIN_DIR)


def test_folder_naming_spec_14_4_and_non_collision() -> None:
    t = _target()
    name = nuitka_build.folder_name(t, "4.3.5")
    assert name == "ProtoBench-0.1.0.0-nuitka-4.3.5-python3.12-linux-x86_64"
    assert name != t.folder and "pyinstaller" not in name
    ext = nuitka_build.folder_name(_target("-extended"), "4.3.5")
    assert ext == "ProtoBench-0.1.0.0-nuitka-4.3.5-python3.12-linux-x86_64-extended"
    assert nuitka_build.RELEASE.name == "release-nuitka"
    assert nuitka_build.RELEASE != package.RELEASE
    assert nuitka_build.WORK != package.WORK


def test_nuitka_version_matches_distribution() -> None:
    assert nuitka_build.nuitka_version() == metadata.version("nuitka")


def test_licences_discovery_ignores_nuitka_output(tmp_path: Path) -> None:
    release_nuitka = (
        tmp_path / "release-nuitka" / "ProtoBench-0.1.0.0-nuitka-4.3.5-python3.12-linux-x86_64"
    )
    release_nuitka.mkdir(parents=True)
    (release_nuitka / package.exe_name()).write_bytes(b"\x7fELFfake")
    assert licences_check.find_builds(tmp_path / "release-nuitka") == []

    py_folder = (
        tmp_path / "release" / "ProtoBench-0.1.0.0-pyinstaller-6.22.3-python3.12-linux-x86_64"
    )
    (py_folder / "_internal").mkdir(parents=True)
    found = licences_check.find_builds(tmp_path / "release")
    assert found == [(py_folder, py_folder / "_internal")]
    assert release_nuitka.parent not in py_folder.parents


def test_builder_selection_default_and_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    py_calls: list[dict[str, object]] = []
    nk_calls: list[dict[str, object]] = []

    def fake_pyinstaller(
        target: package.Target,
        *,
        extra_data: tuple[object, ...] = (),
        release_root: Path | None = None,
        work_root: Path | None = None,
    ) -> Path:
        folder = tmp_path / target.folder
        folder.mkdir(parents=True, exist_ok=True)
        (folder / package.exe_name()).write_bytes(b"exe")
        py_calls.append({"target": target, "extra_data": extra_data, "release_root": release_root})
        return folder

    def fake_nuitka_edition(
        edition: str = "client",
        library_input: Path | None = None,
        release_root: Path | None = None,
        *,
        no_package: bool = False,
    ) -> int:
        nk_calls.append(
            {
                "edition": edition,
                "library_input": library_input,
                "release_root": release_root,
                "no_package": no_package,
            }
        )
        return 0

    monkeypatch.setattr(package, "pyinstaller", fake_pyinstaller)
    monkeypatch.setattr(package, "check_build", lambda _folder: [])
    monkeypatch.setattr(package, "check_start", lambda *_a: "CHECK-START OK")
    monkeypatch.setattr(package, "verify_built_library", lambda *_a, **_k: None)
    monkeypatch.setattr(package, "appimage", lambda _f, _t, **_k: tmp_path / "a.AppImage")
    monkeypatch.setattr(package, "runtime_sources", lambda _t, **_k: tmp_path / "s.tar.xz")
    monkeypatch.setattr(package, "report", lambda _f, _p: None)
    from buildtools import frozen_serial_smoke

    monkeypatch.setattr(frozen_serial_smoke, "run", lambda _cmd: ())
    monkeypatch.setattr(nuitka_build, "build_edition", fake_nuitka_edition)
    monkeypatch.setattr(sys, "platform", "linux")

    assert deploy.main([]) == 0
    assert deploy.build_client() == 0
    assert deploy.build_edition() == 0
    assert len(nk_calls) == 3 and not py_calls
    nk_calls.clear()
    assert deploy.main(["--builder", "pyinstaller", "--no-package"]) == 0
    assert len(py_calls) == 1 and nk_calls == []

    custom = tmp_path / "custom-nuitka-rel"
    assert deploy.main(["--builder", "nuitka", "--release-root", str(custom)]) == 0
    assert nk_calls == [
        {
            "edition": "client",
            "library_input": None,
            "release_root": custom.resolve(),
            "no_package": False,
        }
    ]
    assert len(py_calls) == 1

    with pytest.raises(ValueError, match="unknown builder"):
        deploy.build_edition(builder="other")
    assert len(py_calls) == 1 and len(nk_calls) == 1


@pytest.mark.parametrize("builder", [None, "nuitka", "pyinstaller"])
def test_ci_passes_the_selected_builder_to_deploy(
    builder: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def record(cmd: list[str], env: object) -> bool:
        calls.append(cmd)
        return True

    monkeypatch.setattr(ci, "run", record)
    flags = ["--builder", builder] if builder else []
    expanded = ci.expand_preset(["--preset", "gate", *flags])
    assert expanded is not None
    args = ci.build_parser().parse_args(expanded)
    assert ci.stage_exe(args, ["exe"])
    assert calls == [ci.py("deploy.py", "--builder", builder or "nuitka")]


def test_windows_onefile_version_and_icon() -> None:
    flags = nuitka_build.nuitka_cmd(Path("entry.py"), work=Path("build"), platform="win32")
    for name in ("file", "product"):
        assert f"--{name}-version={metadata.version('protobench')}" in flags
    assert f"--windows-icon-from-ico={package.icon_options('win32')[1]}" in flags
    assert "--windows-console-mode=attach" in flags


def test_missing_nuitka_refuses_cleanly_without_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "never-created-release"
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: None if name == "nuitka" else real_find_spec(name),
    )

    def forbidden_run(*_a: object, **_k: object) -> object:
        raise AssertionError("no subprocess may run when nuitka is missing")

    monkeypatch.setattr(subprocess, "run", forbidden_run)
    with pytest.raises(ValueError, match="nuitka"):
        nuitka_build.ensure_available()

    rc = deploy.main(["--release-root", str(out)])
    err = capsys.readouterr().err
    assert rc != 0
    assert err.startswith("error: ") and len(err.strip().splitlines()) == 1
    assert "Traceback" not in err and "nuitka" in err
    assert not out.exists()


def test_input_errors_and_subprocess_failures_clean_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "refused-out"
    monkeypatch.setattr(nuitka_build, "WORK", tmp_path / "nuitka-work")
    rc = deploy.main(["--builder", "nuitka", "--edition", "extended", "--release-root", str(out)])
    err = capsys.readouterr().err
    assert rc == 1 and err.startswith("error: ") and len(err.strip().splitlines()) == 1
    assert not out.exists()

    rc = deploy.main(
        ["--builder", "nuitka", "--library-input", str(tmp_path), "--release-root", str(out)]
    )
    err = capsys.readouterr().err
    assert rc == 1 and err.startswith("error: ") and "Traceback" not in err
    assert len(err.strip().splitlines()) == 1 and not out.exists()

    monkeypatch.setattr(importlib.util, "find_spec", importlib.util.find_spec)

    def failing_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd and cmd[0] == "git":
            return subprocess.CompletedProcess(cmd, 0, stdout="0123456789abcdef\n")
        raise subprocess.CalledProcessError(2, cmd)

    monkeypatch.setattr(subprocess, "run", failing_run)
    rc = deploy.main(["--builder", "nuitka", "--no-package", "--release-root", str(out)])
    err = capsys.readouterr().err
    assert rc == 1
    assert err.startswith("error: ") and len(err.strip().splitlines()) == 1
    assert "Traceback" not in err and "nuitka" in err
    assert not out.exists()


def test_run_nuitka_refuses_work_inside_pyinstaller_work(tmp_path: Path) -> None:
    bad_work = package.WORK / "nested-nuitka"
    with pytest.raises(ValueError, match="PyInstaller"):
        nuitka_build.run_nuitka(_target(), work_root=bad_work)


def test_resources_dir_nuitka_frozen_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Case 1: no _MEIPASS, __compiled__ in module globals (real Nuitka 4.3.5 behaviour).
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setitem(resource_files.__dict__, "__compiled__", object())
    base = Path(resource_files.__file__).resolve().parent
    assert resource_files.resources_dir() == base / "resources"
    assert resource_files.read_resource("locales", "en.toml")

    # Case 2: sys.frozen set to a PyInstaller-like sentinel (must not be treated as dir).
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", True, raising=False)
    assert resource_files.resources_dir() == base / "resources"

    # Case 3: simulated Nuitka onefile unpack directory layout on disk.
    unpack = tmp_path / "onefile_123_456"
    dest_res = unpack / "protobench" / "resources"
    shutil.copytree(package.RESOURCES, dest_res)
    fake_module_file = unpack / "protobench_ui" / "resource_files.py"
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    monkeypatch.setattr(resource_files, "__file__", str(fake_module_file))
    assert resource_files.resources_dir() == dest_res
    assert (
        resource_files.read_resource("themes", "dark.toml")
        == (dest_res / "themes" / "dark.toml").read_bytes()
    )


def test_resources_dir_pyinstaller_meipass_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resource_files.resources_dir() == tmp_path / "protobench" / "resources"
    local = tmp_path / "protobench_ui/resources"
    local.mkdir(parents=True)
    assert resource_files.resources_dir() == local


def test_nuitka_entry_adds_qt_action_keepalive_and_leaves_pyinstaller_entry_unchanged() -> None:
    py_entry = package.generated_entry()
    nk_entry = nuitka_build.nuitka_entry()
    assert "_install_qt_action_keepalive" not in py_entry
    assert "__nuitka_keep_alive__" not in py_entry
    assert "__nuitka_keep_alive__" in nk_entry
    assert "_install_qt_action_keepalive()\n    from protobench.app import main" in nk_entry
    assert nk_entry.count("def _install_qt_action_keepalive():") == 1
    # Smoke modes exit before the Qt action guard runs.
    assert nk_entry.index("sys.exit(_serial_smoke_main(sys.argv))") < nk_entry.index(
        "    _install_qt_action_keepalive()"
    )


def test_no_nuitka_or_pyinstaller_import_in_runtime_src() -> None:
    for path in (p for source in workspace.source_roots(ROOT) for p in source.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "import nuitka" not in text and "from nuitka" not in text
        assert "import PyInstaller" not in text and "from PyInstaller" not in text


def test_locales_and_schemas_in_source_resources_parse() -> None:
    ru = load_catalogue(resource_files.read_resource("locales", "ru.toml"))
    en = load_catalogue(resource_files.read_resource("locales", "en.toml"))
    assert ru.messages and en.messages
    assert "common.close" in ru.messages and "common.close" in en.messages
    schema = json.loads(resource_files.read_resource("schemas", "protocol-v1.json"))
    assert isinstance(schema, dict) and "$schema" in schema


def test_nuitka_module_is_properly_typed_module() -> None:
    assert isinstance(nuitka_build, ModuleType)


def test_windows_compiler_records_entry_before_cleanup_and_omits_unused_pdf_reader() -> None:
    def flags(platform: str) -> list[str]:
        return nuitka_build.nuitka_cmd(Path("entry.py"), work=Path("build"), platform=platform)

    plugin = Path(nuitka_build.__file__).with_name("nuitka_entry_plugin.py")
    for option in (
        "--noinclude-dlls=PySide6/qt-plugins/imageformats/qpdf.dll",
        f"--user-plugin={plugin}",
    ):
        assert option in flags("win32")
        assert option not in flags("linux")
    assert plugin.is_file()
