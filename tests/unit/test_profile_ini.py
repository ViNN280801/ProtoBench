"""The A59 INI pre-parser, the writer and the start-up check of the settings file."""

from __future__ import annotations

import errno
import os
import sys
import threading
from pathlib import Path

import pytest
from support import needs_read_denial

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


def test_render_refuses_feff_before_a_variant() -> None:
    with pytest.raises(ValueError, match="control character"):
        render_ini({"ui/theme": "\ufeff@Variant(x)"})


def test_read_limited(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(b"x" * 20)
    assert read_limited(path, 5) == b"x" * 6
    with pytest.raises(OSError) as found:
        read_limited(tmp_path / "missing")
    assert found.value.errno == errno.EINVAL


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


def test_a_bom_after_the_file_bom_is_refused() -> None:
    assert parse_ini(b"\xef\xbb\xbf[ui]\ntheme=dark\n").entries == {"ui/theme": "dark"}
    for data in (
        b"[ui]\ntheme=\xef\xbb\xbf@ByteArray(abc)\n",
        b"\xef\xbb\xbf[ui]\ntheme=\xef\xbb\xbfdark\n",
        b'[ui]\ntheme="\\t\xef\xbb\xbf@x"\n',
        b"\xef\xbb\xbf\xef\xbb\xbf[ui]\n",
    ):
        with pytest.raises(ProfileFormatError) as info:
            parse_ini(data)
        assert info.value.issue.code == "profile.error.control_char"


def test_a_folder_as_the_settings_path_is_reported_not_raised(tmp_path: Path) -> None:
    folder = tmp_path / "s.ini"
    folder.mkdir()
    assert isinstance(check_settings_file(folder, KNOWN).unreadable, IsADirectoryError)


@needs_read_denial
def test_unreadable_settings_paths_are_reported_not_raised(tmp_path: Path) -> None:
    locked = tmp_path / "locked.ini"
    locked.write_text("[ui]\ntheme=dark\n", encoding="utf-8")
    locked.chmod(0)
    readonly = tmp_path / "ro"
    readonly.mkdir()
    unknown = readonly / "s.ini"
    unknown.write_text("[ui]\ntheme=dark\nold=1\n", encoding="utf-8")
    readonly.chmod(0o555)
    try:
        assert isinstance(check_settings_file(locked, KNOWN).unreadable, PermissionError)
        check = check_settings_file(unknown, KNOWN)
        assert isinstance(check.unreadable, PermissionError)
        assert unknown.read_text(encoding="utf-8") == "[ui]\ntheme=dark\nold=1\n"
    finally:
        locked.chmod(0o644)
        readonly.chmod(0o755)


def test_a_newer_format_keeps_its_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    text = "[meta]\nformat=2\n\n[ui]\nnew_feature=on\ntheme=dark\nbad=@x\n"
    path.write_text(text, encoding="utf-8")
    check = check_settings_file(path, KNOWN | {"meta/format"}, current_format=1)
    assert [i.code for i in check.dropped] == ["profile.error.variant_value"]
    assert parse_ini(path.read_bytes()).entries == {
        "meta/format": "2",
        "ui/new_feature": "on",
        "ui/theme": "dark",
    }
    path.write_text("[meta]\nformat=1\n\n[ui]\nnew_feature=on\n", encoding="utf-8")
    check = check_settings_file(path, KNOWN | {"meta/format"}, current_format=1)
    assert [i.code for i in check.dropped] == ["profile.error.unknown_key"]
    clean = "[meta]\nformat=2\n\n[ui]\nnew_feature=on\n"
    path.write_text(clean, encoding="utf-8")
    assert check_settings_file(path, KNOWN | {"meta/format"}, 1).moved_to is None
    assert path.read_text(encoding="utf-8") == clean


def test_only_the_newest_rejected_copies_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    for _ in range(profile_ini.KEEP_REJECTED + 3):
        path.write_text("[ui]\nold=1\n", encoding="utf-8")
        check_settings_file(path, KNOWN)
    copies = sorted(tmp_path.glob("s.ini.rejected-*"))
    assert len(copies) == profile_ini.KEEP_REJECTED == 5
    (tmp_path / "other.ini.rejected-1").write_text("x", encoding="utf-8")
    assert profile_ini.prune_rejected(path, keep=2) == copies[:3]
    assert (tmp_path / "other.ini.rejected-1").exists()


QT_FILE = (
    "[FileDialog]\nhistory=file:///home/u\nlastVisited=file:///home/u\nqtVersion=6.9.3\n"
    "shortcuts=file:, file:///home/u\nsidebarWidth=94\ntreeViewHeader=@ByteArray(\\0\\0\\x1)\n"
    "viewMode=Detail\n"
)


def test_qt_folder_scan_drops_refused_entries_of_qt_files(tmp_path: Path) -> None:
    conf = tmp_path / "QtProject.conf"
    conf.write_text(QT_FILE, encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x=@y\n", encoding="utf-8")
    assert profile_ini.check_qt_folder(tmp_path) == [conf]
    # The kept lines are the original ones, unchanged: Qt reads them as before.
    assert conf.read_text(encoding="utf-8") == QT_FILE.replace(
        "treeViewHeader=@ByteArray(\\0\\0\\x1)\n", ""
    )
    again = parse_ini(conf.read_bytes(), qt_names=True)
    assert again.entries == {
        "FileDialog/history": "file:///home/u",
        "FileDialog/lastVisited": "file:///home/u",
        "FileDialog/qtVersion": "6.9.3",
        "FileDialog/sidebarWidth": "94",
        "FileDialog/viewMode": "Detail",
    }
    assert again.qt_values == {"FileDialog/shortcuts": ("file:", "file:///home/u")}
    assert profile_ini.check_qt_folder(tmp_path) == []
    copies = list(tmp_path.glob("QtProject.conf.rejected-*"))
    assert [c.read_text(encoding="utf-8") for c in copies] == [QT_FILE]
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "x=@y\n"


def test_qt_folder_scan_leaves_a_file_of_qt_forms_alone(tmp_path: Path) -> None:
    text = (
        "[FileDialog]\nshortcuts=@Invalid()\nhistory=file:///a, file:///b\n"
        'places="x, y", z\n\n[Qt]\ncustomColors\\0=ff\n\n[Arr]\n1\\name=n\n'
    )
    conf = tmp_path / "QtProject.conf"
    conf.write_text(text, encoding="utf-8")
    assert profile_ini.check_qt_folder(tmp_path) == []
    assert conf.read_text(encoding="utf-8") == text
    assert list(tmp_path.glob("*.rejected-*")) == []


def test_qt_folder_scan_keeps_comments_blank_lines_and_line_endings_apart(
    tmp_path: Path,
) -> None:
    conf = tmp_path / "App.ini"
    conf.write_bytes(b"; note\r\n[A]\r\nk=@Variant(x)\r\n\r\nl=a, b\r\nm=@@x\r\n")
    assert profile_ini.check_qt_folder(tmp_path) == [conf]
    assert conf.read_text(encoding="utf-8") == "; note\n[A]\n\nl=a, b\n"


@pytest.mark.parametrize("broken", ["[General]\nx=1\n", "[S]\nk=@Variant(x)\n"])
def test_qt_folder_scan_moves_a_file_aside_when_the_rewrite_would_not_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    conf = tmp_path / "QtProject.conf"
    conf.write_text("[S]\nk=@Variant(x)\nok=1\n", encoding="utf-8")
    monkeypatch.setattr(profile_ini, "_without_lines", lambda _text, _numbers: broken)
    assert profile_ini.check_qt_folder(tmp_path) == [conf]
    assert not conf.exists()
    assert len(list(tmp_path.glob("QtProject.conf.rejected-*"))) == 1


@pytest.mark.parametrize("target_kind", ["file", "folder", "dangling"])
def test_qt_folder_scan_moves_a_symlink_aside_not_its_target(
    tmp_path: Path, target_kind: str
) -> None:
    private = tmp_path / "private"
    private.mkdir()
    outside = tmp_path / "outside"
    if target_kind == "file":
        outside.write_text("[S]\nk=1\n", encoding="utf-8")
    elif target_kind == "folder":
        outside.mkdir()
        (outside / "x.conf").write_text("[S]\nk=1\n", encoding="utf-8")
    link = private / "QtProject.conf"
    try:
        link.symlink_to(outside, target_is_directory=target_kind == "folder")
    except OSError:
        pytest.skip("symbolic links are not available")
    assert profile_ini.check_qt_folder(private) == [link]
    assert not link.exists() and not link.is_symlink()
    [moved] = private.glob("QtProject.conf.rejected-*")
    assert moved.is_symlink()
    if target_kind == "file":
        assert outside.read_text(encoding="utf-8") == "[S]\nk=1\n"
    elif target_kind == "folder":
        assert (outside / "x.conf").read_text(encoding="utf-8") == "[S]\nk=1\n"
    assert profile_ini.check_qt_folder(private) == []


def qt_parse(text: str) -> tuple[dict[str, str], dict[str, tuple[str, ...] | None], list[str]]:
    parsed = parse_ini(text.encode("utf-8"), qt_names=True)
    return parsed.entries, parsed.qt_values, [i.code for i in parsed.refused]


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("[S]\nl=a, b\n", {"S/l": ("a", "b")}),
        ("[S]\nl=a,b\n", {"S/l": ("a", "b")}),
        ("[S]\nl =  a  ,  b  \n", {"S/l": ("a", "b")}),
        ('[S]\nl="x, y", "z;w"\n', {"S/l": ("x, y", "z;w")}),
        ('[S]\nl="a" , b\n', {"S/l": ("a", "b")}),
        ("[S]\nl=a, b, c ; comment\n", {"S/l": ("a", "b", "c")}),
        ("[S]\nl=, \n", {"S/l": ("", "")}),
        ("[S]\nl=a,\n", {"S/l": ("a", "")}),
        ('[S]\nl="", ""\n', {"S/l": ("", "")}),
        ('[S]\nl=q\\"r, s\\\\t\n', {"S/l": ('q"r', "s\\t")}),
        ("[S]\nl=a\\tb, c\n", {"S/l": ("a\tb", "c")}),
        ("[S]\nl=@Invalid()\n", {"S/l": None}),
        ("[S]\nl= @Invalid() \n", {"S/l": None}),
        ('[S]\nl="@Invalid()"\n', {"S/l": None}),
    ],
)
def test_qt_names_keeps_lists_and_invalid(
    text: str, values: dict[str, tuple[str, ...] | None]
) -> None:
    assert qt_parse(text) == ({}, values, [])


