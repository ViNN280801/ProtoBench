"""The i18n stage (quality gates section 2, CI spec section 3).

Fails on: a dictionary that does not load (syntax, header, plural forms, template grammar);
different key sets or kinds; an empty, ``TODO`` or ``???`` value; unequal placeholders; a
Russian value without Cyrillic (English left in), an English value with Cyrillic;
typography (em or en dash, the letter "yo", a decimal comma); a missing key used in code;
an orphan key; a letter literal passed to a widget call; Cyrillic in Python code.
"""

from __future__ import annotations

import ast
import re
import sys
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from buildtools.workspace import source_roots

ROOT = Path(__file__).resolve().parent.parent
SOURCES = source_roots(ROOT)
PACKAGE = ROOT / "src" / "protobench"
RESOURCES = PACKAGE / "resources"
LOCALES = RESOURCES / "locales"
CODE_ROOTS = (*SOURCES, ROOT / "tests", ROOT / "buildtools", ROOT / "ci.py", ROOT / "deploy.py")

sys.path[:0] = map(str, SOURCES)

from protobench.application.i18n.catalogue import Catalogue, CatalogueError, load_catalogue  # noqa: E402
from protobench.application.i18n.format import placeholders  # noqa: E402

CYRILLIC = re.compile(r"[\u0400-\u04ff]")
LATIN = re.compile(r"[A-Za-z]")
LETTER = re.compile(r"[^\W\d_]")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")
BAD_MARKERS = ("TODO", "???", "FIXME", "XXX")
DASHES = ("\u2013", "\u2014")
YO = ("\u0451", "\u0401")
DECIMAL_COMMA = re.compile(r"\d,\d")
#: Values that are the same in every language (names, symbols).
SAME_EVERYWHERE = frozenset(
    {
        "app.name",
        "languages.en",
        "languages.ru",
        "profile.change_line",
        "terminal.mode.hex",
        "monitor.end.crlf",
        "usb.hex",
        "workspace.serial",
        "workspace.udp",
        "workspace.usb",
        "workspace.hid",
        "workspace.ethernet",
    }
)
WIDGET_METHODS = frozenset(
    {
        "setText", "setWindowTitle", "setToolTip", "setStatusTip", "setWhatsThis",
        "setPlaceholderText",
        "setTitle", "setTabText", "setTabToolTip", "addTab", "insertTab", "addItem", "addItems",
        "insertItem", "setItemText", "setAccessibleName", "setAccessibleDescription", "showMessage",
        "setLabelText", "setOkButtonText", "setCancelButtonText", "setInformativeText",
        "setDetailedText", "addAction", "addMenu", "setHorizontalHeaderLabels", "setHeaderLabels",
        "setSuffix", "setPrefix", "setSpecialValueText", "inform", "ask", "information", "warning",
        "critical", "question", "getText", "getOpenFileName", "getSaveFileName", "addButton",
    }
)  # fmt: skip
#: Developer log calls are not user-visible text.
LOGGERS = frozenset({"_log", "log", "logger", "logging"})
WIDGET_CLASSES = frozenset(
    {
        "QLabel", "QPushButton", "QToolButton", "QCheckBox", "QRadioButton", "QGroupBox", "QAction",
        "QMenu", "QMessageBox", "QTableWidgetItem", "QTreeWidgetItem", "QListWidgetItem",
        "QLineEdit",
    }
)  # fmt: skip


@dataclass
class Report:
    """Defects found, one line each."""

    defects: list[str] = field(default_factory=lambda: [])

    def add(self, text: str) -> None:
        """Record a defect."""
        self.defects.append(text)


