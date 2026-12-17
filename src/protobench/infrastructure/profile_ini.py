"""Safe pre-parser and writer of settings INI files (architecture A59).

PySide6 ``QSettings`` (IniFormat) runs ``pickle.loads`` on a value ``@Variant(...)`` when the
object is created (PySide6 6.9.3), so no file may reach ``QSettings`` before its text has been
read here. The parser accepts a strict subset of the grammar of ``qsettings.cpp``
(``readIniLine``, ``readIniSection``, ``iniUnescapedStringList``) and refuses everything
else; the subset holds every file that :func:`render_ini` writes and every file ``QSettings``
writes for the values the settings facade stores (text without leading ``@`` and without
control characters other than tab, line feed and carriage return).

Accepted, per physical line (``\\n``, ``\\r`` or ``\\r\\n``): blank lines; comment lines that
start with ``;``; a section ``[name]``; an entry ``key = value``. A value is unquoted (no
``"`` in it) or one quoted string ``"..."`` followed only by spaces; the escapes are ``\\\\``,
``\\"``, ``\\n``, ``\\r`` and ``\\t``. A ``;`` outside quotes ends the value, as in Qt.

Refused: a file over :data:`MAX_BYTES`, not UTF-8, with a NUL or another control character,
a U+FEFF after the file's own byte order mark (``QSettings`` drops it at the start of a value,
which would hide a leading ``@`` from this parser),
a quote left open at the end of a line, a line continuation, a line without ``=``, a
duplicate key, the section ``[general]`` (``QSettings`` reads its keys without the group).
Refused per entry: a key outside the grammar ``section/sub/key`` of lowercase identifiers,
an unknown escape, an unquoted ``,`` (``QSettings`` would read a list) and
any value that starts with ``@`` after unescaping.

The Qt folder scan (``qt_names=True``) also keeps what Qt itself writes, because dropping it
loses the file dialog's sidebar: a list ``a, b`` (items joined by ``", "``, each one plain or
quoted; every item follows the value rules above and none starts with ``@`` after
unescaping, as ``QSettings`` decodes such an item like a value), the exact value
``@Invalid()`` (an empty list) and key segments made of digits (``customColors\\0``).
``@ByteArray``, ``@Variant`` and every other ``@`` value stay refused.
"""

from __future__ import annotations

import errno
import glob
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from protobench.application.settings.keys import NAME_RE, QT_GENERAL_GROUP
from protobench.application.settings.profile import ProfileFormatError, ProfileImportError
from protobench.domain.validation import Issue, issue

MAX_BYTES = 1024 * 1024
_LINE_SPLIT = re.compile(r"\r\n|\r|\n")
_SECTION_RE = re.compile(r"^\[([a-z][a-z0-9_]*)\]$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(?:[\\/][a-z][a-z0-9_]*)*$")
_BAD_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\ufeff]")
_QT_SECTION_RE = re.compile(r"^\[([A-Za-z][A-Za-z0-9_]*)\]$")
_QT_SEGMENT = r"(?:[A-Za-z][A-Za-z0-9_]*|[0-9]+)"
_QT_KEY_RE = re.compile(rf"^{_QT_SEGMENT}(?:[\\/]{_QT_SEGMENT})*$")
KEEP_REJECTED = 5
"""How many ``.rejected-<UTC>`` copies of one file are kept (the newest)."""
_ESCAPES = {"\\": "\\", '"': '"', "n": "\n", "r": "\r", "t": "\t"}
_WRITE_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}
_HEADER = "; ProtoBench settings profile\n"
_QT_INVALID = "@Invalid()"
_NEWER_FORMAT_RE = re.compile(r"[0-9]{1,9}")

QtValue = tuple[str, ...] | None
"""A value only Qt's own files hold: the items of a list, or ``None`` for ``@Invalid()``."""


@dataclass(frozen=True, slots=True)
class ParsedIni:
    """Accepted entries by name and the refused entries.

    ``qt_values`` holds the list values and ``@Invalid()`` values that only the Qt folder scan
    accepts (``qt_names=True``); ``refused_lines`` are the line numbers of ``refused``.
    """

    entries: dict[str, str] = field(default_factory=lambda: {})
    refused: tuple[Issue, ...] = ()
    qt_values: dict[str, QtValue] = field(default_factory=lambda: {})
    refused_lines: tuple[int, ...] = ()


class _EntryRefused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _split_value(raw: str, line_no: int) -> str:
    """Return the value text up to a ``;`` outside quotes; refuse an open quote."""
    in_quotes = False
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\":
            if i + 1 >= len(raw):
                raise ProfileFormatError(issue("profile.error.continuation", line=line_no))
            i += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ";" and not in_quotes:
            return raw[:i]
        i += 1
    if in_quotes:
        raise ProfileFormatError(issue("profile.error.open_quote", line=line_no))
    return raw


