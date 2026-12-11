"""The build tooling (``buildtools/``, ``ci.py``, ``deploy.py``): the gates must not pass on
nothing, the Linux prune must keep what is loaded at run time, the benchmark gates on both
of its numbers."""

from __future__ import annotations

import subprocess
import argparse
import json
import platform
import re
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ci  # noqa: E402
import deploy  # noqa: E402
from buildtools import bench, ci_presets, coverage_gate, mutation, package  # noqa: E402

pytestmark = pytest.mark.unit


# ----- F10: prune_linux, the platform plugin and the lazy modules --------------------------
HID = "hid.cpython-312-x86_64-linux-gnu.so"


def synthetic_tree(
    root: Path, needs: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
) -> Path:
    """A release folder of empty files; ``needs`` gives the DT_NEEDED names per file name."""
    folder = root / "release"
    internal = folder / "_internal"
    (internal / "lib-dynload").mkdir(parents=True)
    names = [
        package.NAME,
        "_internal/lib-dynload/_ssl.cpython-312-x86_64-linux-gnu.so",
        f"_internal/{HID}",
        "_internal/_speedups.abi3.so",
        "_internal/libusb-1.0.so.0",
        "_internal/libNeeded.so.1",
        "_internal/libOnlyHid.so.2",
        "_internal/libUnneeded.so.3",
        "_internal/libQt6Core.so.6",
    ]
    for name in names:
        (folder / name).write_bytes(b"\x7fELF")
    monkeypatch.setattr(package, "is_elf", lambda p: p.is_file() and not p.is_symlink())
    monkeypatch.setattr(package, "needed_libraries", lambda p: needs.get(p.name, []))
    return folder


def kept(folder: Path) -> set[str]:
    return {p.name for p in (folder / "_internal").iterdir()}


def test_prune_keeps_top_level_extension_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """hidapi's module sits at the top of ``_internal``; nothing links to it."""
    folder = synthetic_tree(tmp_path, {HID: ["libOnlyHid.so.2"]}, monkeypatch)
    removed = package.prune_linux(folder)
    assert HID in kept(folder), removed
    assert "_speedups.abi3.so" in kept(folder)
    assert "libOnlyHid.so.2" in kept(folder)  # needed by a kept extension module