@pytest.mark.parametrize(
    ("text", "entries"),
    [
        ('[S]\nl="a, b"\n', {"S/l": "a, b"}),
        ("[S]\nl=a\n", {"S/l": "a"}),
        ("[Qt]\ncustomColors\\0=ff\n", {"Qt/customColors/0": "ff"}),
        ("[Arr]\n1\\name=n\n", {"Arr/1/name": "n"}),
        ("[Arr]\n7=n\n", {"Arr/7": "n"}),
        ("[Arr]\nitems\\12\\name=n\n", {"Arr/items/12/name": "n"}),
    ],
)
def test_qt_names_keeps_digit_segments_and_single_values(
    text: str, entries: dict[str, str]
) -> None:
    assert qt_parse(text) == (entries, {}, [])


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("[S]\nl=a, @b\n", "profile.error.variant_value"),
        ("[S]\nl=@a, b\n", "profile.error.variant_value"),
        ("[S]\nl=a, @@b\n", "profile.error.variant_value"),
        ('[S]\nl=a, "@b"\n', "profile.error.variant_value"),
        ("[S]\nl=a, @Invalid()\n", "profile.error.variant_value"),
        ("[S]\nl=@Invalid(), a\n", "profile.error.variant_value"),
        ("[S]\nl=@Invalid(x)\n", "profile.error.variant_value"),
        ("[S]\nl=@invalid()\n", "profile.error.variant_value"),
        ("[S]\nl=@Invalid()x\n", "profile.error.variant_value"),
        ("[S]\nl=@ByteArray(x)\n", "profile.error.variant_value"),
        ("[S]\nl=@Variant(x)\n", "profile.error.variant_value"),
        ("[S]\nl=@@x\n", "profile.error.variant_value"),
        ("[S]\nl=a\\0, b\n", "profile.error.bad_escape"),
        ("[S]\nl=a, b\\x41\n", "profile.error.bad_escape"),
        ('[S]\nl=a, "b" c\n', "profile.error.bad_quotes"),
        ('[S]\nl=a, b"c"\n', "profile.error.bad_quotes"),
        ("[S]\n1x=x\n", "profile.error.bad_key"),
        ("[S]\n-1=x\n", "profile.error.bad_key"),
        ("[S]\na\\1x=x\n", "profile.error.bad_key"),
        ("[S]\na\\-1=x\n", "profile.error.bad_key"),
        ("[S]\na\\\\b=x\n", "profile.error.bad_key"),
    ],
)
def test_qt_names_still_refuses_variants_and_bad_items(text: str, code: str) -> None:
    assert qt_parse(text) == ({}, {}, [code])


