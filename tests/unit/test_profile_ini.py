"""The A59 INI pre-parser, the writer and the start-up check of the settings file."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from protobench.application.settings.profile import ProfileFormatError, ProfileImportError
from protobench.infrastructure import profile_ini
from protobench.infrastructure.profile_ini import (
    MAX_BYTES,
    IniProfileFile,
    atomic_write,
    check_settings_file,
    parse_ini,
    read_limited,
    render_ini,
)


def parse(text: str) -> tuple[dict[str, str], list[str]]:
    parsed = parse_ini(text.encode("utf-8"))
    return parsed.entries, [i.code for i in parsed.refused]


@pytest.mark.parametrize(
    ("text", "entries"),
    [
        ("", {}),
        ("; comment\n\n[ui]\ntheme=dark\n", {"ui/theme": "dark"}),
        ("[ui]\r\ntheme = dark  \r\n", {"ui/theme": "dark"}),
        ("[ui]\rtheme=dark\r", {"ui/theme": "dark"}),
        ('[ui]\ntheme="dark"\n', {"ui/theme": "dark"}),
        (
            '[ui]\ntheme = "  spaced, with comma; and semicolon"  \n',
            {"ui/theme": "  spaced, with comma; and semicolon"},
        ),
        ("[ui]\ntheme=dark ; trailing comment\n", {"ui/theme": "dark"}),
        ('[ui]\ntheme="a\\"b\\\\c\\n\\r\\t"\n', {"ui/theme": 'a"b\\c\n\r\t'}),
        ('[ui]\ntheme=a\\"q\\"\n', {"ui/theme": 'a"q"'}),
        ("[ui]\ntheme=a\\t\n", {"ui/theme": "a\t"}),
        ("[window]\nmain\\geometry=AAAA\n", {"window/main/geometry": "AAAA"}),
        ("[ui]\ntheme=\n", {"ui/theme": ""}),
        ("\ufeff[ui]\ntheme=x\n", {"ui/theme": "x"}),
        ("[ui]\ntheme=a@b\n", {"ui/theme": "a@b"}),
        ("[ui]\ntheme=\u0436\n", {"ui/theme": "\u0436"}),
    ],
)
def test_accepted(text: str, entries: dict[str, str]) -> None:
    assert parse(text) == (entries, [])


def test_bom_bytes() -> None:
    assert parse_ini(b"\xef\xbb\xbf[ui]\ntheme=x\n").entries == {"ui/theme": "x"}


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("[ui]\ntheme=@Variant(x)\n", "profile.error.variant_value"),
        ("[ui]\ntheme=@Variant(\\0)\n", "profile.error.bad_escape"),
        ('[ui]\ntheme="@Variant(x)"\n', "profile.error.variant_value"),
        ("[ui]\ntheme=  @ByteArray(x)\n", "profile.error.variant_value"),
        ("[ui]\ntheme=@@x\n", "profile.error.variant_value"),
        ("[ui]\ntheme=\\x40Variant\n", "profile.error.bad_escape"),
        ("[ui]\ntheme=a\\0\n", "profile.error.bad_escape"),
        ("[ui]\ntheme=a, b\n", "profile.error.list_value"),
        ('[ui]\ntheme="a" "b"\n', "profile.error.bad_quotes"),
        ('[ui]\ntheme="a"x\n', "profile.error.bad_quotes"),
        ('[ui]\ntheme=a"b"\n', "profile.error.bad_quotes"),
        ("[ui]\nTheme=x\n", "profile.error.bad_key"),
        ("[ui]\nthe me=x\n", "profile.error.bad_key"),
        ("[ui]\ntheme%40=x\n", "profile.error.bad_key"),
        ("theme=x\n", "profile.error.bad_key"),
        ("[ui]\na\\\\b=x\n", "profile.error.bad_key"),
    ],
)
def test_refused_entries(text: str, code: str) -> None:
    entries, codes = parse(text)
    assert entries == {}
    assert codes == [code]


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"\xff\xfe", "profile.error.encoding"),
        (b"[ui]\ntheme=a\x00\n", "profile.error.control_char"),
        (b"[ui]\ntheme=a\x1b\n", "profile.error.control_char"),
        (b"[ui]\ntheme=a\x7f\n", "profile.error.control_char"),
        (b'[ui]\ntheme="open\n', "profile.error.open_quote"),
        (b"[ui]\ntheme=a\\\nb\n", "profile.error.continuation"),
        (b"[ui]\njust words\n", "profile.error.no_equals"),
        (b"[UI]\n", "profile.error.bad_section"),
        (b"[ui\n", "profile.error.bad_section"),
        (b"[ui/x]\n", "profile.error.bad_section"),
        (b"[general]\nfoo=1\n", "profile.error.bad_section"),
        (b"[ui]\ntheme=a\ntheme=b\n", "profile.error.duplicate"),
        (b"[ui]\ntheme=a\n[ui]\ntheme=b\n", "profile.error.duplicate"),
        (b" " * (MAX_BYTES + 1), "profile.error.too_large"),
    ],
)
def test_refused_files(data: bytes, code: str) -> None:
    with pytest.raises(ProfileFormatError) as info:
        parse_ini(data)
    assert info.value.issue.code == code


def test_line_numbers_in_issues() -> None:
    parsed = parse_ini(b"[ui]\nok=1\nbad=@x\n")
    assert parsed.refused[0].arguments() == {"line": "3"}


def test_render_is_read_back() -> None:
    entries = {
        "ui/theme": 'q"uote\\back\nline\rcr\ttab; semi, comma  ',
        "window/main/geometry": "AdnQywAD",
        "keys/file_new_session": '["Ctrl+T"]',
        "ui/language": "",
    }
    text = render_ini(entries)
    assert text.startswith("; ProtoBench settings profile\n")
    assert "[window]\nmain\\geometry=" in text
    assert parse_ini(text.encode("utf-8")).entries == entries


@pytest.mark.parametrize(
    "entries",
    [{"Bad": "x"}, {"ui/theme": "@x"}, {"ui/theme": "a\x01"}, {"ui": "x"}, {"general/a": "x"}],
)
def test_render_refuses(entries: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        render_ini(entries)


def test_read_limited(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"x" * 20)
    assert read_limited(path, 5) == b"x" * 6


def test_atomic_write_replaces_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "sub" / "f.ini"
    atomic_write(path, b"one")
    atomic_write(path, b"two")
    assert path.read_bytes() == b"two"

    def broken(_fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "fsync", broken)
    with pytest.raises(OSError):
        atomic_write(path, b"three")
    assert path.read_bytes() == b"two"
    assert sorted(p.name for p in path.parent.iterdir()) == ["f.ini"]


def test_ini_profile_file(tmp_path: Path) -> None:
    files = IniProfileFile()
    path = tmp_path / "p.ini"
    files.save(path, {"ui/theme": "dark"})
    assert files.load(path) == {"ui/theme": "dark"}
    path.write_text("[ui]\ntheme=@Variant(x)\n", encoding="utf-8")
    with pytest.raises(ProfileImportError) as info:
        files.load(path)
    assert info.value.issues[0].code == "profile.error.variant_value"


KNOWN = frozenset({"ui/theme", "ui/language"})


def test_startup_check_without_a_file(tmp_path: Path) -> None:
    check = check_settings_file(tmp_path / "none.ini", KNOWN)
    assert (check.dropped, check.moved_to, check.format_error) == ((), None, None)


def test_startup_check_keeps_a_clean_file(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    path.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    assert check_settings_file(path, KNOWN).moved_to is None
    assert path.read_text(encoding="utf-8") == "[ui]\ntheme=dark\n"


def test_startup_check_drops_bad_and_unknown_entries(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    original = "[ui]\ntheme=dark\nlanguage=@Variant(x)\nold=1\n"
    path.write_text(original, encoding="utf-8")
    check = check_settings_file(path, KNOWN)
    assert [i.code for i in check.dropped] == [
        "profile.error.variant_value",
        "profile.error.unknown_key",
    ]
    assert check.moved_to is not None
    assert check.moved_to.name.startswith("s.ini.rejected-")
    assert check.moved_to.read_text(encoding="utf-8") == original
    assert parse_ini(path.read_bytes()).entries == {"ui/theme": "dark"}


def test_startup_check_moves_a_refused_file_aside(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    path.write_bytes(b"[ui]\ntheme=\x00\n")
    check = check_settings_file(path, KNOWN)
    assert check.format_error is not None
    assert check.format_error.code == "profile.error.control_char"
    assert not path.exists()
    assert check.moved_to is not None and check.moved_to.exists()


def test_closing_quote_is_found_after_escapes() -> None:
    assert profile_ini._closing_quote('"a\\"b"') == 5  # pyright: ignore[reportPrivateUsage]