def test_prune_keeps_ctypes_loaded_libraries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pyusb loads libusb with ctypes, so no ELF file lists it as needed."""
    folder = synthetic_tree(tmp_path, {}, monkeypatch)
    removed = package.prune_linux(folder)
    assert "libusb-1.0.so.0" in kept(folder), removed


def test_prune_still_drops_what_nothing_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = synthetic_tree(tmp_path, {package.NAME: ["libNeeded.so.1"]}, monkeypatch)
    removed = package.prune_linux(folder)
    assert removed == ["libOnlyHid.so.2", "libUnneeded.so.3"]
    assert {"libNeeded.so.1", "libQt6Core.so.6"} <= kept(folder)


def test_ctypes_libraries_are_documented_prefixes() -> None:
    assert package.CTYPES_LIBRARIES == ("libusb-1.0.so",)


LDD_OK = (
    "\tlibQt6Core.so.6 => /x/_internal/libQt6Core.so.6 (0x1)\n\tlibc.so.6 => /lib/libc.so.6 (0x2)\n"
)
LDD_BAD = LDD_OK + "\tlibxcb-cursor.so.0 => not found\n\tlibfoo.so.1 => not found\n"


def make_plugin(root: Path) -> Path:
    folder = root / "release"
    plugins = folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms"
    plugins.mkdir(parents=True)
    (plugins / "libqxcb.so").write_bytes(b"\x7fELF")
    (folder / "_internal" / "PySide6" / "Qt" / "lib").mkdir()
    (folder / "_internal" / "PySide6" / "Qt" / "lib" / "libQt6Core.so.6").write_bytes(b"x")
    (folder / "_internal" / "libX.so.1").write_bytes(b"x")
    return folder


def test_missing_libraries_parses_ldd() -> None:
    assert package.missing_libraries(LDD_OK) == []
    assert package.missing_libraries(LDD_BAD) == ["libxcb-cursor.so.0", "libfoo.so.1"]


def test_platform_plugin_check_fails_on_a_missing_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make_plugin(tmp_path)
    seen: list[list[Path]] = []

    def fake(plugin: Path, dirs: list[Path]) -> str:
        seen.append(dirs)
        return LDD_BAD

    monkeypatch.setattr(package, "run_ldd", fake)
    with pytest.raises(RuntimeError, match=r"libxcb-cursor\.so\.0"):
        package.check_platform_plugin(folder)
    internal = folder / "_internal"
    assert internal in seen[0] and internal / "PySide6" / "Qt" / "lib" in seen[0]


def test_platform_plugin_check_passes_and_demands_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make_plugin(tmp_path)
    monkeypatch.setattr(package, "run_ldd", lambda plugin, dirs: LDD_OK)
    package.check_platform_plugin(folder)
    (folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms" / "libqxcb.so").unlink()
    with pytest.raises(RuntimeError, match="libqxcb"):
        package.check_platform_plugin(folder)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ldd")
def test_run_ldd_reports_a_real_missing_library(tmp_path: Path) -> None:
    """The real ``ldd`` on the interpreter lists the C library."""
    if shutil.which("ldd") is None:
        pytest.skip("no ldd")
    out = package.run_ldd(Path(sys.executable).resolve(), [tmp_path])
    assert "libc.so" in out


def test_lazy_problems_are_strict() -> None:
    problems, notes = package.lazy_problems(
        ("pyqtgraph", "serial", "usb", "psutil", "extra"),
        hidden=("serial.tools.list_ports", "psutil"),
        elsewhere=("serial.tools.list_ports", "psutil", "usb"),
        bundled={"serial", "serial.tools", "psutil"},
    )
    assert problems == [
        "extra: a lazy module without a hidden import",
        "serial.tools.list_ports: MISSING from the program",  # dotted names are checked
    ]
    text = " ".join(notes)
    assert "pyqtgraph: a later milestone" in text
    assert "usb: not used on this platform" in text
    assert "psutil: in the program" in text


def test_lazy_problems_pass_a_complete_build() -> None:
    problems, _ = package.lazy_problems(
        ("serial", "psutil"),
        hidden=("serial.tools.list_ports", "psutil"),
        elsewhere=(),
        bundled={"serial", "serial.tools", "serial.tools.list_ports", "psutil"},
    )
    assert problems == []


@pytest.mark.parametrize(("platform", "usb"), [("linux", False), ("win32", True), ("darwin", True)])
def test_hidden_imports_per_platform(platform: str, usb: bool) -> None:
    found = package.hidden_imports(platform)
    assert set(package.HIDDEN_IMPORTS) <= set(found)
    assert ("usb" in found) is usb


def test_check_lazy_modules_fails_a_build_without_a_hidden_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = synthetic_tree(tmp_path, {}, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(package, "pyz_module_names", lambda exe: {"psutil"})
    with pytest.raises(RuntimeError, match="serial.tools.list_ports: MISSING"):
        package.check_lazy_modules(folder)
    monkeypatch.setattr(
        package, "pyz_module_names", lambda exe: {"psutil", "serial.tools.list_ports"}
    )
    assert "psutil: in the program" in package.check_lazy_modules(folder)


def test_bundled_modules_reads_folders_extensions_and_the_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = synthetic_tree(tmp_path, {}, monkeypatch)
    (folder / "_internal" / "numpy" / "core").mkdir(parents=True)
    (folder / "_internal" / "numpy" / "core" / "_m.cpython-312-x86_64-linux-gnu.so").touch()
    monkeypatch.setattr(package, "pyz_module_names", lambda exe: {"yaml.loader"})
    found = package.bundled_modules(folder)
    assert {"numpy", "numpy.core", "numpy.core._m", "hid", "_speedups"} <= found
    assert {"yaml", "yaml.loader"} <= found  # parents of archive names too


def test_pyz_module_names_of_a_real_archive(tmp_path: Path) -> None:
    """A PYZ written by PyInstaller, read back the way the build check reads the program."""
    writers = pytest.importorskip("PyInstaller.archive.writers")
    code = compile("x = 1", "m.py", "exec")
    pyz = tmp_path / "PYZ.pyz"
    writers.ZlibArchiveWriter(str(pyz), [("yaml", "yaml/__init__.py", "PYMODULE")], {"yaml": code})
    assert package.pyz_names(pyz) == {"yaml"}


# ----- F12 / M24: gates ----------------------------------------------------------------------
def test_mutation_score_of_nothing_is_not_a_pass() -> None:
    assert mutation.score({}) == (0.0, 0, 0)
    code, text = mutation.verdict({"total": 0}, 60.0)
    assert code == 1 and "no mutant" in text
    assert mutation.verdict({}, 60.0)[0] == 1


def test_mutation_counts_no_tests_as_survived() -> None:
    stats = {"killed": 6, "survived": 0, "no_tests": 4, "total": 10}
    assert mutation.score(stats) == (60.0, 6, 10)
    assert mutation.verdict(stats, 61.0)[0] == 1
    assert mutation.verdict(stats, 60.0)[0] == 0


def report_of(files: dict[str, tuple[int, int]]) -> dict[str, object]:
    return {
        "files": {
            path: {"summary": {"num_statements": n, "covered_lines": hit}}
            for path, (n, hit) in files.items()
        }
    }


def test_coverage_gate_fails_a_layer_without_statements() -> None:
    only_core = report_of({"src/protobench/domain/x.py": (100, 100)})
    lines = coverage_gate.check(only_core)
    assert any(ln.startswith("FAIL presentation") and "no statements" in ln for ln in lines)
    assert any(ln.startswith("ok") and "core" in ln for ln in lines)
    empty = coverage_gate.check(report_of({}), "linux")
    assert empty != [] and all(ln.startswith("FAIL") for ln in empty)


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_coverage_gate_measures_os_only_modules_on_their_own_os(platform: str) -> None:
    """The Linux sysfs readers are measured on Linux: elsewhere they are left out of the
    tally (their fake trees cannot exist there) and the gate says so."""
    report = report_of(
        {
            "src/protobench/domain/x.py": (100, 100),
            "src/protobench/infrastructure/discovery/usb_linux.py": (100, 0),
            "src/protobench/presentation/y.py": (10, 10),
        }
    )
    lines = coverage_gate.check(report, platform)
    on_linux = platform == "linux"
    assert any(ln.startswith("FAIL core") for ln in lines) is on_linux
    noted = [ln for ln in lines if ln.startswith(f"not measured on {platform}")]
    assert (noted == []) is on_linux
    assert on_linux or any(ln.endswith("discovery/usb_linux.py") for ln in noted)


def test_coverage_gate_passes_both_layers_with_statements() -> None:
    both = report_of(
        {"src/protobench/domain/x.py": (100, 100), "src/protobench/presentation/y.py": (10, 10)}
    )
    assert not any(ln.startswith("FAIL") for ln in coverage_gate.check(both))


@pytest.mark.parametrize(
    ("path", "layer"),
    [
        ("src/protobench/presentation/x.py", "presentation"),
        ("src/protobench/app.py", "presentation"),
        ("src/protobench/domain/x.py", "core"),
        ("/home/u/protobench/src/protobench/presentation/x.py", "presentation"),
        ("/home/u/protobench/src/protobench/domain/x.py", "core"),
        ("C:\\work\\protobench\\src\\protobench\\presentation\\x.py", "presentation"),
        ("/home/u/protobench/src/protobench/__main__.py", "presentation"),
        ("/home/u/protobench/src/protobench/lazy.py", "core"),
    ],
)
def test_layer_of_relative_and_absolute_paths(path: str, layer: str) -> None:
    assert coverage_gate.layer_of(path) == layer


def make_args(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(**kw)


def test_coverage_stage_reruns_the_tests_when_the_test_stage_is_not_in_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coverage.json left by an older run must not pass the gate."""
    report = tmp_path / "coverage.json"
    report.write_text("{}", "utf-8")  # stale
    monkeypatch.setattr(ci, "COVERAGE_JSON", report)
    calls: list[str] = []

    def fake_test(args: argparse.Namespace, stages: Sequence[str]) -> bool:
        calls.append("test")
        return True

    monkeypatch.setattr(ci, "stage_test", fake_test)

    def fake_run(cmd: Sequence[str], *a: object, **k: object) -> bool:
        calls.append("gate")
        return True

    monkeypatch.setattr(ci, "run", fake_run)
    assert ci.stage_coverage(make_args(), ["coverage"])
    assert calls == ["test", "gate"]
    calls.clear()
    assert ci.stage_coverage(make_args(), ["test", "coverage"])
    assert calls == ["gate"]  # the test stage of this run produced the data


