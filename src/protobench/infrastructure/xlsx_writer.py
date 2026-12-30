"""Compatibility imports for :mod:`protobench_storage.xlsx_writer`."""

from protobench_storage.xlsx_writer import (
    CancelFn as CancelFn,
    CellValue as CellValue,
    col_letter as col_letter,
    FORBIDDEN_SHEET_CHARS as FORBIDDEN_SHEET_CHARS,
    guard_xlsx_text as guard_xlsx_text,
    META_SHEET_NAME as META_SHEET_NAME,
    ProgressFn as ProgressFn,
    sanitize_xml_text as sanitize_xml_text,
    SHEET_NAME_MAX as SHEET_NAME_MAX,
    SheetSpec as SheetSpec,
    validate_sheet_names as validate_sheet_names,
    write_xlsx as write_xlsx,
    XlsxCancelledError as XlsxCancelledError,
    XlsxWriteSummary as XlsxWriteSummary,
)