def forms(message: object) -> dict[str, str]:
    """Plural forms of a message (a plain text is the form ``text``)."""
    if isinstance(message, str):
        return {"text": message}
    assert isinstance(message, dict)
    return {str(k): str(v) for k, v in message.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def check_catalogues(cats: dict[str, Catalogue], report: Report) -> None:
    """Key sets, kinds, values, placeholders, language, typography."""
    en, ru = cats["en"].messages, cats["ru"].messages
    for key in sorted(set(en) ^ set(ru)):
        report.add(f"key {key}: only in {'en' if key in en else 'ru'}")
    for key in sorted(set(en) & set(ru)):
        e, r = forms(en[key]), forms(ru[key])
        if ("text" in e) != ("text" in r):
            report.add(f"key {key}: plain text in one language, plural in the other")
        holders_e = {h for v in e.values() for h in placeholders(v)}
        holders_r = {h for v in r.values() for h in placeholders(v)}
        if holders_e != holders_r:
            report.add(
                f"key {key}: placeholders differ: en {sorted(holders_e)}, ru {sorted(holders_r)}"
            )
        for lang, values in (("en", e), ("ru", r)):
            for form, value in values.items():
                for defect in value_defects(lang, key, value):
                    report.add(f"{lang} {key} [{form}]: {defect}")


def value_defects(lang: str, key: str, value: str) -> list[str]:
    """Defects of one dictionary text."""
    found: list[str] = []
    checks = (
        (not value.strip(), "empty"),
        (any(m in value for m in BAD_MARKERS), "unfinished marker"),
        (any(d in value for d in DASHES), "em or en dash"),
        (any(y in value for y in YO), "the letter yo"),
        (bool(DECIMAL_COMMA.search(value)), "decimal comma"),
    )
    found.extend(text for bad, text in checks if bad)
    if key not in SAME_EVERYWHERE:
        if lang == "ru" and LATIN.search(value) and not CYRILLIC.search(value):
            found.append("no Cyrillic (untranslated?)")
        if lang == "en" and CYRILLIC.search(value):
            found.append("Cyrillic in English")
    return found


def python_files() -> Iterator[Path]:
    """Every Python file of the repository that the guard covers."""
    for root in CODE_ROOTS:
        if root.is_file():
            yield root
        elif root.is_dir():
            yield from (p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _letter_literal(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return bool(LETTER.search(node.value))
    if isinstance(node, ast.JoinedStr):
        return any(_letter_literal(v) for v in node.values if isinstance(v, ast.Constant))
    return False


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return ""


@dataclass
class CodeScan:
    """Keys used in code: exact literals, dynamic prefixes, keys of ``t()`` calls."""

    literals: set[str] = field(default_factory=lambda: set[str]())
    prefixes: set[str] = field(default_factory=lambda: set[str]())
    required: set[tuple[str, str]] = field(default_factory=lambda: set[tuple[str, str]]())


def _collect_keys(node: ast.AST, scan: CodeScan) -> None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        text = node.value
        if KEY_RE.match(text):
            scan.literals.add(text)
        elif text.endswith(".") and KEY_RE.match(text + "x"):
            scan.prefixes.add(text)
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        if (
            isinstance(first, ast.Constant)
            and isinstance(first.value, str)
            and first.value.endswith(".")
        ):
            scan.prefixes.add(first.value)


def _is_log_call(node: ast.Call) -> bool:
    receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
    return isinstance(receiver, ast.Name) and receiver.id in LOGGERS


def scan_source(
    path: Path, source: str, scan: CodeScan, report: Report, check_widgets: bool
) -> None:
    """Collect keys and widget-call defects of one file.

    ``check_widgets`` is true for the package: only there are message keys required to
    exist (tests build their own dictionaries) and widget calls checked for letters."""
    where = path.relative_to(ROOT)
    for node in ast.walk(ast.parse(source, filename=str(path))):
        _collect_keys(node, scan)
        if not isinstance(node, ast.Call) or _is_log_call(node):
            continue
        name = _call_name(node)
        first = node.args[0] if node.args else None
        if (
            check_widgets
            and name in ("t", "tn", "issue")
            and isinstance(first, ast.Constant)
            and isinstance(first.value, str)
        ):
            scan.required.add((first.value, f"{where}:{node.lineno}"))
        if check_widgets and (name in WIDGET_METHODS or name in WIDGET_CLASSES):
            args = [*node.args, *(k.value for k in node.keywords)]
            if any(_letter_literal(a) for a in args):
                report.add(f"{where}:{node.lineno}: letter literal in {name}()")


def resource_keys() -> set[str]:
    """Keys referenced by resource files: action labels and theme names."""
    keys: set[str] = set()
    actions = tomllib.loads((RESOURCES / "actions.toml").read_text("utf-8"))
    for table in actions.values():
        if isinstance(table, dict) and "label" in table:
            keys.add(str(table["label"]))  # pyright: ignore[reportUnknownArgumentType]
    for theme in (RESOURCES / "themes").glob("*.toml"):
        doc = tomllib.loads(theme.read_text("utf-8"))
        if "name_key" in doc:
            keys.add(str(doc["name_key"]))
    return keys


def check_code(cats: dict[str, Catalogue], report: Report, files: Iterable[Path]) -> None:
    """Cyrillic in code, widget literals, missing and orphan keys."""
    scan = CodeScan()
    for path in files:
        source = path.read_text("utf-8")
        for lineno, line in enumerate(source.splitlines(), start=1):
            if CYRILLIC.search(line):
                report.add(f"{path.relative_to(ROOT)}:{lineno}: Cyrillic outside locales/")
        in_package = any(root in path.parents for root in SOURCES)
        scan_source(path, source, scan, report, check_widgets=in_package)
    known = set(cats["en"].messages)
    for key, where in sorted(scan.required):
        if key not in known:
            report.add(f"{where}: missing key {key}")
    used = (scan.literals & known) | resource_keys()
    for key in sorted(known):
        if key not in used and not any(key.startswith(p) for p in scan.prefixes):
            report.add(f"orphan key {key}")
    for key in sorted(resource_keys() - known):
        report.add(f"resource refers to missing key {key}")


def run_checks(locales: Path = LOCALES, files: Iterable[Path] | None = None) -> Report:
    """All checks; ``files`` defaults to every Python file of the repository."""
    report = Report()
    cats: dict[str, Catalogue] = {}
    for lang in ("en", "ru"):
        try:
            cats[lang] = load_catalogue((locales / f"{lang}.toml").read_bytes())
        except (OSError, CatalogueError) as exc:
            report.add(f"{lang}.toml: {exc}")
    if len(cats) < 2:
        return report
    check_catalogues(cats, report)
    check_code(cats, report, python_files() if files is None else files)
    return report


def main() -> int:
    """``python -m buildtools.i18n_check``."""
    report = run_checks()
    for line in report.defects:
        print(line)
    if report.defects:
        print(f"i18n: {len(report.defects)} defect(s)")
        return 1
    print("i18n: dictionaries and code are clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
