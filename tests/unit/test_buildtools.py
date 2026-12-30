"""The build tooling (``buildtools/``, ``ci.py``, ``deploy.py``): the gates must not pass on
nothing, the Linux prune must keep what is loaded at run time, the benchmark gates on both
of its numbers."""

from __future__ import annotations

import argparse
import importlib
import json
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ci  # noqa: E402
import deploy  # noqa: E402
from buildtools import bench, ci_presets, coverage_gate, frozen_serial_smoke, mutation, package  # noqa: E402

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
    monkeypatch.setattr(package, "needed_libraries", lambda path: [])
    package.check_platform_plugin(folder)
    (folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms" / "libqxcb.so").unlink()
    with pytest.raises(RuntimeError, match="libqxcb"):
        package.check_platform_plugin(folder)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ldd")
def test_run_ldd_reports_a_library_that_is_really_missing(tmp_path: Path) -> None:
    """A shared library linked against another one, which is then deleted: the real ``ldd``
    lists it as ``not found`` and ``missing_libraries`` names it."""
    if shutil.which("ldd") is None or shutil.which("gcc") is None:
        pytest.skip("no ldd or gcc")
    (tmp_path / "dep.c").write_text("int dep(void) { return 1; }\n", "utf-8")
    (tmp_path / "a.c").write_text("int dep(void);\nint a(void) { return dep(); }\n", "utf-8")
    shared = ["gcc", "-shared", "-fPIC"]
    subprocess.run([*shared, "-o", "libmissingdep.so", "dep.c"], cwd=tmp_path, check=True)
    subprocess.run(
        [*shared, "-o", "liba.so", "a.c", "-L.", "-lmissingdep"], cwd=tmp_path, check=True
    )
    (tmp_path / "libmissingdep.so").unlink()
    out = package.run_ldd(tmp_path / "liba.so", [tmp_path])
    assert package.missing_libraries(out) == ["libmissingdep.so"]


def test_lazy_problems_are_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(package, "NOT_SHIPPED_YET", ("future_module",))
    problems, notes = package.lazy_problems(
        ("future_module", "pyqtgraph", "numpy", "serial", "usb", "psutil", "extra"),
        hidden=("serial.tools.list_ports", "psutil", "pyqtgraph", "numpy"),
        elsewhere=("serial.tools.list_ports", "psutil", "usb", "pyqtgraph", "numpy"),
        bundled={"serial", "serial.tools", "psutil", "pyqtgraph", "numpy"},
    )
    assert problems == [
        "extra: a lazy module without a hidden import",
        "serial.tools.list_ports: MISSING from the program",  # dotted names are checked
    ]
    text = " ".join(notes)
    assert "future_module: a later milestone" in text
    assert "usb: not used on this platform" in text
    assert "psutil: in the program" in text
    assert "pyqtgraph: in the program" in text
    assert "numpy: in the program" in text


def test_lazy_problems_pass_a_complete_build() -> None:
    problems, _ = package.lazy_problems(
        ("serial", "psutil"),
        hidden=("serial.tools.list_ports", "psutil"),
        elsewhere=(),
        bundled={"serial", "serial.tools", "serial.tools.list_ports", "psutil"},
    )
    assert problems == []


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_hidden_imports_per_platform(platform: str) -> None:
    found = package.hidden_imports(platform)
    assert set(package.HIDDEN_IMPORTS) <= set(found)
    assert {"usb", "usb.backend.libusb1", "libusb_package"} <= set(found)
    assert ("hid" in found) is (not platform.startswith("linux"))


def test_check_lazy_modules_fails_a_build_without_a_hidden_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = synthetic_tree(tmp_path, {}, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(package, "pyz_module_names", lambda exe: {"psutil"})
    with pytest.raises(RuntimeError, match="serial.tools.list_ports: MISSING"):
        package.check_lazy_modules(folder)
    monkeypatch.setattr(
        package,
        "pyz_module_names",
        lambda exe: set(package.hidden_imports(sys.platform)),
    )
    notes = package.check_lazy_modules(folder)
    assert "psutil: in the program" in notes
    assert "pyqtgraph: in the program" in notes
    assert "numpy: in the program" in notes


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
            path: {
                "summary": {
                    "num_statements": n,
                    "covered_lines": hit,
                    "num_branches": 10,
                    "covered_branches": 10,
                }
            }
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
@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("win32", "AMD64", "cpython-3.12-windows-x86_64"),
        ("win32", "x86_64", "cpython-3.12-windows-x86_64"),
        ("win32", "ARM64", "3.12"),
        ("linux", "x86_64", "3.12"),
    ],
)
def test_new_venv_uses_a_compatible_uv_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system: str, machine: str, expected: str
) -> None:
    """A managed x86 Python can outrank the installed x64 Python but has no Qt wheel."""
    calls: list[list[str]] = []

    def capture(cmd: Sequence[str]) -> bool:
        calls.append(list(cmd))
        return False

    monkeypatch.setattr(ci, "inside", lambda: False)
    monkeypatch.setattr(ci, "venv_python", lambda: tmp_path / "missing")
    monkeypatch.setattr(shutil, "which", lambda _: "uv")
    monkeypatch.setattr(ci, "run", capture)
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    assert ci.enter_venv([], ci.build_parser().parse_args([])) == 1
    assert calls == [["uv", "venv", "--python", expected, str(ci.VENV)]]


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