@pytest.mark.parametrize(
    "text",
    ["[S]\nl=a, b\nl=c\n", "[S]\nl=c\nl=a, b\n", "[S]\nl=@Invalid()\nl=@Invalid()\n"],
)
def test_qt_names_refuses_a_duplicate_key_of_a_list(text: str) -> None:
    with pytest.raises(ProfileFormatError) as info:
        parse_ini(text.encode("utf-8"), qt_names=True)
    assert info.value.issue.code == "profile.error.duplicate"


def test_the_program_files_do_not_take_lists_or_invalid() -> None:
    assert parse("[ui]\ntheme=@Invalid()\n") == ({}, ["profile.error.variant_value"])
    assert parse('[ui]\ntheme="a, b"\n') == ({"ui/theme": "a, b"}, [])
    assert parse("[ui]\ntheme=a, b\n") == ({}, ["profile.error.list_value"])
    assert parse("[ui]\ntheme=a,\n") == ({}, ["profile.error.list_value"])
    assert parse("[ui]\n1=x\n") == ({}, ["profile.error.bad_key"])
    assert parse("[ui]\nkey\\0=x\n") == ({}, ["profile.error.bad_key"])
    assert parse_ini(b"[ui]\ntheme=dark\n").qt_values == {}


def test_refused_lines_are_numbered_from_one() -> None:
    parsed = parse_ini(b"[ui]\nok=1\nbad=@x\n; c\nworse=@y\n")
    assert parsed.refused_lines == (3, 5)
    assert parse_ini(b"[ui]\nok=1\n").refused_lines == ()


