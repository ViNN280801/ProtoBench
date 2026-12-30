"""W38 Linux slice unit contracts: Nuitka verification gates and S7 settings keys."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import Mock

import pytest

from protobench import lazy
from protobench.application.protocol_editor import Draft, Row
from protobench.application.settings import app_keys, monitor
from protobench.application.settings.facade import CURRENT_FORMAT, FORMAT_KEY, Settings
from protobench.domain.model.experiment import (
    CleanupBlock,
    ExperimentDocument,
    LogStep,
    ProtocolRef,
    Role,
    SendSpec,
    SendStep,
)
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.profile_ini import check_settings_file, render_ini
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.infrastructure.settings_qt import QSettingsStore

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from buildtools import nuitka_build, package  # noqa: E402

pytestmark = pytest.mark.unit


def _target(suffix: str = "") -> package.Target:
    return package.Target("0.1.0.0", "6.22.3", "3.12", "linux", "x86_64", suffix=suffix)


def _make_library_input(root: Path) -> Path:
    lib = root / "libinput"
    lib.mkdir(parents=True, exist_ok=True)
    files = EditorFiles(lazy.load, "0.1.0.0", root / "user-library")
    row = Row("commands", "read")
    draft = (
        Draft.new("Synthetic demo", "0.1.0.0")
        .add(row, "Read")
        .change(row, "code", "10")
        .change(Row(), "protocol.id", "proto_alpha")
        .change(Row(), "protocol.version", "2024-01-15")
        .change(
            Row(),
            "defaults.layout.blocks",
            [
                {"id": "start", "kind": "const", "bytes": "02"},
                {"id": "cmd", "kind": "code"},
                {
                    "id": "sum",
                    "kind": "checksum",
                    "algorithm": "XOR",
                    "range": {"from": "cmd", "to": "cmd"},
                },
                {"id": "end", "kind": "const", "bytes": "03"},
            ],
        )
    )
    files.save(draft, root / "saves" / "proto_alpha.json", None)
    shutil.copy2(root / "saves" / "proto_alpha.json", lib / "proto_alpha.json")
    doc = files.codec.validate(draft.tree())
    model = ExperimentDocument(
        id="prog_alpha",
        name="Synthetic starter program",
        app_version="0.1.0.0",
        roles=(
            Role(
                "meter",
                ProtocolRef(id="proto_alpha", version="2024-01-15", file="proto_alpha.json"),
                response_timeout_ms=1000,
                cleanup=CleanupBlock(deadline_ms=5000, steps=(LogStep(id="c", message="done"),)),
            ),
        ),
        program=(SendStep(id="s", send=SendSpec(role="meter", command="read")),),
    )
    codec = ExperimentCodec(lazy.load)
    raw = codec.encode(codec.from_model(model))
    (lib / "prog_alpha.json").write_bytes(raw)
    (lib / "manifest.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "protocol",
                        "id": "proto_alpha",
                        "version": "2024-01-15",
                        "digest": doc.digest,
                        "path": "proto_alpha.json",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (lib / "programs_manifest.json").write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "kind": "program",
                        "id": "prog_alpha",
                        "version": "r1",
                        "digest": hashlib.sha256(raw).hexdigest(),
                        "path": "prog_alpha.json",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return lib


def _fake_unpacked_resources(root: Path) -> Path:
    shutil.copytree(package.RESOURCES, root / "protobench" / "resources")
    libusb = root / "libusb_package" / "libusb-1.0.so"
    libusb.parent.mkdir(parents=True, exist_ok=True)
    libusb.write_bytes(b"stub-libusb")
    xcb = root / "PySide6" / "qt-plugins" / "platforms" / "libqxcb.so"
    xcb.parent.mkdir(parents=True, exist_ok=True)
    xcb.write_bytes(b"stub-xcb")
    (xcb.parent / "qwindows.dll").write_bytes(b"stub-qwindows")
    (libusb.parent / "libusb-1.0.dll").write_bytes(b"stub-libusb")
    csv_map = root / "pyqtgraph" / "colors" / "maps" / "CET-C1.csv"
    csv_map.parent.mkdir(parents=True, exist_ok=True)
    csv_map.write_text("0,0,0\n", encoding="utf-8")
    return root


def test_check_elf_on_real_binary_and_refusals(tmp_path: Path) -> None:
    notes = nuitka_build.check_elf(Path(sys.executable))

    with pytest.raises(RuntimeError, match="missing"):
        nuitka_build.check_elf(tmp_path / "absent")

    if not nuitka_build.is_linux():
        assert notes == [f"executable present: {Path(sys.executable).resolve().name}"]
        return
    assert any("elf:" in n for n in notes) and any("ldd:" in n for n in notes)
    not_elf = tmp_path / "script-like"
    not_elf.write_bytes(b"#!/bin/sh\nexit 0\n")
    with pytest.raises(RuntimeError, match="not an ELF"):
        nuitka_build.check_elf(not_elf)


def test_onefile_rejects_stale_or_missing_licences(tmp_path: Path) -> None:
    unpacked = _fake_unpacked_resources(tmp_path / "unpacked")
    resources = unpacked / "protobench" / "resources"
    text = resources / "licences" / "nuitka-NOTICE.txt"
    text.unlink()
    with pytest.raises(RuntimeError, match="nuitka-NOTICE"):
        nuitka_build.check_unpacked_resources(unpacked, check_qt_ldd=False)
    text.write_bytes(b"stale")
    with pytest.raises(RuntimeError, match="nuitka-NOTICE"):
        nuitka_build.check_unpacked_resources(unpacked, check_qt_ldd=False)
    (resources / "licences.toml").write_bytes(b"")
    with pytest.raises(RuntimeError, match="licences.toml"):
        nuitka_build.check_unpacked_resources(unpacked, check_qt_ldd=False)


def test_check_unpacked_resources_and_library_cleanliness(tmp_path: Path) -> None:
    unpacked = _fake_unpacked_resources(tmp_path / "unpacked")
    notes = nuitka_build.check_unpacked_resources(unpacked, check_qt_ldd=False)
    assert "resources: 10 themes plus base tokens loaded" in notes
    assert (unpacked / "protobench" / "resources" / "themes" / "lagoon.toml").is_file()
    assert any("5 JSON schemas" in n for n in notes)
    assert any("libusb-1.0.so" in n for n in notes) == sys.platform.startswith("linux")

    nuitka_build.check_unpacked_library(unpacked, None, edition="client")
    lib_dir = unpacked / "protobench" / "resources" / "library"
    lib_dir.mkdir()
    (lib_dir / "manifest.json").write_text('{"entries": []}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="manifest"):
        nuitka_build.check_unpacked_library(unpacked, None, edition="client")

    (lib_dir / "manifest.json").unlink()
    (unpacked / "protobench" / "resources" / "locales" / "ru.toml").write_text(
        "broken = [", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="unpacked"):
        nuitka_build.check_unpacked_resources(unpacked, check_qt_ldd=False)

    (unpacked / "protobench" / "resources" / "themes" / "dark.toml").unlink()
    with pytest.raises(RuntimeError, match="unpacked"):
        nuitka_build.check_unpacked_resources(unpacked, check_qt_ldd=False)


@pytest.mark.parametrize("name", ["qwindows.dll", "libusb-1.0.dll"])
def test_windows_payload_requires_platform_plugin_and_libusb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    root = _fake_unpacked_resources(tmp_path)
    next(root.rglob(name)).unlink()
    with pytest.raises(RuntimeError, match=name):
        nuitka_build.check_unpacked_resources(root)


def test_check_unpacked_extended_exact_library(tmp_path: Path) -> None:
    lib_input = _make_library_input(tmp_path)
    plan = package.validate_library_input(lib_input)
    unpacked = _fake_unpacked_resources(tmp_path / "ext-unpacked")
    package.stage_library_input(plan, unpacked / "protobench" / "resources" / "library")
    nuitka_build.check_unpacked_library(unpacked, plan, edition="extended")
    (unpacked / "protobench" / "resources" / "library" / "proto_alpha.json").write_bytes(b"tamper")
    with pytest.raises(RuntimeError, match="bytes differ"):
        nuitka_build.check_unpacked_library(unpacked, plan, edition="extended")


def _patch_fast_verify(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    monkeypatch.setattr(nuitka_build, "ensure_available", lambda: "4.3.5")
    monkeypatch.setattr(nuitka_build, "check_elf", lambda _exe: ["elf-ok"])
    monkeypatch.setattr(nuitka_build, "inspect_running_onefile", lambda *_a, **_k: ["unpacked-ok"])
    monkeypatch.setattr(package, "check_start", lambda *_a, **_k: "CHECK-START OK")
    from buildtools import frozen_serial_smoke

    monkeypatch.setattr(frozen_serial_smoke, "run", lambda *_a, **_k: ())
    monkeypatch.setattr(package, "report", lambda _f, _p: calls.append("report"))


def test_nuitka_build_edition_client_atomic_release_and_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    _patch_fast_verify(monkeypatch, calls)
    nk_work = tmp_path / "nk-work"
    py_work = tmp_path / "py-work"
    py_release = tmp_path / "py-release"
    monkeypatch.setattr(nuitka_build, "WORK", nk_work)
    monkeypatch.setattr(nuitka_build, "RELEASE", tmp_path / "nk-default-release")
    monkeypatch.setattr(package, "WORK", py_work)
    monkeypatch.setattr(package, "RELEASE", py_release)
    monkeypatch.setattr(package, "current_target", lambda: _target())
    monkeypatch.setattr(sys, "platform", "linux")

    py_folder = py_release / _target().folder
    py_folder.mkdir(parents=True)
    (py_folder / "marker.txt").write_text("pyinstaller-untouched", encoding="utf-8")

    def fake_run_nuitka(
        _target_arg: package.Target,
        *,
        extra_data: Sequence[tuple[Path, str]] = (),
        work_root: Path | None = None,
        entry_digest: Path | None = None,
        jobs: int = 4,
    ) -> Path:
        calls.append("run_nuitka")
        assert extra_data == () and jobs in (3, 4)
        work = Path(work_root) if work_root is not None else nuitka_build.WORK
        exe = nuitka_build.built_binary(work)
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"\x7fELF-stub")
        return exe

    monkeypatch.setattr(nuitka_build, "run_nuitka", fake_run_nuitka)
    monkeypatch.chdir(tmp_path)
    rel_arg = Path("custom-release-nk")
    assert nuitka_build.build_edition(release_root=rel_arg, no_package=False, jobs=3) == 0
    folder = (tmp_path / rel_arg) / nuitka_build.folder_name(_target(), "4.3.5")
    assert folder.name.endswith("-nuitka-4.3.5-python3.12-linux-x86_64")
    assert (folder / package.exe_name()).read_bytes() == b"\x7fELF-stub"
    assert (folder.parent / f"{folder.name}.zip").is_file()
    assert py_work.exists() is False
    assert (py_folder / "marker.txt").read_text(encoding="utf-8") == "pyinstaller-untouched"
    assert not (tmp_path / "nk-default-release").exists()

    # Rebuild overwrites only the Nuitka folder; a PyInstaller sibling folder stays intact.
    py_sibling = folder.parent / _target().folder
    py_sibling.mkdir()
    (py_sibling / "keep.bin").write_bytes(b"py")
    assert nuitka_build.build_edition(release_root=folder.parent, no_package=True) == 0
    assert (py_sibling / "keep.bin").read_bytes() == b"py"

    # A failed post-build check creates zero release folders in a fresh release root.
    def bad_start(*_a: object, **_k: object) -> str:
        raise RuntimeError("--check-start failed")

    monkeypatch.setattr(package, "check_start", bad_start)
    fresh_root = tmp_path / "never-written-release"
    with pytest.raises(RuntimeError, match="--check-start failed"):
        nuitka_build.build_edition(release_root=fresh_root)
    assert not fresh_root.exists()


def test_nuitka_build_edition_extended_stages_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_input = _make_library_input(tmp_path)
    plan = package.validate_library_input(lib_input)
    calls: list[str] = []
    _patch_fast_verify(monkeypatch, calls)
    monkeypatch.setattr(nuitka_build, "WORK", tmp_path / "nk-work")
    monkeypatch.setattr(package, "WORK", tmp_path / "py-work")
    monkeypatch.setattr(package, "current_target", lambda: _target())
    monkeypatch.setattr(sys, "platform", "linux")

    seen_work: list[Path] = []
    seen_plan: list[package.LibraryBundlePlan | None] = []

    def fake_run_nuitka(
        target_arg: package.Target,
        *,
        extra_data: Sequence[tuple[Path, str]] = (),
        work_root: Path | None = None,
        entry_digest: Path | None = None,
        jobs: int = 4,
    ) -> Path:
        assert target_arg.suffix == "-extended" and target_arg.folder.endswith("-extended")
        pairs = list(extra_data)
        assert len(pairs) == 1
        stage_dir, dest = pairs[0]
        assert dest == package.LIBRARY_DEST
        assert {p.name for p in Path(stage_dir).iterdir()} == plan.expected_files
        assert work_root is not None and "nuitka-extended" in work_root.name
        seen_work.append(Path(work_root))
        exe = nuitka_build.built_binary(Path(work_root))
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"\x7fELF-ext")
        return exe

    def fake_inspect(
        _exe: Path, got_plan: package.LibraryBundlePlan | None, *, edition: str
    ) -> list[str]:
        assert edition == "extended" and got_plan == plan
        seen_plan.append(got_plan)
        return ["extended-ok"]

    monkeypatch.setattr(nuitka_build, "run_nuitka", fake_run_nuitka)
    monkeypatch.setattr(nuitka_build, "inspect_running_onefile", fake_inspect)

    out = tmp_path / "ext-release"
    assert nuitka_build.build_edition("extended", lib_input, out, no_package=True) == 0
    ext_folder = out / nuitka_build.folder_name(_target("-extended"), "4.3.5")
    assert ext_folder.is_dir() and ext_folder.name.endswith("-extended")
    assert (ext_folder / package.exe_name()).read_bytes() == b"\x7fELF-ext"
    assert seen_plan == [plan] and seen_work[0].name == "nuitka-extended"


@pytest.mark.parametrize("windows", [False, True])
def test_inspect_running_onefile_fake_child_cleanup_and_early_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    unpacked = _fake_unpacked_resources(tmp_path / "fake-unpack-source")
    killed: list[tuple[int, int]] = []
    fake_pid = 987654321

    class FakeProc:
        def __init__(self, args: list[str], **kwargs: object) -> None:
            assert ("--check-start" in args) == windows
            assert kwargs["start_new_session"] is not windows
            self.pid = fake_pid
            self.returncode: int | None = None
            env = kwargs["env"]
            assert isinstance(env, dict)
            tmp = Path(str(env["TMPDIR"]))
            dst = tmp / f"onefile_{fake_pid}_xyz"
            shutil.copytree(unpacked, dst)

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            self.returncode = 0
            return 0

    monkeypatch.setattr(subprocess, "Popen", FakeProc)
    monkeypatch.setattr(sys, "platform", "win32" if windows else "linux")
    monkeypatch.setattr(package, "run_ldd", lambda _plugin, _dirs: "")
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: killed.append((pgid, sig)), raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    exe = tmp_path / "onefile-bin"
    exe.write_bytes(b"\x7fELF")
    notes = nuitka_build.inspect_running_onefile(exe, None, edition="client", timeout_s=5)
    assert any("client clean" in n for n in notes)
    assert killed == ([] if windows else [(fake_pid, signal.SIGTERM)])

    class ExitingProc(FakeProc):
        def __init__(self, args: list[str], **kwargs: object) -> None:
            super().__init__(args, **kwargs)
            self.returncode = 1

    monkeypatch.setattr(subprocess, "Popen", ExitingProc)
    with pytest.raises(RuntimeError, match="exited before inspection"):
        nuitka_build.inspect_running_onefile(exe, None, edition="client", timeout_s=5)
    assert killed == ([] if windows else [(fake_pid, signal.SIGTERM)])


def test_windows_inspection_timeout_stops_only_its_process_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = Mock(spec=subprocess.Popen)
    proc.pid = 8765
    proc.wait.side_effect = [subprocess.TimeoutExpired("probe", 1), 0]
    proc.poll.return_value = None
    stop = Mock()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(subprocess, "run", stop)
    with pytest.raises(RuntimeError, match="timed out"):
        nuitka_build._finish_windows_check(proc, 1)
    stop.assert_called_once_with(
        [str(tmp_path / "System32" / "taskkill.exe"), "/PID", "8765", "/T", "/F"],
        capture_output=True,
        timeout=10,
        check=True,
    )
    assert proc.wait.call_count == 2


def test_onefile_inspection_requires_group_cleanup_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delattr(os, "killpg", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="process group"):
        nuitka_build.inspect_running_onefile(tmp_path / "absent", None, edition="client")


def test_s7_settings_keys_round_trip_and_invalid_fallback(tmp_path: Path) -> None:
    ini = tmp_path / "s7.ini"
    spec_ids = ("file_new_session", "file_exit")
    from protobench.application.settings.app_keys import build_registry, language_key

    registry = build_registry("en", spec_ids)
    geom = app_keys.MAIN_GEOMETRY.encode(b"\x01\x02\x03geometry")
    state = app_keys.MAIN_STATE.encode(b"\x04\x05state")
    initial = {
        FORMAT_KEY.name: str(CURRENT_FORMAT),
        "ui/language": "ru",
        "ui/theme": "ocean",
        app_keys.MAIN_GEOMETRY.name: geom,
        app_keys.MAIN_STATE.name: state,
        monitor.LAST_LAYOUT.name: "current|1|1|0|1|3|42|30|0|28",
        app_keys.PROTOCOL_COLUMNS.name: '["0:120","1:240","2:95"]',
        app_keys.SESSION_PROFILES.name: '["0123456789abcdef0123456789abcdef.json"]',
        app_keys.PROTOCOL_PATHS[0].name: "/tmp/left-protocol.json",
        app_keys.SESSION_NAMES.name: '["S1"]',
        app_keys.SESSION_CURRENT.name: "0",
    }
    ini.write_text(render_ini(initial), encoding="utf-8")
    check = check_settings_file(ini, registry.names() | {FORMAT_KEY.name}, CURRENT_FORMAT)
    assert check.format_error is None and check.dropped == ()

    settings = Settings(QSettingsStore(ini), registry)
    assert settings.get(app_keys.THEME) == "ocean"
    assert settings.get(language_key("en")) == "ru"
    assert settings.get(app_keys.MAIN_GEOMETRY) == b"\x01\x02\x03geometry"
    assert settings.get(app_keys.PROTOCOL_COLUMNS) == ("0:120", "1:240", "2:95")
    assert settings.get(app_keys.PROTOCOL_PATHS[0]) == "/tmp/left-protocol.json"

    # Invalid stored values are dropped by the pre-parser; defaults apply without crash.
    bad = dict(initial)
    bad["ui/theme"] = "not-a-theme"
    bad[app_keys.MAIN_GEOMETRY.name] = "!!!not-base64!!!"
    ini.write_text(render_ini(bad), encoding="utf-8")
    check2 = check_settings_file(ini, registry.names() | {FORMAT_KEY.name}, CURRENT_FORMAT)
    settings2 = Settings(QSettingsStore(ini), registry)
    assert settings2.get(app_keys.THEME) == app_keys.THEME.default
    assert settings2.get(app_keys.MAIN_GEOMETRY) == b""
    assert check2.format_error is None
    assert settings2.get(app_keys.PROTOCOL_COLUMNS) == ("0:120", "1:240", "2:95")