def _split_items(value: str) -> list[str]:
    """Split ``value`` at every ``,`` outside quotes (``_split_value`` has checked the quotes)."""
    items: list[str] = []
    start = 0
    in_quotes = False
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            items.append(value[start:i])
            start = i + 1
        i += 1
    items.append(value[start:])
    return items


def _unescape(value: str) -> str:
    """Decode one value of the accepted subset (see the module docstring)."""
    text = value.lstrip(" \t")
    if text.startswith('"'):
        end = _closing_quote(text)
        if text[end + 1 :].strip(" \t"):
            raise _EntryRefused("profile.error.bad_quotes")
        return _decode_escapes(text[1:end], quoted=True)
    return _decode_escapes(text, quoted=False)


def _closing_quote(text: str) -> int:
    i = 1
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == '"':
            return i
        i += 1
    raise _EntryRefused("profile.error.bad_quotes")  # pragma: no cover - _split_value checks


def _decode_escapes(body: str, *, quoted: bool) -> str:
    out: list[str] = []
    chop_limit = 0
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\":
            nxt = body[i + 1] if i + 1 < len(body) else ""
            if nxt not in _ESCAPES:
                raise _EntryRefused("profile.error.bad_escape")
            out.append(_ESCAPES[nxt])
            chop_limit = len(out)
            i += 2
            continue
        if not quoted and ch == ",":
            raise _EntryRefused("profile.error.list_value")
        if not quoted and ch == '"':
            raise _EntryRefused("profile.error.bad_quotes")
        out.append(ch)
        i += 1
    if not quoted:
        while len(out) > chop_limit and out[-1] in (" ", "\t"):
            out.pop()
    return "".join(out)


