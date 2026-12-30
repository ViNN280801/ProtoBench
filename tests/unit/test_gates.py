"""The CI gates must not pass on partial data: the mutation score over all generated
mutants, the coverage gate on a report without branches, and the test stage that deletes the
report of an earlier run."""

from __future__ import annotations

import argparse
import fnmatch
import glob
import importlib.util
import json
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import ci  # noqa: E402
from buildtools import coverage_gate, i18n_check, mutation  # noqa: E402

pytestmark = pytest.mark.unit

HEALTHY = {
    "killed": 803,
    "survived": 162,
    "total": 976,
    "no_tests": 0,
    "skipped": 0,
    "suspicious": 0,
    "timeout": 11,
    "check_was_interrupted_by_user": 0,
    "segfault": 0,
}


# ----- R4: the mutation score is killed / total -------------------------------------------
def test_mutants_with_a_segfault_do_not_leave_the_denominator() -> None:
    code, text = mutation.verdict({"total": 976, "killed": 10, "segfault": 966}, 60.0)
    assert code == 1
    assert "1.0 % (10 of 976 mutants killed)" in text and "below the minimum" in text


@pytest.mark.parametrize(
    "outcome", ["segfault", "check_was_interrupted_by_user", "skipped", "suspicious", "no_tests"]
)
def test_every_unkilled_outcome_counts_against_the_score(outcome: str) -> None:
    stats = {"total": 976, "killed": 10, outcome: 966}
    assert mutation.score(stats) == (100.0 * 10 / 976, 10, 976)
    assert mutation.verdict(stats, 60.0)[0] == 1


def test_mutants_without_a_result_fail_the_stage() -> None:
    code, text = mutation.verdict({"total": 976, "killed": 10}, 0.0)
    assert code == 1 and "add up to 10, not to 976" in text


def test_outcomes_above_the_total_fail_the_stage() -> None:
    assert mutation.verdict({"total": 5, "killed": 4, "survived": 4}, 0.0)[0] == 1


def test_a_healthy_run_passes_with_the_exact_percentage() -> None:
    code, text = mutation.verdict(HEALTHY, 60.0)
    assert code == 0
    assert text.startswith("mutation score 82.3 % (803 of 976 mutants killed)")
    assert "timeout share 1.1 % (11 of 976 mutants timed out)" in text
    assert mutation.score(HEALTHY) == (100.0 * 803 / 976, 803, 976)
    assert mutation.verdict(HEALTHY, 82.3)[0] == 1


def test_timeouts_are_reported_apart_and_do_not_count_as_killed() -> None:
    stats = {"total": 20, "killed": 19, "timeout": 1}
    assert mutation.score(stats) == (95.0, 19, 20)
    code, text = mutation.verdict(stats, 60.0)
    assert code == 0
    assert "95.0 % (19 of 20 mutants killed)" in text
    assert "timeout share 5.0 % (1 of 20 mutants timed out)" in text


def test_exactly_five_percent_timeouts_passes() -> None:
    stats = {"total": 20, "killed": 19, "timeout": 1}
    assert mutation.verdict(stats, 60.0)[0] == 0


def test_above_five_percent_timeouts_fails_even_with_a_passing_score() -> None:
    stats = {"total": 20, "killed": 18, "timeout": 2}
    code, text = mutation.verdict(stats, 60.0)
    assert code == 1
    assert "90.0 % (18 of 20 mutants killed)" in text
    assert "timeout share 10.0 % (2 of 20 mutants timed out)" in text
    assert "above the maximum 5.0 %" in text


def test_zero_total_with_no_timeouts_fails_without_a_division() -> None:
    code, text = mutation.verdict({"total": 0, "timeout": 0}, 60.0)
    assert code == 1 and "no mutant" in text


def test_nothing_killed_of_a_complete_run_fails_on_the_score() -> None:
    code, text = mutation.verdict({"total": 4, "survived": 4}, 60.0)
    assert code == 1 and "below the minimum" in text


def test_the_exported_statistics_of_the_last_run_pass() -> None:
    path = mutation.STATS
    if not path.exists():
        pytest.skip("no mutants/ folder: mutmut has not run here")
    stats = {k: int(v) for k, v in json.loads(path.read_text("utf-8")).items()}
    if stats.get("total", 0) == 0:
        pytest.skip("the last mutmut run generated nothing")
    code, text = mutation.verdict(stats, 0.0)
    assert code == 0, text