@pytest.mark.parametrize("argv", [["--stages", "list"], ["--stages=list", "--recreate-venv"]])
def test_list_stages_is_ordered_and_never_installs(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ci, "enter_venv", lambda *_: pytest.fail("unexpected venv change"))
    assert ci.main(argv) == 0
    out = capsys.readouterr().out
    rows = [line.split() for line in out.splitlines() if line.startswith("  ")]
    assert [row[0] for row in rows] == list(ci.STAGES)
    assert all(len(row) > 2 for row in rows)
    assert ("unavailable" in out) == (ci.unavailable_reason("mutation") is not None)


def test_ci_flag_help_and_examples(capsys: pytest.CaptureFixture[str]) -> None:
    for action in ci.build_parser()._actions:
        flag = action.option_strings[-1]
        if flag == "--help":
            continue
        assert ci.main([flag, "--help"]) == 0
        out = capsys.readouterr().out
        assert flag in out and f"python ci.py {flag}" in out
    with pytest.raises(SystemExit) as result:
        ci.main(["--help"])
    assert result.value.code == 0
    out = capsys.readouterr().out
    assert "python ci.py --stages list" in out
    assert "python ci.py --preset quick" in out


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


# ----- R15: a library of the folder must not lean on the build computer --------------------
def ldd_text(folder: Path, inside: dict[str, str], outside: dict[str, str]) -> str:
    """``ldd`` output: ``inside`` names to files below ``folder``, ``outside`` names to paths."""
    lines = [f"\t{name} => {folder / rel} (0x1)" for name, rel in inside.items()]
    lines += [f"\t{name} => {path} (0x2)" for name, path in outside.items()]
    return "\n".join(lines) + "\n"


