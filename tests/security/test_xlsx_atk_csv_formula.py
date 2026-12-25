"""A2 XLSX/CSV export attacker findings on W34 formula guard and header serialization."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

import openpyxl  # type: ignore[import-untyped]
import pytest

from security.make_xlsx_atk_csv_formula import (
    export_header_csv_cases,
    export_nul_csv_cases,
)

pytestmark = pytest.mark.security

_MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _soffice_binary() -> str:
    exe = shutil.which("soffice") or shutil.which("libreoffice")
    if exe is None:
        pytest.skip("LibreOffice soffice is not installed")
    return exe


def _lo_csv_to_xlsx(csv_path: Path, out_dir: Path) -> Path:
    soffice = _soffice_binary()
    out_dir.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix="atk-lo-prof-"))
    try:
        cmd = [
            soffice,
            "--headless",
            "--norestore",
            f"-env:UserInstallation={profile.as_uri()}",
            "--infilter=Text - txt - csv (StarCalc):44,34,76",
            "--convert-to",
            "xlsx",
            "--outdir",
            str(out_dir),
            str(csv_path),
        ]
        child_env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
        child_env["SAL_USE_VCLPLUGIN"] = "svp"
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=False, env=child_env
        )
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    assert proc.returncode == 0, f"soffice failed rc={proc.returncode}: {proc.stderr[-300:]}"
    converted = out_dir / f"{csv_path.stem}.xlsx"
    assert converted.is_file(), f"soffice produced no file: {proc.stdout[-200:]}"
    return converted


def _formula_cells(xlsx_path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    with zipfile.ZipFile(xlsx_path) as zf:
        names = [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet")]
        for name in sorted(names):
            root = ET.fromstring(zf.read(name))
            for cell in root.iter(f"{_MAIN_NS}c"):
                f_el = cell.find(f"{_MAIN_NS}f")
                if f_el is not None:
                    ref = cell.attrib.get("r", "?")
                    found[f"{name}:{ref}"] = f_el.text or ""
    return found


@pytest.mark.xfail(strict=True, reason="ATK-xlsx-export-1")
def test_csv_nul_prefix_bypasses_formula_guard(tmp_path: Path) -> None:
    csv_cases = export_nul_csv_cases(tmp_path / "in")
    all_formulas: dict[str, dict[str, str]] = {}
    for label, csv_path in csv_cases.items():
        converted = _lo_csv_to_xlsx(csv_path, tmp_path / f"lo_{label}")
        f_map = _formula_cells(converted)
        if f_map:
            wb = openpyxl.load_workbook(converted, data_only=True)
            sheet = wb.worksheets[0]
            first_data_row = next(sheet.iter_rows(min_row=2, max_row=2, values_only=True), ())
            all_formulas[label] = {**f_map, "_row2_values": repr(first_data_row)}
            wb.close()
    assert not all_formulas, (
        "CSV formula guard bypassed by leading NUL byte: LibreOffice Calc created formula "
        f"<f> elements from exported cells: {all_formulas}"
    )


@pytest.mark.xfail(strict=True, reason="ATK-xlsx-export-2")
def test_csv_header_row_series_id_formula_injection(tmp_path: Path) -> None:
    csv_cases = export_header_csv_cases(tmp_path / "in_hdr")
    all_formulas: dict[str, dict[str, str]] = {}
    for label, csv_path in csv_cases.items():
        converted = _lo_csv_to_xlsx(csv_path, tmp_path / f"lo_hdr_{label}")
        f_map = _formula_cells(converted)
        if f_map:
            all_formulas[label] = f_map
    assert not all_formulas, (
        "CSV header row bypasses formula guard on hostile series id: LibreOffice Calc "
        f"created formula <f> elements in header row 1: {all_formulas}"
    )