def test_coverage_stage_fails_when_the_report_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci, "COVERAGE_JSON", tmp_path / "none.json")
    monkeypatch.setattr(ci, "stage_test", lambda a, s: True)
    monkeypatch.setattr(ci, "run", lambda *a, **k: True)
    assert not ci.stage_coverage(make_args(), ["test", "coverage"])


# ----- M14: the benchmark gates on both numbers -------------------------------------------
def sample(paint: float, over: float, ref: float = 100.0) -> bench.Sample:
    return bench.Sample("t", paint, ref + over, ref)


HISTORY = [sample(100.0, 200.0) for _ in range(5)]


def test_regressed_metrics_names_each_slow_number() -> None:
    assert bench.regressed_metrics(sample(100.0, 200.0), HISTORY) == []
    assert bench.regressed_metrics(sample(100.0, 301.0), HISTORY) == ["over_reference_ms"]
    assert bench.regressed_metrics(sample(151.0, 200.0), HISTORY) == ["first_paint_ms"]
    assert len(bench.regressed_metrics(sample(151.0, 301.0), HISTORY)) == 2
    assert not bench.regressed(sample(100.0, 200.0), HISTORY)
    assert bench.regressed(sample(100.0, 301.0), HISTORY)
    assert bench.regressed_metrics(sample(1e6, 1e6), []) == []