def folder_with_libraries(root: Path) -> Path:
    folder = root / "release"
    (folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms").mkdir(parents=True)
    for rel in ("PySide6/Qt/plugins/platforms/libqxcb.so", "libA.so.1", "libB.so.2"):
        (folder / "_internal" / rel).write_bytes(b"x")
    return folder


NEEDS = {
    "libqxcb.so": ["libA.so.1", "libc.so.6"],
    "libA.so.1": ["libB.so.2", "libhost-only.so.3"],
    "libB.so.2": ["libxcb.so.1"],
}


def test_ldd_paths_reads_libraries_the_loader_and_not_found() -> None:
    out = (
        "\tlinux-vdso.so.1 (0x1)\n\tlibA.so.1 => /x/libA.so.1 (0x2)\n"
        "\tlibgone.so.4 => not found\n\t/lib64/ld-linux-x86-64.so.2 (0x3)\n"
    )
    assert package.ldd_paths(out) == {
        "libA.so.1": "/x/libA.so.1",
        "libgone.so.4": None,
        "ld-linux-x86-64.so.2": "/lib64/ld-linux-x86-64.so.2",
    }


def test_host_libraries_needed_names_a_host_library_a_folder_library_needs(
    tmp_path: Path,
) -> None:
    folder = folder_with_libraries(tmp_path)
    plugin = folder / "_internal/PySide6/Qt/plugins/platforms/libqxcb.so"
    out = ldd_text(
        folder,
        {"libA.so.1": "_internal/libA.so.1", "libB.so.2": "_internal/libB.so.2"},
        {
            "libc.so.6": "/lib/libc.so.6",
            "libxcb.so.1": "/usr/lib/libxcb.so.1",
            "libhost-only.so.3": "/usr/lib/libhost-only.so.3",
        },
    )
    inside: list[str] = []

    def needed(path: Path) -> list[str]:
        inside.append(path.name)
        return NEEDS[path.name]

    allowed = {"libc.so.6", "libxcb.so.1"}
    problems = package.host_libraries_needed(folder, plugin, out, needed, allowed.__contains__)
    assert len(problems) == 1
    assert "libhost-only.so.3" in problems[0] and "libA.so.1" in problems[0]
    assert sorted(inside) == ["libA.so.1", "libB.so.2", "libqxcb.so"]  # the walk is deep


def test_host_libraries_needed_follows_nothing_outside_and_ignores_not_found(
    tmp_path: Path,
) -> None:
    folder = folder_with_libraries(tmp_path)
    plugin = folder / "_internal/PySide6/Qt/plugins/platforms/libqxcb.so"
    out = ldd_text(
        folder,
        {"libA.so.1": "_internal/libA.so.1", "libB.so.2": "_internal/libB.so.2"},
        {"libc.so.6": "/lib/libc.so.6", "libxcb.so.1": "/usr/lib/libxcb.so.1"},
    )
    out += "\tlibhost-only.so.3 => not found\n"

    def needed(path: Path) -> list[str]:
        assert folder.resolve() in path.parents, f"{path} is outside the folder"
        return NEEDS[path.name]

    allowed = {"libc.so.6", "libxcb.so.1"}
    assert package.host_libraries_needed(folder, plugin, out, needed, allowed.__contains__) == []


def test_host_library_prefixes_do_not_depend_on_pyinstallers_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dylib = pytest.importorskip("PyInstaller.depend.dylib")
    monkeypatch.setattr(dylib.exclude_list, "check_library", lambda _name: False)
    for name in ("libdbus-1.so.3", "libsystemd.so.0", "libXau.so.6", "libgnutls.so.30"):
        assert package.is_host_library(name), name
    assert package.is_host_library("ld-linux-x86-64.so.2")
    assert not package.is_host_library("libfoo.so.1")


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="PyInstaller shared-library rules are Linux-specific",
)
def test_is_host_library_takes_pyinstallers_list_the_loader_and_the_host_prefixes() -> None:
    pytest.importorskip("PyInstaller")
    for name in ("libc.so.6", "libxcb.so.1", "libGL.so.1", "ld-linux-x86-64.so.2"):
        assert package.is_host_library(name), name
    for name in ("libdbus-1.so.3", "libsystemd.so.0", "libXau.so.6", "libgnutls.so.30"):
        assert package.is_host_library(name), name
    for name in ("libfoo.so.1", "libxkbcommon.so.0", "libz.so.1"):
        assert not package.is_host_library(name), name


def test_platform_plugin_check_fails_on_a_host_library_a_folder_library_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PyInstaller")
    if not sys.platform.startswith("linux"):
        allowed = {"libc.so.6", "libxcb.so.1"}
        monkeypatch.setattr(package, "is_host_library", allowed.__contains__)
    folder = folder_with_libraries(tmp_path)
    plugin = folder / "_internal/PySide6/Qt/plugins/platforms/libqxcb.so"
    out = ldd_text(
        folder,
        {"libA.so.1": "_internal/libA.so.1", "libB.so.2": "_internal/libB.so.2"},
        {
            "libc.so.6": "/lib/libc.so.6",
            "libxcb.so.1": "/usr/lib/libxcb.so.1",
            "libhost-only.so.3": "/usr/lib/libhost-only.so.3",
        },
    )
    monkeypatch.setattr(package, "run_ldd", lambda path, dirs: out)
    monkeypatch.setattr(package, "needed_libraries", lambda path: NEEDS[path.name])
    with pytest.raises(RuntimeError, match=r"libhost-only\.so\.3.*libA\.so\.1"):
        package.check_platform_plugin(folder)
    needs_ok = dict(NEEDS, **{"libA.so.1": ["libB.so.2"]})
    monkeypatch.setattr(package, "needed_libraries", lambda path: needs_ok[path.name])
    package.check_platform_plugin(folder)
    assert plugin.is_file()


