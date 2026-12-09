"""Fuzz the A59 INI pre-parser (alone and against ``QSettings``), the i18n engine and the
setting codecs. Profiles and example counts come from ``tests/conftest.py``."""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import cast

import pytest
from hypothesis import assume, event, example, given
from hypothesis import strategies as st
from PySide6.QtCore import QSettings

from protobench.application.i18n.catalogue import CatalogueError, load_catalogue
from protobench.application.i18n.format import (
    TemplateError,
    format_text,
    format_value,
    parse_template,
)
from protobench.application.i18n.plural import CATEGORIES, RULES, category, required_categories
from protobench.application.settings.keys import (
    BoolCodec,
    BytesCodec,
    FloatCodec,
    IntCodec,
    StrCodec,
    StrListCodec,
)
from protobench.application.settings.profile import ProfileFormatError
from protobench.infrastructure.profile_ini import parse_ini, render_ini

IDENT = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True)
VALUE_CHARS = st.sampled_from(
    [
        *' \t"\\;,=@[]%#abcxyz019',
        "\u0436",
        "\u00e9",
        "\u20ac",
        "\ufeff",  # Qt drops it at the start of a value
        "\\n",
        "\\t",
        "\\\\",
    ]
)
RAW_VALUE = st.lists(VALUE_CHARS, max_size=16).map("".join)
SAFE_TEXT = st.text(
    st.characters(exclude_categories=["Cs"], exclude_characters="\x00"), max_size=40
).filter(
    lambda t: (
        not t.startswith("@")
        and not any(ord(c) < 32 and c not in "\t\n\r" or c in "\x7f\ufeff" for c in t)
    )
)


@st.composite
def ini_texts(draw: st.DrawFn) -> str:
    """INI-like text: sections, entries with keys, raw values, comments, blank lines."""
    lines: list[str] = []
    for _ in range(draw(st.integers(0, 6))):
        kind = draw(st.sampled_from(["section", "entry", "entry", "comment", "blank", "junk"]))
        if kind == "section":
            lines.append(f"[{draw(IDENT)}]")
        elif kind == "entry":
            key = "\\".join(draw(st.lists(IDENT, min_size=1, max_size=3)))
            quoted = draw(st.booleans())
            value = draw(RAW_VALUE)
            lines.append(f'{key} = "{value}"' if quoted else f"{key}={value}")
        elif kind == "comment":
            lines.append("; " + draw(RAW_VALUE))
        elif kind == "blank":
            lines.append(draw(st.sampled_from(["", " ", "\t"])))
        else:
            lines.append(draw(RAW_VALUE))
    newline = draw(st.sampled_from(["\n", "\r\n", "\r"]))
    return newline.join(lines) + newline


@given(st.binary(max_size=512))
def test_parser_refuses_bytes_only_with_its_error(data: bytes) -> None:
    try:
        parsed = parse_ini(data)
    except ProfileFormatError:
        return
    assert all(not v.startswith("@") for v in parsed.entries.values())


@given(ini_texts())
@example("[ui]\nkey=a\\\\b\n")
@example('[ui]\nkey="a;b" ; c\n')
@example("[ui]\nkey=\ufeff@ByteArray(abc)\n")
@example("[ui]\nkey=\ufeffdark\n")
def test_parser_agrees_with_qsettings(text: str) -> None:
    """Every file the parser accepts whole is read the same by ``QSettings``."""
    try:
        parsed = parse_ini(text.encode("utf-8"))
    except ProfileFormatError:
        return
    assume(not parsed.refused)
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "f.ini"
        path.write_bytes(text.encode("utf-8"))
        qs = QSettings(str(path), QSettings.Format.IniFormat)
        names = qs.allKeys()
        assert sorted(names) == sorted(parsed.entries)
        for name in names:
            assert qs.value(name) == parsed.entries[name], name


NAMES = (
    st.lists(IDENT, min_size=2, max_size=3)
    .map("/".join)
    .filter(lambda n: not n.startswith("general/"))
)


@given(st.dictionaries(NAMES, SAFE_TEXT, max_size=6))
def test_render_is_read_back_by_both(entries: dict[str, str]) -> None:
    text = render_ini(entries)
    assert parse_ini(text.encode("utf-8")).entries == entries
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "f.ini"
        path.write_text(text, encoding="utf-8")
        qs = QSettings(str(path), QSettings.Format.IniFormat)
        assert {n: qs.value(n) for n in qs.allKeys()} == entries