def test_qt_folder_scan_moves_a_refused_file_aside(tmp_path: Path) -> None:
    sub = tmp_path / "Org"
    sub.mkdir()
    bad = sub / "App.ini"
    bad.write_bytes(b"[General]\nx=1\n")
    assert profile_ini.check_qt_folder(tmp_path) == [bad]
    assert not bad.exists()
    assert profile_ini.check_qt_folder(tmp_path / "missing") == []


def test_qt_names_render_round_trip() -> None:
    entries = {"FileDialog/viewMode": "Detail", "Group/Sub/Key": "v"}
    text = render_ini(entries, qt_names=True)
    assert parse_ini(text.encode(), qt_names=True).entries == entries
    with pytest.raises(ValueError):
        render_ini({"General/x": "1"}, qt_names=True)
    with pytest.raises(ValueError):
        render_ini({"FileDialog/viewMode": "Detail"})


@pytest.mark.parametrize(
    ("value", "newer"),
    [
        ("2", True),
        ("999999999", True),
        ("1", False),
        ("0", False),
        ("1234567890", False),  # ten digits: not a format number of this program
        ("\u00b2", False),  # superscript two: str.isdigit() is true, int() refuses it
        ("\u2461", False),  # circled digit two
        ("\u0669", False),  # Arabic-Indic nine: int() reads it, the facade does not
        ("\uff12", False),  # fullwidth two
        ("-2", False),
        ("2x", False),
        ("", False),
    ],
)
def test_only_ascii_digits_make_a_format_newer(tmp_path: Path, value: str, newer: bool) -> None:
    path = tmp_path / "s.ini"
    path.write_text(f"[meta]\nformat={value}\n\n[ui]\nnew_feature=on\n", encoding="utf-8")
    check = check_settings_file(path, KNOWN | {"meta/format"}, current_format=1)
    assert check.unreadable is None
    assert [i.code for i in check.dropped] == ([] if newer else ["profile.error.unknown_key"])
    assert (check.moved_to is None) is newer
    assert ("new_feature=" in path.read_text(encoding="utf-8")) is newer