def test_platform_plugin_check_covers_the_wayland_plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("PyInstaller")
    if not sys.platform.startswith("linux"):
        allowed = {"libc.so.6", "libxcb.so.1"}
        monkeypatch.setattr(package, "is_host_library", allowed.__contains__)
    folder = folder_with_libraries(tmp_path)
    platforms = folder / "_internal" / "PySide6" / "Qt" / "plugins" / "platforms"
    (platforms / "libqwayland-egl.so").write_bytes(b"x")
    (platforms / "libqoffscreen.so").write_bytes(b"x")  # not checked
    ran: list[str] = []

    def fake_ldd(path: Path, dirs: list[Path]) -> str:
        ran.append(path.name)
        inside = {"libA.so.1": "_internal/libA.so.1"}
        return ldd_text(folder, inside, {"libc.so.6": "/lib/libc.so.6"})

    needs = {"libqxcb.so": ["libA.so.1"], "libA.so.1": [], "libqwayland-egl.so": ["libA.so.1"]}
    monkeypatch.setattr(package, "run_ldd", fake_ldd)
    monkeypatch.setattr(package, "needed_libraries", lambda path: needs[path.name])
    package.check_platform_plugin(folder)
    assert ran == ["libqxcb.so", "libqwayland-egl.so"]
    # the Wayland plugin alone leans on the build computer
    needs["libqwayland-egl.so"] = ["libA.so.1", "libwayland-extra.so.0"]
    outside = "\tlibwayland-extra.so.0 => /usr/lib/libwayland-extra.so.0 (0x1)\n"

    def wayland_ldd(path: Path, dirs: list[Path]) -> str:
        text = fake_ldd(path, dirs)
        return text + outside if path.name == "libqwayland-egl.so" else text

    monkeypatch.setattr(package, "run_ldd", wayland_ldd)
    with pytest.raises(RuntimeError, match=r"libqwayland-egl\.so.*libwayland-extra\.so\.0"):
        package.check_platform_plugin(folder)


def test_check_platform_plugin_passes_on_the_real_build_when_there_is_one() -> None:
    """The release folder of this machine (when it was built) leans on no unexpected host
    library; the host libraries it takes (libXau, libdbus, libsystemd) come in only through
    allowed ones."""
    pytest.importorskip("PyInstaller")
    folders = sorted((package.RELEASE).glob("*-linux-*")) if sys.platform == "linux" else []
    folders = [f for f in folders if (f / "_internal").is_dir()]
    if not folders or shutil.which("ldd") is None or shutil.which("readelf") is None:
        pytest.skip("no Linux release folder built here")
    package.check_platform_plugin(folders[-1])


# ----- F10: HOST_LIBRARIES of the el8 build image and their .hmac files ---------------------
EL8_LIBRARIES = (
    "libXau.so.6", "libbz2.so.1", "libgmp.so.10", "libgnutls.so.30", "libhogweed.so.4",
    "libidn2.so.0", "libnettle.so.6", "libp11-kit.so.0", "libpcre2-8.so.0", "libtasn1.so.6",
    "libunistring.so.2",
)  # fmt: skip


def test_el8_libraries_are_host_libraries() -> None:
    for name in EL8_LIBRARIES:
        assert name.startswith(package.HOST_LIBRARIES), name


