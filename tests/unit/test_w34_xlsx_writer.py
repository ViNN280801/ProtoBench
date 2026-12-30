"""Unit tests for stdlib-only XLSX writer (W34): openpyxl readback, safety, AST guards."""

from __future__ import annotations

import ast
from pathlib import Path
from collections.abc import Iterator
import sys
import tracemalloc
from typing import Any
import zipfile

import openpyxl  # type: ignore[import-untyped]
import pytest
from support import needs_symlinks

from protobench.application.export_common import CellValue
from protobench.application.export_layouts import guard_formula_text
from protobench.infrastructure.xlsx_writer import (
    SheetSpec,
    XlsxCancelledError,
    guard_xlsx_text,
    sanitize_xml_text,
    validate_sheet_names,
    write_xlsx,
)

FORMULA_CORPUS = [
    "=1+1",
    "+1+1",
    "-1+1",
    "@A1",
    "\t=1",
    "\r=1",
    " =1",
    "\ufeff=7*6",
    "\n=2+2",
    "\r\n=3+3",
    '=HYPERLINK("http://example.invalid")',
    "   @SUM(A1:A3)",
    "\ufeff\ufeff=cmd",
]


def _leftover_tmp(directory: Path) -> list[Path]:
    return [p for p in directory.iterdir() if p.name.startswith(".") and p.name.endswith(".tmp")]


def _meta_dict(wb: Any) -> dict[str, Any]:
    return {row[0]: row[1] for row in wb["meta"].iter_rows(values_only=True) if row[0] is not None}


def test_roundtrip_numeric_strings_missing_and_sheet_names(tmp_path: Path) -> None:
    nums = [-0.5, -1.2, -1, 3.141592653589793, 1, 1.0, 0.0, -0.0, 1e-200, 1e200]
    rows: list[tuple[CellValue, ...]] = []
    for v in nums:
        rows.append((v, None, " plain ", "<>&\"'", -2.75))
    rows.append((None, float("nan"), float("inf"), float("-inf"), "end"))

    path = tmp_path / "roundtrip.xlsx"
    summary = write_xlsx(
        path,
        [
            SheetSpec("aligned", rows, header=("v", "none", "s1", "s2", "s3")),
            SheetSpec("meta", [("format", "protobench.xlsx.meta")], header=("key", "value")),
        ],
    )
    assert summary.sheet_names == ("aligned", "meta")
    assert path.read_bytes()[:2] == b"PK"

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    assert wb.sheetnames == ["aligned", "meta"]
    ws = wb["aligned"]
    got = list(ws.iter_rows())
    assert len(got) == len(rows) + 1
    for i, v in enumerate(nums):
        cell = got[i + 1][0]
        assert cell.data_type == "n"
        assert cell.value == v
        assert type(cell.value) is type(v)
        assert got[i + 1][1].value is None
        assert got[i + 1][2].value == " plain "
        assert got[i + 1][3].value == "<>&\"'"
    tail = got[-1]
    assert [c.value for c in tail] == [None, None, None, None, "end"]
    assert tail[1].value is None and tail[1].data_type == "n"
    for name in ("rows", "long", "aligned", "meta"):
        validate_sheet_names([name, "meta"] if name != "meta" else ["meta", "rows"])
    assert wb["meta"].title == "meta"


def test_sheet_name_constraints_enforced() -> None:
    bad_names = ["", "a" * 32, "a[b", "a]b", "a:b", "a*b", "a?b", "a/b", "a\\b", "'lead", "trail'"]
    for bad in bad_names:
        with pytest.raises(ValueError):
            validate_sheet_names([bad])
    with pytest.raises(ValueError):
        validate_sheet_names(["Rows", "rOWS"])
    validate_sheet_names(["rows", "long", "aligned", "meta"])


def test_formula_corpus_xlsx_inline_str_and_zero_f_tags(tmp_path: Path) -> None:
    for s in FORMULA_CORPUS:
        assert guard_xlsx_text(s) == guard_formula_text(s)
    rows = [(s, "'already", i) for i, s in enumerate(FORMULA_CORPUS)]
    path = tmp_path / "formula.xlsx"
    write_xlsx(path, [SheetSpec("long", rows)])
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out = list(wb["long"].iter_rows())
    for i, s in enumerate(FORMULA_CORPUS):
        cell = out[i][0]
        assert cell.data_type == "s"
        assert cell.value == guard_formula_text(s)
        assert isinstance(cell.value, str) and cell.value.startswith("'")
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        assert "[Content_Types].xml" in names
        assert "_rels/.rels" in names
        assert "xl/workbook.xml" in names
        assert "xl/_rels/workbook.xml.rels" in names
        for name in names:
            if name.startswith("xl/worksheets/"):
                raw = zf.read(name)
                assert b"<f" not in raw


