"""Coverage gate per layer (quality gates section 1, Q-COVER).

Core (domain, application, infrastructure and the Qt-free top-level modules): 95 % lines,
90 % branches. Presentation (``presentation``, ``app.py``, ``__main__.py``): 85 % / 75 %.
Reads the JSON report of ``pytest --cov-report=json``; a layer with statements but no
branches (a report without branch data) fails.

Modules that run on one OS only (``OS_ONLY_FILES``) are measured on that OS: their tests
need its file system (the fake sysfs trees have ``:`` in names and symlinks). On another
OS they are left out of the tally and the gate names them.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from buildtools.workspace import source_roots

ROOT = Path(__file__).resolve().parents[1]
THRESHOLDS = {"core": (95.0, 90.0), "presentation": (85.0, 75.0)}
_PRESENTATION = ("presentation/", "app.py", "__main__.py")
#: ``sys.platform`` prefix -> modules (paths below ``protobench/``) used on that OS only.
OS_ONLY_FILES = {
    "linux": (
        "infrastructure/discovery/sysfs.py",
        "infrastructure/discovery/usb_linux.py",
        "infrastructure/discovery/hid_linux.py",
    ),
}


@dataclass
class Tally:
    """Line and branch counts of one layer."""

    lines: int = 0
    lines_hit: int = 0
    branches: int = 0
    branches_hit: int = 0

    def percent(self) -> tuple[float, float]:
        """Line and branch coverage in percent (100 when there is nothing to cover)."""
        line = 100.0 * self.lines_hit / self.lines if self.lines else 100.0
        branch = 100.0 * self.branches_hit / self.branches if self.branches else 100.0
        return line, branch


def package_path(path: str) -> str:
    """A file path of the report relative to the ``protobench`` package, with ``/``."""
    norm = path.replace("\\", "/")
    if "protobench_ui/" in norm:
        return norm.rpartition("protobench_ui/")[2]
    return (
        norm.rpartition("src/protobench/")[2]
        if "src/protobench/" in norm
        else norm.rpartition("protobench/")[2]
    )


def layer_of(path: str) -> str:
    """``core`` or ``presentation`` for a file path of the report."""
    return "presentation" if package_path(path).startswith(_PRESENTATION) else "core"


def other_os_files(platform: str = sys.platform) -> frozenset[str]:
    """Modules of ``OS_ONLY_FILES`` that ``platform`` does not run."""
    return frozenset(
        f for os_name, files in OS_ONLY_FILES.items() if not platform.startswith(os_name)
        for f in files
    )  # fmt: skip


def tally(report: dict[str, object], platform: str = sys.platform) -> dict[str, Tally]:
    """Sum the report's files per layer, without the modules of other OSes."""
    out = {name: Tally() for name in THRESHOLDS}
    files = report.get("files", {})
    assert isinstance(files, dict)
    skipped = other_os_files(platform)
    for path, data in files.items():  # pyright: ignore[reportUnknownVariableType]
        if package_path(str(path)) in skipped:  # pyright: ignore[reportUnknownArgumentType]
            continue
        summary = data["summary"]  # pyright: ignore[reportUnknownVariableType]
        t = out[layer_of(str(path))]  # pyright: ignore[reportUnknownArgumentType]
        t.lines += int(summary["num_statements"])  # pyright: ignore[reportUnknownArgumentType]
        t.lines_hit += int(summary["covered_lines"])  # pyright: ignore[reportUnknownArgumentType]
        t.branches += int(summary.get("num_branches", 0))  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
        t.branches_hit += int(summary.get("covered_branches", 0))  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
    return out


def check(report: dict[str, object], platform: str = sys.platform) -> list[str]:
    """Lines describing each layer; failures start with ``FAIL``."""
    lines = [
        f"not measured on {platform} (measured on their own OS): {name}"
        for name in sorted(other_os_files(platform))
    ]
    for name, t in tally(report, platform).items():
        line, branch = t.percent()
        need_line, need_branch = THRESHOLDS[name]
        if t.lines == 0:
            lines.append(f"FAIL {name}: no statements in the report (nothing was measured)")
            continue
        if t.branches == 0:
            lines.append(f"FAIL {name}: no branch data in the report (was --cov-branch off?)")
            continue
        ok = line >= need_line and branch >= need_branch
        lines.append(
            f"{'ok  ' if ok else 'FAIL'} {name}: lines {line:.2f} % (min {need_line}), "
            f"branches {branch:.2f} % (min {need_branch})"
        )
    return lines


def check_inventory(report: dict[str, object]) -> list[str]:
    """Refuse partial coverage or measurements of installed copies of the packages."""
    expected: set[Path] = set()
    for source in source_roots(ROOT):
        files = set(source.rglob("*.py"))
        if not files:
            return [f"FAIL coverage: no sources under {source}"]
        expected.update(files)
    files_by_name = report.get("files")
    if not isinstance(files_by_name, dict):
        return ["FAIL coverage: missing file data"]
    rows = cast(dict[str, dict[str, dict[str, int]]], files_by_name)
    for name, data in rows.items():
        if not {"num_branches", "covered_branches"} <= data["summary"].keys():
            return [f"FAIL coverage: missing branch data for {name}"]
    measured = {ROOT / path.replace("\\", "/") for path in rows}
    issues = [f"FAIL coverage: missing {p}" for p in sorted(expected - measured)]
    issues.extend(f"FAIL coverage: unexpected {p}" for p in sorted(measured - expected))
    if len(measured) != len(rows):
        issues.append("FAIL coverage: duplicate paths")
    return issues


def main(argv: list[str] | None = None) -> int:
    """``python -m buildtools.coverage_gate REPORT.json``."""
    args = sys.argv[1:] if argv is None else argv
    report: dict[str, object] = json.loads(Path(args[0]).read_text("utf-8"))
    lines = check_inventory(report) or check(report)
    for line in lines:
        print(line)
    return 1 if any(line.startswith("FAIL") for line in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