def test_prune_drops_the_el8_libraries_and_their_hmac_files_in_subfolders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = synthetic_tree(tmp_path, {package.NAME: ["libNeeded.so.1"]}, monkeypatch)
    internal = folder / "_internal"
    for name in EL8_LIBRARIES:
        (internal / name).write_bytes(b"\x7fELF")
    (internal / "fipscheck").mkdir()
    (internal / "fipscheck" / "libgmp.so.10.hmac").write_bytes(b"h")
    (internal / "deep" / "er").mkdir(parents=True)
    (internal / "deep" / "er" / "libnettle.so.6.hmac").write_bytes(b"h")
    (internal / "keep").mkdir()
    (internal / "keep" / "libgmp.so.10.hmac").write_bytes(b"h")
    (internal / "keep" / "other.hmac").write_bytes(b"h")
    (internal / "other.hmac").write_bytes(b"h")
    removed = package.prune_linux(folder)
    for name in (*EL8_LIBRARIES, "fipscheck/libgmp.so.10.hmac", "deep/er/libnettle.so.6.hmac"):
        assert name in removed, removed
    assert not (internal / "fipscheck").exists()  # empty after the file went
    assert not (internal / "deep").exists()  # the whole empty chain
    assert (internal / "keep").is_dir() and (internal / "keep" / "other.hmac").exists()
    assert not (internal / "keep" / "libgmp.so.10.hmac").exists()
    assert (internal / "other.hmac").exists()  # a file of no host library stays


# ----- F10: the build checks are plugged in ------------------------------------------------
def test_check_build_runs_the_lazy_modules_and_on_linux_the_platform_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def lazy(folder: Path) -> list[str]:
        calls.append("lazy")
        return ["numpy: in the program"]

    from buildtools import licences_check

    monkeypatch.setattr(licences_check, "verify_windows_folder", lambda _: calls.append("licences"))
    monkeypatch.setattr(package, "check_lazy_modules", lazy)
    monkeypatch.setattr(
        package, "check_windows_version", lambda program: calls.append(program.name)
    )
    monkeypatch.setattr(package, "check_platform_plugin", lambda folder: calls.append("plugin"))
    monkeypatch.setattr(sys, "platform", "linux")
    notes = package.check_build(tmp_path)
    assert calls == ["lazy", "plugin"]
    assert notes[0] == "numpy: in the program" and "libqxcb.so" in notes[-1]
    calls.clear()
    monkeypatch.setattr(sys, "platform", "win32")
    assert package.check_build(tmp_path) == ["numpy: in the program"]
    assert calls == ["lazy", "ProtoBench.exe", "licences"]
    calls.clear()
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "skipped" in package.check_build(tmp_path)[0]
    assert calls == []


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_version_resource_only_in_windows_work_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    work = tmp_path / "work"
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(package, "generated_entry", lambda: "")
    monkeypatch.setattr(package, "prune_linux", lambda folder: [])
    monkeypatch.setattr(shutil, "copytree", lambda *args, **kwargs: None)
    commands: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: commands.append(cmd))
    target = package.Target("1.2.3.65535", "6.22.3", "3.12", platform, "x86_64")

    package.pyinstaller(target, work_root=work, release_root=tmp_path / "release")

    (cmd,) = commands
    if platform != "win32":
        assert "--version-file" not in cmd
        return
    resource = Path(cmd[cmd.index("--version-file") + 1])
    assert resource.parent == work
    text = resource.read_text(encoding="utf-8")
    assert "filevers=(1, 2, 3, 65535)" in text
    assert "prodvers=(1, 2, 3, 65535)" in text
    assert "StringStruct('FileVersion', '1.2.3.65535')" in text
    assert "StringStruct('ProductVersion', '1.2.3.65535')" in text
    assert "StringStruct('OriginalFilename', 'ProtoBench.exe')" in text
    assert "StringStruct('ProductName', 'ProtoBench')" in text


@pytest.mark.parametrize("value", ["1.2.3", "1.2.3.4.5", "1.0.-1.2", "1.2.3.65536", "1.2.3.x"])
def test_windows_resource_refuses_invalid_version(value: str) -> None:
    with pytest.raises(ValueError, match="version"):
        package.windows_version_resource(value)