def test_xml_control_char_sanitization_and_meta_count(tmp_path: Path) -> None:
    hostile = "a\x00b\x08c\x0bd\x0ce\x0ef\x1fg"
    expected_clean, expected_cnt = sanitize_xml_text(hostile)
    assert expected_cnt == 6 and "\ufffd" in expected_clean
    meta_self = "m\x01\x02"
    path = tmp_path / "san.xlsx"
    write_xlsx(
        path,
        [
            SheetSpec("rows", [(hostile, "\t=1")], header=("a", "b")),
            SheetSpec("meta", [("outcome", meta_self)], header=("key", "value")),
        ],
    )
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    first = list(wb["rows"].iter_rows())[1]
    assert first[0].value == expected_clean
    assert first[1].value == guard_formula_text("\t=1")
    meta = _meta_dict(wb)
    assert meta["sanitized_chars"] == expected_cnt + 2


def test_atomic_failure_and_cancel_leave_target_untouched(tmp_path: Path) -> None:
    target = tmp_path / "existing.xlsx"
    sentinel = b"PRE-EXISTING-BYTES\x00\xff"
    target.write_bytes(sentinel)

    def exploding_rows() -> Iterator[tuple[int, str]]:
        for i in range(10):
            yield (i, f"row {i}")
        raise RuntimeError("injected mid-write failure")

    with pytest.raises(RuntimeError, match="injected mid-write failure"):
        write_xlsx(target, [SheetSpec("rows", exploding_rows())])
    assert target.read_bytes() == sentinel
    assert _leftover_tmp(tmp_path) == []

    calls = [0]

    def cancel_soon() -> bool:
        calls[0] += 1
        return calls[0] > 5

    with pytest.raises(XlsxCancelledError):
        write_xlsx(
            target,
            [SheetSpec("rows", ((i, i + 1) for i in range(1000)))],
            cancel_check=cancel_soon,
        )
    assert target.read_bytes() == sentinel
    assert _leftover_tmp(tmp_path) == []


@needs_symlinks
def test_symlink_path_refused(tmp_path: Path) -> None:
    real = tmp_path / "real.xlsx"
    real.write_bytes(b"original")
    link = tmp_path / "link.xlsx"
    link.symlink_to(real)
    with pytest.raises(ValueError):
        write_xlsx(link, [SheetSpec("rows", [(1,)])])
    assert real.read_bytes() == b"original"


def test_protected_path_refused(tmp_path: Path) -> None:
    source = tmp_path / "journal.jsonl"
    source.write_bytes(b"live journal")
    with pytest.raises(ValueError):
        write_xlsx(source, [SheetSpec("rows", [(1,)])], protected=(source,))
    assert source.read_bytes() == b"live journal"


def test_100k_rows_streaming_bounded_python_memory(tmp_path: Path) -> None:
    def gen() -> Iterator[tuple[int, float, str]]:
        for i in range(100_000):
            yield (i, i * -0.5, "row")

    path = tmp_path / "big.xlsx"
    tracemalloc.start()
    try:
        write_xlsx(path, [SheetSpec("rows", gen(), header=("n", "v", "label"))])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 40_000_000, peak

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["rows"]
    count = 0
    last: tuple[Any, ...] = ()
    for row in ws.iter_rows(values_only=True):
        count += 1
        last = row
    assert count == 100_001
    assert last == (99_999, -49_999.5, "row")


def test_ast_no_openpyxl_or_et_xmlfile_in_src_and_writer_stdlib_only() -> None:
    from buildtools.workspace import source_roots

    sources = source_roots(Path(__file__).resolve().parents[2])
    offenders: list[str] = []
    for path in (path for source in sources for path in source.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names.extend(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    names.append(node.module)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("import_module", "__import__")
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                names.append(node.args[0].value)
            for n in names:
                if n.split(".", 1)[0] in ("openpyxl", "et_xmlfile"):
                    line_no = (
                        node.lineno
                        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Call))
                        else 0
                    )
                    offenders.append(f"{path}:{line_no}:{n}")
    assert offenders == []

    from protobench_storage import xlsx_writer
    from protobench.infrastructure import xlsx_writer as desktop

    assert desktop.SheetSpec is xlsx_writer.SheetSpec
    assert desktop.write_xlsx is xlsx_writer.write_xlsx
    writer_path = Path(xlsx_writer.__file__)
    tree = ast.parse(writer_path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".", 1)[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    non_std = {r for r in roots if r not in sys.stdlib_module_names and r != "__future__"}
    assert non_std == set()