def test_every_only_mutate_glob_matches_a_file() -> None:
    """A glob that matches nothing (after a rename) silently drops its mutants."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["mutmut"]
    patterns: list[str] = config["only_mutate"]
    assert patterns
    for pattern in patterns:
        found = [p for p in glob.glob(str(ROOT / pattern), recursive=True) if Path(p).is_file()]
        assert found, f"only_mutate {pattern!r} matches no file"


PACKAGES = {
    "protobench": Path("src/protobench"),
    "protobench_core": Path("packages/core/src/protobench_core"),
    "protobench_frames": Path("packages/frames/src/protobench_frames"),
    "protobench_transports": Path("packages/transports/src/protobench_transports"),
    "protobench_observation": Path("packages/observation/src/protobench_observation"),
    "protobench_engine": Path("packages/engine/src/protobench_engine"),
    "protobench_storage": Path("packages/storage/src/protobench_storage"),
    "protobench_ui": Path("packages/ui/src/protobench_ui"),
}


@pytest.mark.parametrize("name", PACKAGES)
def test_gates_inspect_the_local_implementation(name: str) -> None:
    package = ROOT / PACKAGES[name]
    spec = importlib.util.find_spec(name)
    assert spec and spec.origin and Path(spec.origin).resolve() == package / "__init__.py"
    tools = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]
    assert name in tools["coverage"]["run"]["source"]
    assert name in tools["importlinter"]["root_packages"]
    path = package.parent.relative_to(ROOT).as_posix()
    assert path in tools["mypy"]["mypy_path"]
    assert path in tools["pyright"]["extraPaths"]
    if name != "protobench":
        assert path in tools["mypy"]["files"]
        assert path in tools["pyright"]["include"]
    assert package.parent in {ROOT / path for path in ci.LINT_PATHS}
    assert package.parent in {ROOT / path for path in tools["pytest"]["ini_options"]["pythonpath"]}
    assert set(package.rglob("*.py")) <= set(i18n_check.python_files())


@pytest.mark.parametrize("name", [name for name in PACKAGES if name != "protobench"])
def test_mutation_targets_the_library_implementations(name: str) -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["mutmut"]
    paths = {ROOT / source for source in config["source_paths"]}
    package = ROOT / PACKAGES[name]
    assert package in paths or package.parent in paths
    if name == "protobench_ui":
        # The mutation selection runs unit tests. Exercise the Qt-free implementations.
        sources = [
            *(package / "application/i18n").glob("*.py"),
            package / "infrastructure/profile_ini.py",
            package / "infrastructure/connection_json.py",
            *(package / "infrastructure/formats").glob("*.py"),
        ]
        assert all(path.is_file() for path in sources)
    else:
        sources = list(package.rglob("*.py"))
    assert sources
    for source in sources:
        path = source.relative_to(ROOT).as_posix()
        assert any(fnmatch.fnmatchcase(path, pattern) for pattern in config["only_mutate"]), path


# ----- R5: a report without branch data fails ---------------------------------------------
def test_mutation_targets_resolve_to_source_definitions() -> None:
    import inspect

    from protobench.application.i18n.catalogue import load_catalogue
    from protobench.infrastructure.connection_json import decode_profile
    from protobench.infrastructure.formats.files import Files
    from protobench.infrastructure.profile_ini import parse_ini

    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["mutmut"]
    for obj in (load_catalogue, decode_profile, Files, parse_ini):
        path = Path(inspect.getfile(obj)).resolve().relative_to(ROOT)
        assert path.is_relative_to(PACKAGES["protobench_ui"])
        assert any(fnmatch.fnmatchcase(path.as_posix(), p) for p in config["only_mutate"])


def report_of(files: dict[str, tuple[int, int, int, int]]) -> dict[str, object]:
    """Report with (statements, covered lines, branches, covered branches) per file."""
    return {
        "files": {
            path: {
                "summary": {
                    "num_statements": n,
                    "covered_lines": hit,
                    "num_branches": branches,
                    "covered_branches": branches_hit,
                }
            }
            for path, (n, hit, branches, branches_hit) in files.items()
        }
    }


@pytest.mark.parametrize(
    "omit",
    [
        "",
        "core",
        "frames",
        "transports",
        "observation",
        "storage",
        "engine",
        "ui",
        "one_file",
        "installed",
        "branches",
    ],
)
def test_coverage_cli_requires_the_checkout_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, omit: str
) -> None:
    monkeypatch.setattr(coverage_gate, "ROOT", tmp_path)
    paths = [
        *(p / "__init__.py" for p in PACKAGES.values()),
        PACKAGES["protobench"] / "app.py",
        PACKAGES["protobench_core"] / "validation.py",
        PACKAGES["protobench_frames"] / "receive/response.py",
        PACKAGES["protobench_observation"] / "events.py",
        PACKAGES["protobench_storage"] / "formats/document.py",
        PACKAGES["protobench_engine"] / "session.py",
        PACKAGES["protobench_ui"] / "presentation/main_window.py",
    ]
    files: dict[str, tuple[int, int, int, int]] = {}
    for path in paths:
        source = tmp_path / path
        source.parent.mkdir(exist_ok=True, parents=True)
        source.write_text("x = 1\n", "utf-8")
        if f"protobench_{omit}" in PACKAGES and omit in path.parts:
            continue
        if path.name == "response.py":
            if omit == "one_file":
                continue
            if omit == "installed":
                path = Path("elsewhere/site-packages/protobench_frames/receive/response.py")
        files[str(path).replace("/", "\\")] = (10, 10, 4, 4)
    report = tmp_path / "coverage.json"
    data = json.dumps(report_of(files))
    if omit == "branches":
        data = data.replace('"num_branches"', '"no_branches"', 1)
    report.write_text(data, "utf-8")
    assert coverage_gate.main([str(report)]) == (1 if omit else 0)


def test_ui_coverage_keeps_qt_and_controller_thresholds_separate() -> None:
    assert coverage_gate.layer_of("packages/ui/src/protobench_ui/presentation/log.py") == (
        "presentation"
    )
    assert coverage_gate.layer_of(r"packages\ui\src\protobench_ui\application\i18n.py") == "core"
    assert coverage_gate.layer_of("protobench_ui/domain/log.py") == "core"


def test_uncovered_library_branches_count_against_core() -> None:
    report = report_of(
        {
            "src/protobench/domain/x.py": (100, 100, 10, 10),
            "src/protobench/app.py": (100, 100, 10, 10),
            "packages/core/src/protobench_core/validation.py": (10, 10, 5, 5),
            "packages/frames/src/protobench_frames/frame_engine.py": (10, 10, 5, 0),
        }
    )
    assert coverage_gate.tally(report)["core"].percent() == (100.0, 75.0)
    assert any(line.startswith("FAIL core") for line in coverage_gate.check(report))


def test_test_children_use_the_same_packages_outside_the_checkout(tmp_path: Path) -> None:
    import subprocess

    for name, path in PACKAGES.items():
        child = subprocess.run(
            [sys.executable, "-c", f"import {name}; print({name}.__file__)"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        assert Path(child.stdout.strip()).resolve() == ROOT / path / "__init__.py"


def layer_verdicts(lines: list[str]) -> list[str]:
    """Only layer results, wherever unrelated OS-module notes appear."""
    return [ln for ln in lines if ln.startswith(("FAIL ", "ok  "))]


def test_a_layer_with_statements_but_no_branches_fails() -> None:
    report: dict[str, object] = {
        "files": {
            "src/protobench/domain/x.py": {
                "summary": {"num_statements": 100, "covered_lines": 100}
            },
            "src/protobench/presentation/y.py": {
                "summary": {"num_statements": 10, "covered_lines": 10}
            },
        }
    }
    lines = layer_verdicts(coverage_gate.check(report))
    assert [ln.split(":")[0] for ln in lines] == ["FAIL core", "FAIL presentation"]
    assert all("no branch data" in ln for ln in lines)


def test_zero_branch_counts_in_the_report_fail_too() -> None:
    report = report_of(
        {"src/protobench/domain/x.py": (100, 100, 0, 0), "src/protobench/app.py": (5, 5, 2, 2)}
    )
    lines = layer_verdicts(coverage_gate.check(report))
    assert lines[0].startswith("FAIL core") and "no branch data" in lines[0]
    assert lines[1].startswith("ok") and "presentation" in lines[1]


def test_a_report_with_branches_passes_and_misses_still_fail() -> None:
    good = report_of(
        {
            "src/protobench/domain/x.py": (100, 100, 10, 10),
            "src/protobench/presentation/y.py": (10, 10, 4, 4),
        }
    )
    assert not any(ln.startswith("FAIL") for ln in coverage_gate.check(good))
    low = report_of(
        {
            "src/protobench/domain/x.py": (100, 100, 10, 8),
            "src/protobench/presentation/y.py": (10, 10, 4, 4),
        }
    )
    lines = layer_verdicts(coverage_gate.check(low))
    assert lines[0].startswith("FAIL core") and "branches 80.00 %" in lines[0]


# ----- F12: the test stage deletes the report of an earlier run ---------------------------
def test_test_stage_deletes_an_old_coverage_report_before_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "build" / "coverage" / "coverage.json"
    report.parent.mkdir(parents=True)
    report.write_text("{}", "utf-8")  # an earlier run
    monkeypatch.setattr(ci, "COVERAGE_JSON", report)
    seen: list[bool] = []

    def fake_run(
        cmd: Sequence[str], env: dict[str, str] | None = None, timeout: float | None = None
    ) -> bool:
        seen.append(report.exists())
        assert f"--cov-report=json:{report}" in cmd
        assert {f"--cov={name}" for name in PACKAGES} <= set(cmd)
        return True

    monkeypatch.setattr(ci, "run", fake_run)
    args = argparse.Namespace(test_workers=1)
    assert ci.stage_test(args, ["test"])
    assert seen == [False], "the old report was still there when the tests started"


def test_test_stage_creates_the_report_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "new" / "coverage.json"
    monkeypatch.setattr(ci, "COVERAGE_JSON", report)
    monkeypatch.setattr(ci, "run", lambda *a, **k: False)
    assert not ci.stage_test(argparse.Namespace(test_workers=1), ["test"])
    assert report.parent.is_dir()