def _decode_text(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ProfileFormatError(issue("profile.error.too_large", limit=MAX_BYTES))
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ProfileFormatError(issue("profile.error.encoding")) from exc


def _no_variant(decoded: str) -> str:
    """Return ``decoded``; refuse a text that ``QSettings`` would decode as a variant."""
    if decoded.startswith("@"):
        raise _EntryRefused("profile.error.variant_value")
    return decoded


def _qt_value(value: str) -> str | QtValue:
    """Decoded value of a Qt file: a text, a tuple of list items or ``None`` (``@Invalid()``)."""
    items = _split_items(value)
    if len(items) == 1:
        text = _unescape(items[0])
        return None if text == _QT_INVALID else _no_variant(text)
    return tuple(_no_variant(_unescape(item)) for item in items)


def _entry_value(
    section: str | None, raw_key: str, name: str, value: str, *, qt_names: bool = False
) -> str | QtValue:
    """Decoded value of one entry; raise ``_EntryRefused`` for a refused entry."""
    good_key = _QT_KEY_RE.match(raw_key) if qt_names else _KEY_RE.match(raw_key)
    if section is None or not good_key or not (qt_names or NAME_RE.match(name)):
        raise _EntryRefused("profile.error.bad_key")
    return _qt_value(value) if qt_names else _no_variant(_unescape(value))


def parse_ini(data: bytes, *, qt_names: bool = False) -> ParsedIni:
    """Parse INI ``data``; raise :class:`ProfileFormatError` when the file is refused.

    ``qt_names`` accepts what Qt's own settings files hold (see the module docstring):
    mixed-case groups and keys (``[FileDialog]``), digit key segments, lists and
    ``@Invalid()`` (kept in ``qt_values``); every other value rule stays the same.
    """
    section_re = _QT_SECTION_RE if qt_names else _SECTION_RE
    text = _decode_text(data)
    entries: dict[str, str] = {}
    qt_values: dict[str, QtValue] = {}
    refused: list[Issue] = []
    refused_lines: list[int] = []
    section: str | None = None
    for line_no, physical in enumerate(_LINE_SPLIT.split(text), start=1):
        if _BAD_CONTROL.search(physical):
            raise ProfileFormatError(issue("profile.error.control_char", line=line_no))
        line = physical.strip(" \t")
        if not line or line.startswith(";"):
            continue
        if line.startswith("["):
            match = section_re.match(line)
            if match is None:
                raise ProfileFormatError(issue("profile.error.bad_section", line=line_no))
            if match.group(1).casefold() == QT_GENERAL_GROUP:
                raise ProfileFormatError(issue("profile.error.bad_section", line=line_no))
            section = match.group(1)
            continue
        eq = line.find("=")
        if eq < 0:
            raise ProfileFormatError(issue("profile.error.no_equals", line=line_no))
        raw_key = line[:eq].rstrip(" \t")
        value = _split_value(line[eq + 1 :], line_no)
        name = f"{section}/{raw_key.replace(chr(92), '/')}" if section else raw_key
        if name in entries or name in qt_values:
            raise ProfileFormatError(issue("profile.error.duplicate", line=line_no))
        try:
            found = _entry_value(section, raw_key, name, value, qt_names=qt_names)
        except _EntryRefused as exc:
            refused.append(issue(exc.code, line=line_no))
            refused_lines.append(line_no)
            continue
        if isinstance(found, str):
            entries[name] = found
        else:
            qt_values[name] = found
    return ParsedIni(entries, tuple(refused), qt_values, tuple(refused_lines))


def _escape(text: str) -> str:
    out: list[str] = []
    for ch in text:
        if ch in _WRITE_ESCAPES:
            out.append(_WRITE_ESCAPES[ch])
        elif ord(ch) < 0x20 or ch in "\x7f\ufeff":
            raise ValueError("control character in a setting value")
        else:
            out.append(ch)
    return "".join(out)


def render_ini(entries: Mapping[str, str], *, qt_names: bool = False) -> str:
    """Return INI text of ``entries`` that :func:`parse_ini` and ``QSettings`` read back
    (``qt_names``: as for :func:`parse_ini`)."""
    sections: dict[str, list[tuple[str, str]]] = {}
    for name in sorted(entries):
        group_name, _, key_name = name.partition("/")
        good = (
            _QT_SECTION_RE.match(f"[{group_name}]") and _QT_KEY_RE.match(key_name)
            if qt_names
            else NAME_RE.match(name)
        )
        if not good:
            raise ValueError(f"bad setting name {name!r}")
        value = entries[name]
        if value.startswith("@"):
            raise ValueError("setting value starts with @")
        group, _, rest = name.partition("/")
        if group.casefold() == QT_GENERAL_GROUP:
            raise ValueError("the group general is read by QSettings without its name")
        sections.setdefault(group, []).append((rest.replace("/", "\\"), value))
    parts = [_HEADER]
    for group, items in sections.items():
        parts.append(f"\n[{group}]\n")
        parts.extend(f'{key}="{_escape(value)}"\n' for key, value in items)
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class FileSnapshot:
    """Validated bytes and the identity of the regular file they came from."""

    data: bytes
    device: int
    inode: int
    target: Path


def read_snapshot(path: Path, limit: int = MAX_BYTES) -> FileSnapshot:
    """Open without blocking, validate ``fstat`` before reading, and keep the file identity."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except PermissionError:
        if path.is_dir():
            raise _not_a_file(path, stat.S_IFDIR) from None
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _not_a_file(path, info.st_mode)
        target = path.resolve()
        resolved = target.stat()
        if (resolved.st_dev, resolved.st_ino) != (info.st_dev, info.st_ino):
            raise OSError(errno.EBUSY, "file replaced during validation", str(path))
        handle = os.fdopen(fd, "rb")
        fd = -1
        with handle:
            data = handle.read(limit + 1)
        return FileSnapshot(data, info.st_dev, info.st_ino, target)
    finally:
        if fd >= 0:
            os.close(fd)


def read_limited(path: Path, limit: int = MAX_BYTES) -> bytes:
    """Read at most ``limit + 1`` bytes of a regular file (one more tells it is too large)."""
    try:
        return read_snapshot(path, limit).data
    except FileNotFoundError:
        raise _not_a_file(path) from None


def atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to a temporary file next to ``path`` and replace ``path`` with it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class IniProfileFile:
    """:class:`~protobench.application.ports.ProfileFile` over :func:`parse_ini`."""

    def load(self, path: Path) -> dict[str, str]:
        """Return the entries of ``path``; any refused entry refuses the whole file."""
        parsed = parse_ini(read_limited(path))
        if parsed.refused:
            raise ProfileImportError(parsed.refused)
        return parsed.entries

    def save(self, path: Path, entries: Mapping[str, str]) -> None:
        """Write ``entries`` atomically."""
        atomic_write(path, render_ini(entries).encode("utf-8"))


@dataclass(frozen=True, slots=True)
class StartupCheck:
    """Result of :func:`check_settings_file`: what was dropped and where the original went.

    ``unreadable`` is set when the file could not be read, moved or rewritten (an
    ``OSError``); the file is then unchecked and must not be opened by ``QSettings``.
    """

    dropped: tuple[Issue, ...] = ()
    moved_to: Path | None = None
    format_error: Issue | None = None
    unreadable: OSError | None = None


def check_settings_file(
    path: Path, known: frozenset[str], current_format: int | None = None
) -> StartupCheck:
    """Make ``path`` safe for ``QSettings`` before the program opens it.

    A file refused as a whole is moved aside and the program starts with defaults; refused
    entries and unknown keys are dropped and the file is rewritten without them. In both
    cases the original is kept as ``<name>.rejected-<UTC time>`` (the newest
    :data:`KEEP_REJECTED` copies stay). A file whose ``meta/format`` is above
    ``current_format`` comes from a newer version: its unknown keys are kept (they passed
    the grammar and the ``@`` rule, so they are plain text for ``QSettings``).
    """
    try:
        if not path.exists():
            return StartupCheck()
        try:
            parsed = parse_ini(read_limited(path))
        except ProfileFormatError as exc:
            return StartupCheck(moved_to=_move_aside(path), format_error=exc.issue)
        newer = _is_newer(parsed.entries.get(FORMAT_NAME), current_format)
        dropped = list(parsed.refused)
        kept = {n: t for n, t in parsed.entries.items() if newer or n in known}
        dropped.extend(
            issue("profile.error.unknown_key", n, key=n) for n in parsed.entries if n not in kept
        )
        if not dropped:
            return StartupCheck()
        moved = _move_aside(path)
        atomic_write(path, render_ini(kept).encode("utf-8"))
        return StartupCheck(tuple(dropped), moved)
    except OSError as exc:
        return StartupCheck(unreadable=exc)


FORMAT_NAME = "meta/format"


def _not_a_file(path: Path, mode: int | None = None) -> OSError:
    if stat.S_ISDIR(mode) if mode is not None else path.is_dir():
        return IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(path))
    return OSError(errno.EINVAL, "not a regular file", str(path))


def _is_newer(text: str | None, current_format: int | None) -> bool:
    if text is None or current_format is None or not _NEWER_FORMAT_RE.fullmatch(text):
        return False
    return int(text) > current_format


def check_qt_folder(folder: Path) -> list[Path]:
    """Run the settings scan over a folder of Qt's own settings files (``QSettings.setPath``).

    Every ``*.conf`` and ``*.ini`` below ``folder`` is parsed with Qt's own forms allowed
    (see the module docstring). Refused entries (``@ByteArray`` and ``@Variant`` among them)
    are dropped: the file is rewritten from its own lines without them, so that Qt reads the
    rest as before. A file refused as a whole, and a symbolic link (Qt would follow it to
    a file outside the folder), is moved aside; the originals are kept as for
    :func:`check_settings_file`. Return the files that were changed. An ``OSError`` is raised
    to the caller.
    """
    changed: list[Path] = []
    if not folder.is_dir():
        return changed
    for path in sorted(folder.rglob("*")):
        if path.suffix not in (".conf", ".ini"):
            continue
        if path.is_symlink():
            _move_aside(path)
            changed.append(path)
        elif path.is_file() and _scan_qt_file(path):
            changed.append(path)
    return changed


def _scan_qt_file(path: Path) -> bool:
    """Make one Qt file safe; return whether it was changed."""
    data = read_limited(path)
    try:
        parsed = parse_ini(data, qt_names=True)
    except ProfileFormatError:
        _move_aside(path)
        return True
    if not parsed.refused:
        return False
    text = _without_lines(_decode_text(data), parsed.refused_lines)
    _move_aside(path)
    if _parses_whole(text):
        atomic_write(path, text.encode("utf-8"))
    return True


def _without_lines(text: str, numbers: tuple[int, ...]) -> str:
    """``text`` without the physical lines ``numbers`` (counted from 1), joined by ``\\n``."""
    drop = set(numbers)
    return "\n".join(
        line for n, line in enumerate(_LINE_SPLIT.split(text), start=1) if n not in drop
    )


def _parses_whole(text: str) -> bool:
    """Whether the Qt scan accepts ``text`` with nothing refused (a check of the rewrite)."""
    try:
        return not parse_ini(text.encode("utf-8"), qt_names=True).refused
    except ProfileFormatError:
        return False


def _move_aside(path: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    target = path.with_name(f"{path.name}.rejected-{stamp}")
    path.replace(target)
    prune_rejected(path)
    return target


def prune_rejected(path: Path, keep: int = KEEP_REJECTED) -> list[Path]:
    """Delete all but the newest ``keep`` ``.rejected-*`` copies of ``path``; return them."""
    copies = sorted(path.parent.glob(f"{glob.escape(path.name)}.rejected-*"), key=lambda p: p.name)
    old = copies[: max(0, len(copies) - keep)]
    for copy in old:
        copy.unlink(missing_ok=True)
    return old