@given(st.dictionaries(NAMES, SAFE_TEXT, max_size=6))
def test_qsettings_output_is_accepted_whole(entries: dict[str, str]) -> None:
    """What ``QSettings`` writes for facade texts passes the pre-parser unchanged."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "f.ini"
        qs = QSettings(str(path), QSettings.Format.IniFormat)
        for name, value in entries.items():
            qs.setValue(name, value)
        qs.sync()
        del qs
        parsed = parse_ini(path.read_bytes()) if path.exists() else parse_ini(b"")
    assert parsed.refused == ()
    assert parsed.entries == entries


# ----- i18n ----------------------------------------------------------------------------------
@given(st.text(max_size=60))
def test_template_parser_refuses_only_with_its_error(template: str) -> None:
    try:
        parse_template(template)
    except TemplateError as exc:
        assert 0 <= exc.position < len(template)


# A small pool of names, so that a template and the arguments often share a field.
FIELD_NAMES = st.sampled_from(["a", "b", "n"])


@given(
    st.lists(
        st.one_of(
            st.text(st.characters(exclude_characters="{}"), max_size=8),
            st.one_of(FIELD_NAMES, FIELD_NAMES, IDENT).map(lambda n: "{" + n + "}"),
            st.sampled_from(["{{", "}}"]),
        ),
        max_size=8,
    ),
    st.dictionaries(FIELD_NAMES, st.one_of(st.integers(), st.text(max_size=5), st.floats())),
)
def test_format_substitutes_every_known_field(parts: list[str], args: dict[str, object]) -> None:
    template = "".join(parts)
    out = format_text(template, args)
    expected: list[str] = []
    for part in parts:
        if part in ("{{", "}}"):
            expected.append(part[0])
        elif part.startswith("{") and len(part) > 2:
            name = part[1:-1]
            if name in args:
                value = args[name]
                text = format_value(value) if isinstance(value, float) else str(value)
                assert text in out  # every known field's value is in the output
                expected.append(text)
            else:
                assert part in out  # an unknown field stays visible
                expected.append(part)
        else:
            expected.append(part)
    assert out == "".join(expected)


@given(st.binary(max_size=400))
def test_catalogue_loader_refuses_only_with_its_error(data: bytes) -> None:
    try:
        load_catalogue(b'format = 1\nlanguage = "en"\nplural = "en"\n' + data)
    except CatalogueError:
        pass


BMP_TEXT = st.text(
    st.characters(max_codepoint=0xFFFF, exclude_categories=["Cs"]),
    max_size=12,
)
TEXT_VALUES = st.one_of(
    st.sampled_from(["plain", "{name}", "{{x}}", "{", "}", "{a b}", "{1x}", "{{}}"]),
    st.integers(4090, 4100).map(lambda n: "x" * n),  # around the length limit
    IDENT.map(lambda n: "text {" + n + "} text"),
    BMP_TEXT,
)
SEGMENTS = st.one_of(IDENT, IDENT, IDENT, st.sampled_from(["Bad", "x-y", "9a", "other", "one"]))
PLURAL_TABLES = st.sets(st.sampled_from(CATEGORIES), max_size=3).flatmap(
    lambda cats: st.fixed_dictionaries({c: TEXT_VALUES for c in {*cats, "other"}})
)
LEAVES = st.one_of(TEXT_VALUES, TEXT_VALUES, st.integers(-5, 5), PLURAL_TABLES, PLURAL_TABLES)
TREES = st.dictionaries(
    SEGMENTS,
    st.recursive(LEAVES, lambda inner: st.dictionaries(SEGMENTS, inner, max_size=3), max_leaves=8),
    max_size=4,
)


def toml_literal(value: object) -> str:
    """A TOML value: a JSON string is a valid TOML basic string for BMP text."""
    return str(value) if isinstance(value, int) else json.dumps(value)


def render_catalogue(header: tuple[object, str, str], body: dict[str, object]) -> bytes:
    """TOML text of a catalogue: the header keys, then ``body`` as keys and tables."""
    lines = [
        f"format = {header[0]}",
        f"language = {json.dumps(header[1])}",
        f"plural = {json.dumps(header[2])}",
    ]

    def emit(table: dict[str, object], path: list[str]) -> None:
        for key, value in table.items():
            if not isinstance(value, dict):
                lines.append(f"{key} = {toml_literal(value)}")
        for key, value in table.items():
            if isinstance(value, dict):
                lines.append("[" + ".".join([*path, key]) + "]")
                emit(cast("dict[str, object]", value), [*path, key])

    emit(body, [])
    return "\n".join(lines).encode("utf-8")


@given(
    st.tuples(
        st.sampled_from([1] * 12 + [2]),
        st.sampled_from(["en"] * 8 + ["ru", "Bad", "", "x" * 65]),
        st.sampled_from([*RULES, *RULES, *RULES, "nope"]),
    ),
    TREES,
)
@example((1, "en", "en"), {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": "x"}}}}}}}}})
@example((1, "en", "en"), {"a": 1})
@example((1, "en", "en"), {"a": {"one": "x", "other": "y", "few": "z"}})
@example((1, "en", "ru"), {"a": {"one": "x", "other": "y"}})
@example((1, "en", "en"), {"a": "{bad"})
@example((1, "en", "en"), {"Bad": "x"})
@example((1, "en", "en"), {"a": {"b": "ok", "c": {"one": "{n} x", "other": "{n} xs"}}})
def test_catalogue_loader_checks_structured_catalogues(
    header: tuple[object, str, str], body: dict[str, object]
) -> None:
    """Valid TOML reaches the loader's own checks: it loads, or refuses with its error."""
    data = render_catalogue(header, body)
    try:
        catalogue = load_catalogue(data)
    except CatalogueError as exc:
        event(f"refused: {exc.code}")
        return
    event("loaded")
    needed = required_categories(catalogue.plural)
    for key, message in catalogue.messages.items():
        assert all(re.fullmatch(r"[a-z][a-z0-9_]{0,63}", part) for part in key.split("."))
        if isinstance(message, str):
            parse_template(message)
        else:
            assert frozenset(message) == needed
            for text in message.values():
                parse_template(text)