def test_over_reference_without_a_positive_base_is_not_gated() -> None:
    """Wall time within noise of the reference gives a base near zero: no verdict from it."""
    quiet = [sample(100.0, -5.0) for _ in range(5)]
    assert bench.regressed_metrics(sample(100.0, 50.0), quiet) == []


def test_regression_needs_the_repeat_to_confirm_the_same_metric() -> None:
    slow = sample(100.0, 400.0)
    assert bench.regression(slow, HISTORY, lambda: sample(100.0, 200.0)) == []
    again = bench.regression(slow, HISTORY, lambda: sample(100.0, 390.0))
    assert len(again) == 1 and "over reference" in again[0]
    assert bench.regression(slow, HISTORY, lambda: sample(500.0, 200.0)) == []
    fine = sample(100.0, 200.0)

    def never() -> bench.Sample:
        raise AssertionError("no repeat without a first suspicion")

    assert bench.regression(fine, HISTORY, never) == []


def test_old_history_lines_still_load(tmp_path: Path) -> None:
    path = tmp_path / "h.jsonl"
    full = {"when": "a", "first_paint_ms": 90.0, "wall_ms": 300.0, "reference_ms": 100.0}
    path.write_text(
        "\n".join(
            [
                json.dumps(full),
                json.dumps({"when": "b", "first_paint_ms": 95.0}),  # no wall / reference
                json.dumps({**full, "over_reference_ms": 1.0, "extra": 1}),
                "not json",
            ]
        ),
        "utf-8",
    )
    history = bench.load_history(path)
    assert [s.first_paint_ms for s in history] == [90.0, 95.0, 90.0]
    assert bench.regressed_metrics(sample(100.0, 200.0), history) == []
    # the line without wall time does not drag the over-reference median
    assert bench.regressed_metrics(sample(100.0, 301.0), history) == ["over_reference_ms"]


# ----- M17: the AppImage start check keeps its temporary files under build/ ---------------
def test_check_appimage_uses_its_own_tmpdir_and_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(package, "BUILD", tmp_path)
    seen: list[dict[str, str]] = []

    def fake_check(command: list[str], env_extra: dict[str, str] | None = None) -> str:
        env = env_extra or {}
        seen.append(env)
        scratch = Path(env["TMPDIR"])
        assert scratch.is_dir() and scratch.parent == tmp_path
        (scratch / "appimage_extracted_x").mkdir()
        return "CHECK-START OK"

    monkeypatch.setattr(package, "check_start", fake_check)
    assert deploy.check_appimage(tmp_path / "x.AppImage") == "CHECK-START OK"
    assert seen[0]["APPIMAGE_EXTRACT_AND_RUN"] == "1"
    assert not Path(seen[0]["TMPDIR"]).exists()


def test_check_appimage_removes_its_tmpdir_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(package, "BUILD", tmp_path)
    used: list[str] = []

    def failing(command: list[str], env_extra: dict[str, str] | None = None) -> str:
        used.append((env_extra or {})["TMPDIR"])
        (Path(used[0]) / "appimage_extracted_x").mkdir()
        raise RuntimeError("--check-start failed")

    monkeypatch.setattr(package, "check_start", failing)
    with pytest.raises(RuntimeError):
        deploy.check_appimage(tmp_path / "x.AppImage")
    assert not Path(used[0]).exists()