@pytest.mark.parametrize("defect", ["missing", "file", "product", "none"])
def test_packaged_windows_version_is_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, defect: str
) -> None:
    program = tmp_path / "ProtoBench.exe"
    high, low = (1 << 16) | 2, (3 << 16) | 4
    info = SimpleNamespace(
        ffi=SimpleNamespace(
            fileVersionMS=high,
            fileVersionLS=0 if defect == "file" else low,
            productVersionMS=0 if defect == "product" else high,
            productVersionLS=low,
        )
    )

    def read(path: str) -> SimpleNamespace | None:
        assert path == str(program)
        return None if defect == "missing" else info

    module = SimpleNamespace(read_version_info_from_executable=read)
    monkeypatch.setattr(metadata, "version", lambda name: "1.2.3.4")
    monkeypatch.setattr(importlib, "import_module", lambda name: module)
    if defect == "none":
        package.check_windows_version(program)
    else:
        with pytest.raises(RuntimeError, match="version"):
            package.check_windows_version(program)


def test_check_start_timeout_is_a_clear_stage_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def expire(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise subprocess.TimeoutExpired(["ProtoBench", "--check-start"], timeout=0.01)

    monkeypatch.setattr(subprocess, "run", expire)
    with pytest.raises(RuntimeError, match=r"--check-start timed out after 0\.01 seconds") as info:
        package.check_start(["ProtoBench"])
    assert isinstance(info.value.__cause__, subprocess.TimeoutExpired)


def test_check_build_fails_when_the_platform_plugin_check_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(package, "check_lazy_modules", lambda folder: [])

    def failing(folder: Path) -> None:
        raise RuntimeError("libqxcb.so needs libraries that are not found: libx.so.1")

    monkeypatch.setattr(package, "check_platform_plugin", failing)
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="libx.so.1"):
        package.check_build(tmp_path)