DEEP = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": "x"}}}}}}}}}


@pytest.mark.parametrize(
    ("header", "body", "code"),
    [
        ((1, "en", "en"), {"a": 1}, "not_text"),
        ((1, "en", "en"), {"a": "{bad"}, "bad_template"),
        ((1, "en", "en"), {"a": "x" * 4097}, "text_too_long"),
        ((1, "en", "en"), {"Bad": "x"}, "bad_key"),
        ((1, "en", "en"), DEEP, "too_deep"),
        ((1, "en", "en"), {"a": {"one": "x", "other": "y", "few": "z"}}, "plural_forms"),
        ((1, "en", "ru"), {"a": {"one": "x", "other": "y"}}, "plural_forms"),
        ((2, "en", "en"), {}, "format"),
        ((1, "Bad", "en"), {}, "language"),
        ((1, "en", "nope"), {}, "plural_rule"),
    ],
)
def test_structured_catalogues_reach_each_check(
    header: tuple[object, str, str], body: dict[str, object], code: str
) -> None:
    with pytest.raises(CatalogueError) as info:
        load_catalogue(render_catalogue(header, body))
    assert info.value.code == code


@given(
    st.sampled_from(sorted(RULES)),
    st.one_of(st.integers(), st.decimals(allow_nan=False, allow_infinity=False).map(str)),
)
def test_every_number_has_a_required_category(rule: str, number: int | str) -> None:
    assert category(rule, number) in RULES[rule][0]


# ----- codecs --------------------------------------------------------------------------------
CODECS = (
    StrCodec(),
    BoolCodec(),
    IntCodec(-1000, 1000),
    FloatCodec(-1e6, 1e6),
    StrListCodec(),
    BytesCodec(),
)


@given(st.sampled_from(CODECS), st.text(max_size=80))
def test_codecs_refuse_text_only_with_value_error(codec: object, text: str) -> None:
    try:
        value = codec.decode(text)  # type: ignore[attr-defined]
    except ValueError:
        return
    assert codec.decode(codec.encode(value)) == value  # type: ignore[attr-defined]


@given(
    st.one_of(
        st.tuples(st.just(IntCodec(-1000, 1000)), st.integers(-1000, 1000)),
        st.tuples(st.just(FloatCodec(-1e6, 1e6)), st.floats(-1e6, 1e6)),
        st.tuples(
            st.just(StrListCodec()),
            st.lists(
                st.text(max_size=20).filter(
                    lambda t: not any(ord(c) < 32 or c in "\x7f\ufeff" for c in t)
                ),
                max_size=5,
            ).map(tuple),
        ),
        st.tuples(st.just(BytesCodec()), st.binary(max_size=64)),
        st.tuples(st.just(StrCodec()), SAFE_TEXT),
    )
)
def test_codec_roundtrip(pair: tuple[object, object]) -> None:
    codec, value = pair
    assert codec.decode(codec.encode(value)) == value  # type: ignore[attr-defined]