def test_appimage_scratch_is_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(package, "BUILD", tmp_path)
    seen: list[Path] = []
    with pytest.raises(ValueError), package.appimage_scratch() as scratch:
        assert scratch.is_dir() and scratch.parent == tmp_path
        (scratch / "appimage_extracted_y").mkdir()
        seen.append(scratch)
        raise ValueError
    assert not seen[0].exists()


def test_mutation_stage_fails_when_mutmut_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """mutmut exits 1 when its clean test run fails; the statistics it would then export
    come from an earlier run and must not pass the stage."""
    calls: list[list[str]] = []

    class Done:
        def __init__(self, code: int) -> None:
            self.returncode = code

    def fake_run(command: list[str], **_kwargs: object) -> Done:
        calls.append(command)
        return Done(1 if command[-1] == "run" else 0)

    old = tmp_path / "mutants"
    (old / "src").mkdir(parents=True)
    monkeypatch.setattr(mutation, "MUTANTS", old)
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert mutation.main([]) == 1
    assert [c[-1] for c in calls] == ["run"]
    assert not old.exists(), "every run starts from a fresh copy of the sources"


# ----- ci.py on every OS -----------------------------------------------------------------
def test_console_script_is_found_beside_the_interpreter_with_its_os_suffix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows installs console scripts as ``Scripts\\name.exe``: the bare name beside the
    interpreter does not exist there, and PATH may hold another copy or none."""
    scripts = tmp_path / "env-bin"
    scripts.mkdir()
    suffix = ".exe" if sys.platform == "win32" else ""
    tool = scripts / f"lint-imports{suffix}"
    tool.write_bytes(b"")
    tool.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(scripts / f"python{suffix}"))
    found = ci.console_script("lint-imports")
    assert Path(found).resolve() == tool.resolve()
    assert ci.console_script("no-such-tool-here") == "no-such-tool-here"


def test_lint_stage_runs_import_linter_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(cmd: Sequence[str], *_a: object, **_k: object) -> bool:
        calls.append(list(cmd))
        return True

    monkeypatch.setattr(ci, "console_script", lambda name: f"/env/{name}")
    monkeypatch.setattr(ci, "run", fake_run)
    assert ci.stage_lint(make_args(), ["lint"])
    assert calls[-1] == ["/env/lint-imports"]


@pytest.mark.parametrize(
    ("platform", "runs"), [("win32", False), ("linux", True), ("darwin", True)]
)
def test_mutation_is_skipped_with_its_reason_where_it_cannot_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], platform: str, runs: bool
) -> None:
    """A stage this OS cannot run is skipped, never failed or dropped silently: its reason
    is printed at the stage and in the summary, and the other stages still run. With
    ``--allow-os-skip`` the run passes and names what was not checked."""
    ran = fake_stages(monkeypatch, "lint", "mutation")
    assert ci.run_stages(make_args(allow_os_skip=True), ["lint", "mutation"], platform) == 0
    out = capsys.readouterr().out
    assert ran == (["lint", "mutation"] if runs else ["lint"])
    assert ("os.fork" in out) is not runs
    assert (f"-- stage mutation SKIPPED on {platform}" in out) is not runs
    assert (f"skipped on {platform}: mutation" in out) is not runs
    assert (f"not checked on {platform} (--allow-os-skip): mutation" in out) is not runs
    assert out.rstrip().endswith("CI OK")


def fake_stages(monkeypatch: pytest.MonkeyPatch, *names: str) -> list[str]:
    """Replace the stages ``names`` by fakes that pass; return the list of those that ran."""
    ran: list[str] = []

    def stage(name: str) -> Callable[[argparse.Namespace, Sequence[str]], bool]:
        def fake(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
            ran.append(name)
            return True

        return fake

    for name in names:
        monkeypatch.setitem(ci.STAGE_FUNCS, name, stage(name))
    return ran


@pytest.mark.parametrize("stages", [["lint", "mutation"], ["mutation"]])
def test_a_selected_stage_skipped_for_the_os_leaves_the_run_incomplete(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stages: list[str]
) -> None:
    """Without ``--allow-os-skip`` a run that could not check a stage it was asked for does
    not pass, also when that stage was the only one: the exit code says so, not only the
    output."""
    ran = fake_stages(monkeypatch, "lint", "mutation")
    assert ci.run_stages(make_args(allow_os_skip=False), stages, "win32") == ci.INCOMPLETE_EXIT
    out = capsys.readouterr().out
    assert ran == [s for s in stages if s != "mutation"]
    assert "CI OK" not in out
    assert out.rstrip().splitlines()[-1].startswith("CI INCOMPLETE: not checked on win32: mutation")


def test_only_os_skipped_stages_pass_with_allow_os_skip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = fake_stages(monkeypatch, "mutation")
    assert ci.run_stages(make_args(allow_os_skip=True), ["mutation"], "win32") == 0
    out = capsys.readouterr().out
    assert ran == []
    assert "stages: none" in out
    assert "not checked on win32 (--allow-os-skip): mutation" in out
    assert out.rstrip().endswith("CI OK")


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_a_run_without_os_skips_passes_without_allow_os_skip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], platform: str
) -> None:
    ran = fake_stages(monkeypatch, "lint", "mutation")
    assert ci.run_stages(make_args(allow_os_skip=False), ["lint", "mutation"], platform) == 0
    out = capsys.readouterr().out
    assert ran == ["lint", "mutation"]
    assert "not checked" not in out and "CI INCOMPLETE" not in out
    assert out.rstrip().endswith("CI OK")


def test_an_empty_stage_selection_is_an_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The skip flags may leave nothing to run: that is an error, never ``CI OK``."""
    monkeypatch.setattr(ci, "enter_venv", lambda *_a: None)
    ran = fake_stages(monkeypatch, "mutation")
    assert ci.main(["--stages", "mutation", "--skip-mutation"]) == 2
    out = capsys.readouterr().out
    assert ran == []
    assert "CI FAILED: no stages selected" in out
    assert "CI OK" not in out