class DeployCalls:
    """``deploy.main`` with the package functions replaced; ``calls`` is the order they ran."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
        self.calls: list[str] = []
        self.target = package.Target("1.2.3.4", "6.22.3", "3.12", "linux", "x86_64")
        self.folder = tmp_path / "release" / self.target.folder
        self.image = tmp_path / "release" / f"{self.target.folder}.AppImage"
        self.sources = tmp_path / "release" / "sources.tar.xz"
        self.reported: list[list[Path]] = []
        monkeypatch.setattr(sys, "platform", platform)
        monkeypatch.setattr(package, "current_target", lambda: self.target)
        monkeypatch.setattr(package, "pyinstaller", self.pyinstaller)
        monkeypatch.setattr(package, "exe_name", lambda: "ProtoBench")
        monkeypatch.setattr(package, "check_build", self.check_build)
        monkeypatch.setattr(package, "check_start", self.check_start)
        monkeypatch.setattr(frozen_serial_smoke, "run", self.serial_smoke)
        monkeypatch.setattr(package, "appimage", self.appimage)
        monkeypatch.setattr(package, "runtime_sources", self.runtime_sources)
        from buildtools import windows_inventory

        monkeypatch.setattr(windows_inventory, "pyinstaller_zip_problems", lambda *_: [])
        monkeypatch.setattr(package, "zip_folder", lambda folder: Path("x.zip"))
        monkeypatch.setattr(
            package, "report", lambda folder, packages: self.reported.append(packages)
        )
        monkeypatch.setattr(deploy, "check_appimage", lambda image: "CHECK-START OK appimage")

    def pyinstaller(self, target: package.Target) -> Path:
        self.calls.append("pyinstaller")
        return self.folder

    def check_build(self, folder: Path) -> list[str]:
        assert folder == self.folder
        self.calls.append("check_build")
        return ["a build note"]

    def check_start(self, command: list[str], env_extra: dict[str, str] | None = None) -> str:
        self.calls.append("check_start")
        return "CHECK-START OK"

    def serial_smoke(self, command: list[str], timeout_s: float = 10.0) -> tuple[object, ...]:
        del command, timeout_s
        self.calls.append("serial_smoke")
        return ()

    def appimage(self, folder: Path, target: package.Target) -> Path:
        self.calls.append("appimage")
        return self.image

    def runtime_sources(self, target: package.Target) -> Path:
        assert target is self.target
        self.calls.append("runtime_sources")
        return self.sources


def test_deploy_checks_the_build_before_the_start_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run = DeployCalls(tmp_path, monkeypatch, "linux")
    assert deploy.main(["--builder", "pyinstaller"]) == 0
    assert run.calls[:4] == ["pyinstaller", "check_build", "check_start", "serial_smoke"]
    assert "a build note" in capsys.readouterr().out


def test_deploy_makes_the_runtime_sources_with_every_appimage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = DeployCalls(tmp_path, monkeypatch, "linux")
    assert deploy.main(["--builder", "pyinstaller"]) == 0
    assert run.calls.count("runtime_sources") == 1
    assert run.calls.index("appimage") < run.calls.index("runtime_sources")
    assert run.reported == [[run.sources, run.image]]


def test_deploy_without_packing_makes_no_sources_and_no_sources_off_linux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = DeployCalls(tmp_path, monkeypatch, "linux")
    assert deploy.main(["--builder", "pyinstaller", "--no-package"]) == 0
    assert "appimage" not in run.calls and "runtime_sources" not in run.calls
    windows = DeployCalls(tmp_path, monkeypatch, "win32")
    assert deploy.main(["--builder", "pyinstaller"]) == 0
    assert "runtime_sources" not in windows.calls and windows.reported == [[Path("x.zip")]]


def test_appimagetool_runs_with_its_own_tmpdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """appimagetool is an AppImage: with extract-and-run it leaves 160 MiB in ``TMPDIR``."""
    monkeypatch.setattr(package, "BUILD", tmp_path / "build")
    monkeypatch.setattr(package, "WORK", tmp_path / "work")
    monkeypatch.setattr(package, "RELEASE", tmp_path / "release")
    (tmp_path / "release").mkdir()
    folder = tmp_path / "folder"
    folder.mkdir()
    (folder / "ProtoBench").write_bytes(b"x")
    monkeypatch.setattr(package, "appimagetool", lambda: Path("/tool/appimagetool"))
    monkeypatch.setattr(package, "appimage_runtime", lambda: Path("/tool/runtime"))
    monkeypatch.setattr(package, "write_icon", lambda path: path.write_bytes(b"png"))
    seen: list[tuple[list[str], dict[str, str], bool]] = []

    def fake_run(command: list[str], **kwargs: object) -> object:
        env = kwargs["env"]
        assert isinstance(env, dict)
        seen.append((command, env, Path(env["TMPDIR"]).is_dir()))
        return None

    monkeypatch.setattr(subprocess, "run", fake_run)
    target = package.Target("1.2.3.4", "6.22.3", "3.12", "linux", "x86_64")
    image = package.appimage(folder, target)
    ((command, env, existed),) = seen
    assert command[:3] == [
        str(Path("/tool/appimagetool")),
        "--runtime-file",
        str(Path("/tool/runtime")),
    ]
    assert env["APPIMAGE_EXTRACT_AND_RUN"] == "1"
    assert Path(env["TMPDIR"]).parent == tmp_path / "build" and existed
    assert not Path(env["TMPDIR"]).exists()  # removed afterwards
    assert image == tmp_path / "release" / f"{target.folder}.AppImage"


SERIAL_URL_HANDLERS = (
    "serial.urlhandler.protocol_loop",
    "serial.urlhandler.protocol_socket",
    "serial.urlhandler.protocol_rfc2217",
    "serial.rfc2217",
)


def test_serial_url_handlers_are_required_and_checked_in_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        tuple(name for name in package.HIDDEN_IMPORTS if name in SERIAL_URL_HANDLERS)
        == SERIAL_URL_HANDLERS
    )
    bundled = set(package.hidden_imports("linux"))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(package, "bundled_modules", lambda _folder: bundled)

    notes = package.check_lazy_modules(tmp_path)
    assert all(f"{name}: in the program" in notes for name in SERIAL_URL_HANDLERS)

    for name in SERIAL_URL_HANDLERS:
        monkeypatch.setattr(
            package, "bundled_modules", lambda _folder, missing=name: bundled - {missing}
        )
        with pytest.raises(RuntimeError, match=re.escape(f"{name}: MISSING from the program")):
            package.check_lazy_modules(tmp_path)