def test_a_newer_format_is_not_decided_without_a_current_format(tmp_path: Path) -> None:
    path = tmp_path / "s.ini"
    path.write_text("[meta]\nformat=9\n\n[ui]\nnew_feature=on\n", encoding="utf-8")
    check = check_settings_file(path, KNOWN | {"meta/format"})
    assert [i.code for i in check.dropped] == ["profile.error.unknown_key"]


@pytest.mark.parametrize(
    "name",
    [
        "a[1].ini",
        pytest.param(
            "s*.ini",
            marks=pytest.mark.skipif(
                sys.platform == "win32", reason="Windows forbids '*' in file names"
            ),
        ),
        pytest.param(
            "q?.ini",
            marks=pytest.mark.skipif(
                sys.platform == "win32", reason="Windows forbids '?' in file names"
            ),
        ),
        "[x].ini",
    ],
)
def test_prune_reads_the_file_name_literally(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    other = tmp_path / "sother.ini.rejected-20200101T000000000000Z"
    other.write_text("keep me", encoding="utf-8")
    for _ in range(profile_ini.KEEP_REJECTED + 3):
        path.write_text("[ui]\nold=1\n", encoding="utf-8")
        check_settings_file(path, KNOWN)
    own = [p for p in tmp_path.iterdir() if p.name.startswith(f"{name}.rejected-")]
    assert len(own) == profile_ini.KEEP_REJECTED
    assert other.exists()


def run_with_timeout(path: Path) -> profile_ini.StartupCheck | None:
    """``check_settings_file(path)`` in a thread; ``None`` when it did not return in time."""
    found: list[profile_ini.StartupCheck] = []
    worker = threading.Thread(target=lambda: found.append(check_settings_file(path, KNOWN)))
    worker.daemon = True
    worker.start()
    worker.join(10)
    return found[0] if found else None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_a_named_pipe_is_unreadable_and_is_not_opened(tmp_path: Path) -> None:
    fifo = tmp_path / "s.ini"
    mkfifo = getattr(os, "mkfifo", None)
    if mkfifo is None:
        pytest.skip("no named pipes")
    mkfifo(fifo)
    check = run_with_timeout(fifo)
    assert check is not None, "check_settings_file blocked on a named pipe"
    assert isinstance(check.unreadable, OSError)
    assert check.unreadable.errno == errno.EINVAL
    assert (check.dropped, check.moved_to, check.format_error) == ((), None, None)
    assert fifo.exists()


@pytest.mark.skipif(not Path("/dev/null").exists(), reason="no /dev/null")
def test_a_device_is_unreadable() -> None:
    check = check_settings_file(Path("/dev/null"), KNOWN)
    assert isinstance(check.unreadable, OSError)
    assert check.unreadable.errno == errno.EINVAL


def test_a_folder_is_unreadable_with_its_own_error(tmp_path: Path) -> None:
    folder = tmp_path / "s.ini"
    folder.mkdir()
    check = check_settings_file(folder, KNOWN)
    assert isinstance(check.unreadable, IsADirectoryError)
    assert check.unreadable.errno == errno.EISDIR
    assert check.unreadable.strerror == os.strerror(errno.EISDIR)


def test_a_link_to_a_regular_file_is_read(tmp_path: Path) -> None:
    real = tmp_path / "real.ini"
    real.write_text("[ui]\ntheme=dark\nold=1\n", encoding="utf-8")
    link = tmp_path / "s.ini"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("symbolic links are not available")
    check = check_settings_file(link, KNOWN)
    assert [i.code for i in check.dropped] == ["profile.error.unknown_key"]
