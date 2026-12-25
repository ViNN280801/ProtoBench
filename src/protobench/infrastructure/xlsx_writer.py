"""Write-only XLSX writer in pure Python stdlib (zipfile + streaming XML, no openpyxl).

- Numeric ``int``/``float`` cells are numeric ``<v>`` with exact shortest round-trip
  ``repr`` for floats (decimal point ``.``); ``None`` and non-finite floats are empty
  cells (openpyxl reads back ``None``). ``bool`` is written as ``t="b"`` (1/0).
- Text cells use ``t="inlineStr"`` with ``<is><t>`` and ``xml:space="preserve"`` when
  leading/trailing whitespace is present. Every string passes the formula guard:
  leading U+FEFF BOM is stripped, and strings starting (after leading whitespace)
  with ``=``, ``+``, ``-``, ``@`` or starting with tab/CR/LF get a ``'`` prefix.
  No ``<f>`` formula element is ever emitted anywhere in the package.
- Illegal XML 1.0 characters (0x00-0x08, 0x0B, 0x0C, 0x0E-0x1F, surrogates, U+FFFE/FFFF)
  are replaced by U+FFFD and counted in ``sanitized_chars`` on the ``meta`` sheet.
- Each worksheet is streamed to a disk spool file (bounded RAM for 100k+ rows) and
  zipped via streaming ``ZipFile.open`` into a temp zip in the destination directory,
  moved over ``target`` with ``os.replace`` only after complete close. Cancellation
  or errors remove the temp zip and leave any pre-existing target untouched.

Deterministic ``meta`` key order (produced by application/export_xlsx.py and kept last
in the workbook; data sheet name is the layout id ``rows``/``long``/``aligned``):
``format``, ``version``, ``xlsx_meta_version``, ``run_id``, ``source``, ``layout``,
``header_json``, ``alignment_method``, ``base_series``, ``method``, ``max_gap_ms``,
``max_row_skew_ms``, ``count_rows``, ``count_samples``, ``count_journal_records``,
``count_dropped``, ``dropped_samples``, ``clean_finished``, ``outcome``,
``sanitized_chars`` (plus optional sorted ``dropped_<series>`` entries).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from xml.sax.saxutils import escape
import zipfile

type CellValue = int | float | str | None

SHEET_NAME_MAX = 31
FORBIDDEN_SHEET_CHARS = frozenset("[]:*?/\\")
META_SHEET_NAME = "meta"

_BAD_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)
_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

ProgressFn = Callable[[int, int], None]
CancelFn = Callable[[], bool]


class XlsxCancelledError(Exception):
    """Workbook write stopped by ``cancel_check`` before touching target."""


@dataclass(frozen=True, slots=True)
class SheetSpec:
    name: str
    rows: Iterable[Sequence[CellValue]]
    header: Sequence[str] = ()
    expected_rows: int = 0


@dataclass(frozen=True, slots=True)
class XlsxWriteSummary:
    path: Path
    sheet_names: tuple[str, ...]
    sheet_rows: tuple[tuple[str, int], ...]
    sanitized_chars: int = 0


@dataclass(slots=True)
class _SheetStat:
    name: str
    rows: int
    spool: Path


def guard_xlsx_text(text: str) -> str:
    """Formula-safe text guard (BOM-stripping, AD 6.7 chars after whitespace)."""
    cleaned = text.lstrip("\ufeff")
    if cleaned.startswith(("\t", "\r", "\n")) or cleaned.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + cleaned
    return cleaned


def sanitize_xml_text(text: str) -> tuple[str, int]:
    """Replace illegal XML 1.0 chars with U+FFFD and return (clean, count)."""
    return _BAD_XML_RE.subn("\ufffd", text)


def validate_sheet_names(names: Sequence[str]) -> None:
    """Assert Excel sheet-name constraints and case-insensitive uniqueness."""
    seen: set[str] = set()
    for name in names:
        if not 1 <= len(name) <= SHEET_NAME_MAX:
            raise ValueError("sheet name length out of range")
        if any(ch in FORBIDDEN_SHEET_CHARS for ch in name):
            raise ValueError("forbidden character in sheet name")
        if name.startswith("'") or name.endswith("'"):
            raise ValueError("sheet name starts or ends with apostrophe")
        key = name.casefold()
        if key in seen:
            raise ValueError("duplicate sheet name")
        seen.add(key)


def col_letter(index: int) -> str:
    out = ""
    n = index + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _cell_xml(ref: str, value: CellValue) -> tuple[str, int]:
    if value is None:
        return f'<c r="{ref}"/>', 0
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"><v>{1 if value else 0}</v></c>', 0
    if isinstance(value, int):
        if value.bit_length() <= 4096:
            return f'<c r="{ref}"><v>{value}</v></c>', 0
        value = str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return f'<c r="{ref}"/>', 0
        return f'<c r="{ref}"><v>{repr(value)}</v></c>', 0
    clean, count = sanitize_xml_text(guard_xlsx_text(value))
    attrs = ' xml:space="preserve"' if (clean[:1].isspace() or clean[-1:].isspace()) else ""
    escaped = escape(clean, {"\r": "&#13;"})
    return f'<c r="{ref}" t="inlineStr"><is><t{attrs}>{escaped}</t></is></c>', count


def _write_sheet_spool(
    spool: Path,
    rows: Iterable[Sequence[CellValue]],
    header: Sequence[str],
    progress: ProgressFn | None,
    cancel_check: CancelFn | None,
    *,
    expected_rows: int | None = None,
) -> tuple[int, int]:
    """Write one worksheet XML to ``spool``; return (row_count_excl_header, sanitized)."""
    total_hint = expected_rows if expected_rows is not None else 0
    written = 0
    sanitized = 0
    with open(spool, "w", encoding="utf-8", newline="") as f:
        f.write(
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<worksheet xmlns="{_MAIN_NS}"><sheetData>'
        )
        row_no = 1
        if header:
            parts: list[str] = []
            for i, h in enumerate(header):
                xml, cnt = _cell_xml(f"{col_letter(i)}{row_no}", h)
                parts.append(xml)
                sanitized += cnt
            f.write(f'<row r="{row_no}">{"".join(parts)}</row>')
            row_no += 1
        for row in rows:
            if cancel_check is not None and cancel_check():
                raise XlsxCancelledError("xlsx cancelled")
            row_parts: list[str] = []
            for i, cell in enumerate(row):
                xml, cnt = _cell_xml(f"{col_letter(i)}{row_no}", cell)
                row_parts.append(xml)
                sanitized += cnt
            f.write(f'<row r="{row_no}">{"".join(row_parts)}</row>')
            row_no += 1
            written += 1
            if written % 256 == 0 and progress is not None:
                progress(written, max(total_hint, written + 1) if total_hint > 0 else written + 1)
        f.write("</sheetData></worksheet>")
    return written, sanitized


_SHEET_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
_WB_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
_RELS_CT = "application/vnd.openxmlformats-package.relationships+xml"


def _content_types(count: int) -> bytes:
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{_SHEET_CT}"/>'
        for i in range(1, count + 1)
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{_CONTENT_NS}">'
        f'<Default Extension="rels" ContentType="{_RELS_CT}"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{_WB_CT}"/>'
        f"{overrides}</Types>"
    )
    return xml.encode("utf-8")


def _root_rels() -> bytes:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_PKG_REL_NS}">'
        f'<Relationship Id="rId1" Type="{_REL_NS}/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    return xml.encode("utf-8")


def _workbook_xml(sheets: Sequence[str]) -> bytes:
    items = "".join(
        f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>'
        for i, name in enumerate(sheets, start=1)
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{_MAIN_NS}" xmlns:r="{_REL_NS}"><sheets>{items}</sheets></workbook>'
    )
    return xml.encode("utf-8")


def _workbook_rels(count: int) -> bytes:
    items = "".join(
        f'<Relationship Id="rId{i}" Type="{_REL_NS}/worksheet" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, count + 1)
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{_PKG_REL_NS}">{items}</Relationships>'
    )
    return xml.encode("utf-8")


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    return info


def _is_protected_target(dest: Path, protected: Iterable[Path | str]) -> bool:
    for item in protected:
        p = Path(item)
        if dest == p.resolve() or dest == p.absolute():
            return True
    return False


def _resolve_dest(target: Path | str, protected: Iterable[Path | str]) -> Path:
    raw_target = Path(target)
    if not raw_target.name or raw_target.name in (".", ".."):
        raise ValueError("invalid target file name")
    if raw_target.is_symlink() or raw_target.is_junction():
        raise ValueError("refuse symlink target")
    if raw_target.exists() and not raw_target.is_file():
        raise ValueError("target is not a regular file")
    if _is_protected_target(raw_target, protected) or raw_target.name == "journal.jsonl":
        raise ValueError("refuse protected source path")
    if raw_target.suffix.lower() != ".xlsx":
        raw_target = raw_target.with_name(raw_target.name + ".xlsx")
    dest = raw_target.parent.resolve() / raw_target.name
    if _is_protected_target(dest, protected):
        raise ValueError("refuse protected source path")
    return dest


def _prepare_meta_rows(
    rows: Iterable[Sequence[CellValue]],
    data_sanitized: int,
) -> list[Sequence[CellValue]]:
    meta_rows = list(rows)
    pre_san = 0
    for row in meta_rows:
        for cell in row:
            if isinstance(cell, str):
                _, c = sanitize_xml_text(guard_xlsx_text(cell))
                pre_san += c
    total = data_sanitized + pre_san
    adjusted: list[Sequence[CellValue]] = []
    replaced = False
    for row in meta_rows:
        if row and row[0] == "sanitized_chars":
            adjusted.append(("sanitized_chars", total))
            replaced = True
        else:
            adjusted.append(row)
    if not replaced:
        adjusted.append(("sanitized_chars", total))
    return adjusted


def _spool_sheets(
    sheets: Sequence[SheetSpec],
    spool_root: Path,
    progress: ProgressFn | None,
    cancel_check: CancelFn | None,
) -> tuple[list[_SheetStat], int]:
    stats: list[_SheetStat] = []
    total_sanitized = 0
    names = [s.name for s in sheets]
    last_idx = len(sheets) - 1
    for idx, spec in enumerate(sheets):
        if cancel_check is not None and cancel_check():
            raise XlsxCancelledError("xlsx cancelled")
        spool = spool_root / f"sheet{idx + 1}.xml"
        if spec.name == META_SHEET_NAME and idx == last_idx:
            rows_arg: Iterable[Sequence[CellValue]] = _prepare_meta_rows(spec.rows, total_sanitized)
            prog_arg: ProgressFn | None = None
        else:
            rows_arg = spec.rows
            prog_arg = progress
        n_rows, san = _write_sheet_spool(
            spool, rows_arg, spec.header, prog_arg, cancel_check, expected_rows=spec.expected_rows
        )
        total_sanitized += san
        stats.append(_SheetStat(spec.name, n_rows, spool))
        assert names[idx] == spec.name
    return stats, total_sanitized


def _write_zip(tmp_zip: Path, stats: Sequence[_SheetStat], cancel_check: CancelFn | None) -> None:
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(_zip_info("[Content_Types].xml"), _content_types(len(stats)))
        zf.writestr(_zip_info("_rels/.rels"), _root_rels())
        zf.writestr(_zip_info("xl/workbook.xml"), _workbook_xml([s.name for s in stats]))
        zf.writestr(_zip_info("xl/_rels/workbook.xml.rels"), _workbook_rels(len(stats)))
        for idx, st in enumerate(stats, start=1):
            if cancel_check is not None and cancel_check():
                raise XlsxCancelledError("xlsx cancelled")
            with (
                open(st.spool, "rb") as src,
                zf.open(_zip_info(f"xl/worksheets/sheet{idx}.xml"), mode="w") as out,
            ):
                shutil.copyfileobj(src, out, length=65536)


def write_xlsx(
    target: Path | str,
    sheets: Sequence[SheetSpec],
    *,
    progress: ProgressFn | None = None,
    cancel_check: CancelFn | None = None,
    protected: Iterable[Path | str] = (),
) -> XlsxWriteSummary:
    """Atomically write a multi-sheet XLSX workbook; never emits ``<f>`` formulas."""
    if not sheets:
        raise ValueError("workbook needs at least one sheet")
    validate_sheet_names([s.name for s in sheets])
    dest = _resolve_dest(target, protected)
    dest_dir = dest.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest_dir))
    os.close(tmp_fd)
    tmp_zip = Path(tmp_name)
    try:
        with tempfile.TemporaryDirectory(prefix="protobench-xlsx-spool-") as spool_dir:
            stats, total_sanitized = _spool_sheets(sheets, Path(spool_dir), progress, cancel_check)
            _write_zip(tmp_zip, stats, cancel_check)
        if dest.is_symlink() or dest.is_junction():
            raise ValueError("refuse symlink target")
        if progress is not None:
            total_rows = sum(s.rows for s in stats)
            progress(total_rows, total_rows)
        if cancel_check is not None and cancel_check():
            raise XlsxCancelledError("xlsx cancelled")
        os.replace(tmp_zip, dest)
        tmp_zip.unlink(missing_ok=True)
    except BaseException:
        tmp_zip.unlink(missing_ok=True)
        raise

    return XlsxWriteSummary(
        path=dest,
        sheet_names=tuple(s.name for s in stats),
        sheet_rows=tuple((s.name, s.rows) for s in stats),
        sanitized_chars=total_sanitized,
    )