# ----- the Qt folder scan against QSettings --------------------------------------------------
QT_IDENT = st.from_regex(r"[A-Za-z][A-Za-z0-9_]{0,6}", fullmatch=True)
QT_SEGMENT = st.one_of(QT_IDENT, st.integers(0, 12).map(str))
QT_ITEM = st.one_of(RAW_VALUE, RAW_VALUE.map(lambda v: f'"{v}"'))


@st.composite
def qt_ini_texts(draw: st.DrawFn) -> str:
    """Qt-style files: mixed-case names, digit key segments, lists, ``@Invalid()``."""
    lines: list[str] = []
    for _ in range(draw(st.integers(0, 6))):
        kind = draw(st.sampled_from(["section", "entry", "entry", "list", "list", "invalid"]))
        key = "\\".join(draw(st.lists(QT_SEGMENT, min_size=1, max_size=3)))
        if kind == "section":
            lines.append(f"[{draw(QT_IDENT)}]")
        elif kind == "entry":
            lines.append(f"{key}={draw(RAW_VALUE)}")
        elif kind == "list":
            separator = draw(st.sampled_from([", ", ",", " , "]))
            lines.append(f"{key}={separator.join(draw(st.lists(QT_ITEM, min_size=2, max_size=4)))}")
        else:
            lines.append(
                f"{key}={draw(st.sampled_from(['@Invalid()', ' @Invalid() ', '@Invalid(x)']))}"
            )
    return "[S]\n" + "\n".join(lines) + "\n"


@given(qt_ini_texts())
@example("[S]\nl=a, b\n")
@example('[S]\nl="x, y", "z;w"\n')
@example("[S]\nl=@Invalid()\n")
@example("[S]\nl=\n")
@example("[S]\nl=, \n")
@example("[S]\nc\\0=v\n1\\n=v\n")
@example("[S]\nl=a, @@b\n")
def test_qt_scan_agrees_with_qsettings(text: str) -> None:
    """A Qt file the scan accepts whole is read the same by ``QSettings``: lists as lists of
    texts, ``@Invalid()`` as ``None``, the same keys."""
    try:
        parsed = parse_ini(text.encode("utf-8"), qt_names=True)
    except ProfileFormatError:
        return
    assume(not parsed.refused)
    for items in parsed.qt_values.values():
        event("invalid" if items is None else f"list of {len(items)}")
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "f.ini"
        path.write_bytes(text.encode("utf-8"))
        qs = QSettings(str(path), QSettings.Format.IniFormat)
        names = qs.allKeys()
        assert sorted(names) == sorted([*parsed.entries, *parsed.qt_values])
        for name in names:
            if name in parsed.entries:
                assert qs.value(name) == parsed.entries[name], name
            else:
                items = parsed.qt_values[name]
                assert qs.value(name) == (None if items is None else list(items)), name


QT_NAMES = (
    st.lists(QT_SEGMENT, min_size=1, max_size=3)
    .map(lambda parts: "/".join(["Grp", *parts]))
    .filter(lambda n: n.split("/")[1][0].isalpha())
)


@given(st.dictionaries(QT_NAMES, st.lists(SAFE_TEXT, max_size=4), max_size=5))
def test_qt_scan_accepts_what_qsettings_writes_for_lists(lists: dict[str, list[str]]) -> None:
    """The lists ``QSettings`` writes pass the scan whole and read back as written."""
    with tempfile.TemporaryDirectory() as scratch:
        path = Path(scratch) / "f.ini"
        qs = QSettings(str(path), QSettings.Format.IniFormat)
        for name, items in lists.items():
            qs.setValue(name, items)
        qs.sync()
        del qs
        parsed = parse_ini(path.read_bytes() if path.exists() else b"", qt_names=True)
    assert parsed.refused == ()
    for name, items in lists.items():
        if len(items) == 1:
            assert parsed.entries[name] == items[0]
        elif not items:
            assert parsed.qt_values[name] is None
        else:
            assert parsed.qt_values[name] == tuple(items)