@pytest.mark.parametrize(
    "argv",
    [
        ["--allow-os-skip"],
        ["--preset", "gate", "--allow-os-skip"],
        ["--preset", "full", "--allow-os-skip"],
    ],
)
def test_allow_os_skip_goes_with_a_preset(argv: list[str]) -> None:
    flags, name = ci_presets.expand(argv, ci_presets.load(ci.PRESETS_FILE))
    assert name in {"gate", "full"}
    assert flags[-1] == "--allow-os-skip"
    assert ci.build_parser().parse_args(flags).allow_os_skip


def test_only_mutation_depends_on_the_os() -> None:
    assert [s for s in ci.STAGES if ci.unavailable_reason(s, "win32")] == ["mutation"]
    assert not [s for s in ci.STAGES if ci.unavailable_reason(s, "linux")]


# ----- checksum throughput is recorded beside the start time ------------------------------
def test_checksum_throughput_is_measured_and_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rates = bench.measure_checksums(size=4096)
    assert set(rates) == {*bench.CHECKSUM_CASES, "escape/HDLC"}
    assert all(rate > 0 for rate in rates.values())
    monkeypatch.setattr(bench, "HISTORY_DIR", tmp_path)
    path = bench.record_checksums({"CRC-16/MODBUS": 1.5}, host="pc/1")
    assert path == tmp_path / "pc_1-checksums.jsonl"
    bench.record_checksums({"CRC-16/MODBUS": 2.5}, host="pc/1")
    lines = [json.loads(x) for x in path.read_text("utf-8").splitlines()]
    assert [x["CRC-16/MODBUS"] for x in lines] == [1.5, 2.5]
    assert all("when" in x for x in lines)


UTC_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def test_every_bench_line_names_the_python_the_commit_and_a_utc_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bench, "HISTORY_DIR", tmp_path)
    checksums = bench.record_checksums({"SUM8": 9.0}, host="pc")
    start = tmp_path / "pc.jsonl"
    bench.record_sample(bench.Sample(bench.utc_now(), 10.0, 300.0, 200.0), start)
    head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    for path in (checksums, start):
        (line,) = [json.loads(x) for x in path.read_text("utf-8").splitlines()]
        assert line["python"] == platform.python_version()
        assert line["commit"] == head and head
        assert UTC_TIME.fullmatch(line["when"]), line["when"]
    assert bench.load_history(start)[0].first_paint_ms == 10.0


def test_the_commit_is_empty_when_git_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError("git")

    monkeypatch.setattr(subprocess, "run", missing)
    assert bench.commit() == ""

    def failing(cmd: list[str], **_kwargs: object) -> object:
        raise subprocess.CalledProcessError(128, cmd)

    monkeypatch.setattr(subprocess, "run", failing)
    assert bench.provenance()["commit"] == ""
