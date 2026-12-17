"""Settings: codecs, keys, registry, the facade, the profile service."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import logging
import os
import stat
from collections.abc import Iterator

import pytest
from PySide6.QtCore import QSettings
from support import MemoryStore

from protobench.application.ports import SyncStatus
from protobench.application.settings import app_keys
from protobench.application.settings.facade import (
    CURRENT_FORMAT,
    FORMAT_KEY,
    Settings,
    SettingValueError,
)
from protobench.application.settings.keys import (
    AnyKey,
    MAX_TEXT,
    BoolCodec,
    BytesCodec,
    ChoiceCodec,
    FloatCodec,
    IntCodec,
    SettingKey,
    SettingsRegistry,
    StrCodec,
    StrListCodec,
    check_stored_text,
)
from protobench.application.settings.profile import (
    ProfileImportError,
    ProfileService,
)
from protobench.infrastructure.profile_ini import IniProfileFile, render_ini
from protobench.infrastructure.settings_qt import QSettingsStore

ZHE = chr(0x436)  # a non-ASCII letter, kept out of the source text

type MakeSettings = Callable[..., tuple[Settings, MemoryStore]]


# ----- stored text and codecs ----------------------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        "@Variant(x)",
        "@",
        "a\x00b",
        "a\x1bb",
        "\x7f",
        "x" * (MAX_TEXT + 1),
        "\ufeff@ByteArray(x)",  # Qt drops a leading U+FEFF: "@" would follow
        "dark\ufeff",
    ],
)
def test_refused_stored_text(text: str) -> None:
    with pytest.raises(ValueError):
        check_stored_text(text)


@pytest.mark.parametrize("text", ["", "a@b", "tab\there", "line\nfeed\r", "x" * MAX_TEXT])
def test_accepted_stored_text(text: str) -> None:
    check_stored_text(text)  # does not raise


def test_str_codec() -> None:
    codec = StrCodec(max_length=3)
    assert codec.decode("abc") == "abc"
    for bad in ("abcd", "@x"):
        with pytest.raises(ValueError):
            codec.decode(bad)
    with pytest.raises(ValueError):
        codec.encode(3)  # type: ignore[arg-type]


def test_bool_codec() -> None:
    codec = BoolCodec()
    assert (codec.encode(True), codec.encode(False)) == ("true", "false")
    assert (codec.decode("true"), codec.decode("false")) == (True, False)
    for bad in ("True", "1", ""):
        with pytest.raises(ValueError):
            codec.decode(bad)
    with pytest.raises(ValueError):
        codec.encode(1)  # type: ignore[arg-type]


def test_int_codec() -> None:
    codec = IntCodec(-5, 5)
    assert codec.decode("-5") == -5
    assert codec.encode(5) == "5"
    for bad_text in ("6", "-6", "1.0", " 1", "+1", "", "1" * 20, "0x1"):
        with pytest.raises(ValueError):
            codec.decode(bad_text)
    for bad in (True, 1.0, "1"):
        with pytest.raises(ValueError):
            codec.encode(bad)  # type: ignore[arg-type]


def test_float_codec() -> None:
    codec = FloatCodec(-1.0, 100.0)
    assert codec.encode(2) == "2.0"
    assert codec.decode("2.5") == 2.5
    assert codec.decode("1e1") == 10.0
    for bad_text in ("2,5", "nan", "inf", "1e5", "-2", "", "1.", ".5"):
        with pytest.raises(ValueError):
            codec.decode(bad_text)
    for bad in (True, float("nan"), float("inf"), "1"):
        with pytest.raises(ValueError):
            codec.encode(bad)  # type: ignore[arg-type]


def test_choice_codec() -> None:
    codec = ChoiceCodec(("a", "b"))
    assert codec.decode("b") == "b"
    with pytest.raises(ValueError):
        codec.decode("c")


def test_str_list_codec() -> None:
    codec = StrListCodec(max_items=2, max_item_length=3)
    assert codec.encode(()) == "[]"
    assert codec.encode(("a", "b")) == '["a","b"]'
    assert codec.decode('["a", "b"]') == ("a", "b")
    assert StrListCodec().encode((ZHE,)) == f'["{ZHE}"]'
    for bad_text in (
        "",
        "{}",
        '"a"',
        '["a", 1]',
        '["a","b","c"]',
        '["abcd"]',
        '["a\\u0001"]',
        "[" * 100000,
        "[" * (MAX_TEXT + 1),
    ):
        with pytest.raises(ValueError):
            codec.decode(bad_text)
    for bad in (["a"], ("a", 1), ("abcd",)):
        with pytest.raises(ValueError):
            codec.encode(bad)  # type: ignore[arg-type]


def test_bytes_codec() -> None:
    codec = BytesCodec(max_size=4)
    assert codec.encode(b"") == ""
    assert codec.decode("") == b""
    assert codec.decode(codec.encode(b"\x00\xff")) == b"\x00\xff"
    for bad_text in ("@@", "a", "AAAAAAAAAAAA", ZHE * 4):
        with pytest.raises(ValueError):
            codec.decode(bad_text)
    for bad in (b"12345", "ab", bytearray(b"a")):
        with pytest.raises(ValueError):
            codec.encode(bad)  # type: ignore[arg-type]


# ----- keys and registry -------------------------------------------------------------------
@pytest.mark.parametrize(
    "name", ["ui", "UI/theme", "ui/", "/ui", "ui//x", "ui/the-me", "1a/b", "general/x"]
)
def test_bad_key_names(name: str) -> None:
    with pytest.raises(ValueError):
        SettingKey(name, "", StrCodec())


def test_key_validator_and_default_check() -> None:
    even = SettingKey("a/n", 2, IntCodec(0, 10), validator=lambda v: v % 2 == 0)
    assert even.decode("4") == 4
    with pytest.raises(ValueError):
        even.decode("3")
    with pytest.raises(ValueError):
        even.encode(3)
    with pytest.raises(ValueError):
        SettingKey("a/n", 1, IntCodec(0, 10), validator=lambda v: v % 2 == 0)
    with pytest.raises(ValueError):
        SettingKey("a/s", "@x", StrCodec())


def test_registry() -> None:
    key = SettingKey("a/b", True, BoolCodec())
    registry = SettingsRegistry([key])
    assert registry.get("a/b") is key
    assert registry.get("a/c") is None
    assert registry.names() == frozenset({"a/b"})
    assert list(registry) == [key]
    assert len(registry) == 1
    with pytest.raises(ValueError):
        registry.register(SettingKey("a/b", False, BoolCodec()))


def test_app_registry() -> None:
    registry = app_keys.build_registry("ru", ["file_new_session"])
    language = registry.get("ui/language")
    assert language is not None and language.default == "ru"
    assert registry.get("keys/file_new_session") is not None
    assert app_keys.shortcut_key("x").default == ()


# ----- facade ------------------------------------------------------------------------------
def test_get_set_and_invalid_stored_values(make_settings: MakeSettings) -> None:
    settings, store = make_settings({"ui/theme": "neon", "behaviour/confirm_exit": "false"})
    assert settings.get(app_keys.THEME) == "system"
    assert not settings.has(app_keys.THEME)
    assert settings.text_of(app_keys.THEME) == "system"
    assert settings.get(app_keys.CONFIRM_EXIT) is False
    assert settings.has(app_keys.CONFIRM_EXIT)
    settings.set(app_keys.THEME, "dark")
    assert store.values["ui/theme"] == "dark"
    with pytest.raises(SettingValueError) as info:
        settings.set(app_keys.THEME, "neon")
    assert info.value.name == "ui/theme"
    assert not settings.has(app_keys.SESSION_NAMES)


def test_listeners_see_real_changes_only(make_settings: MakeSettings) -> None:
    settings, _ = make_settings()
    seen: list[str] = []
    unsubscribe = settings.subscribe(seen.append)
    settings.set(app_keys.THEME, "dark")
    settings.set(app_keys.THEME, "dark")
    settings.reset(app_keys.THEME)
    settings.reset(app_keys.THEME)
    assert seen == ["ui/theme", "ui/theme"]
    unsubscribe()
    unsubscribe()
    settings.set(app_keys.THEME, "nord")
    assert seen == ["ui/theme", "ui/theme"]


def test_reset_profile_keeps_non_profile_keys(make_settings: MakeSettings) -> None:
    settings, store = make_settings()
    settings.migrate()
    settings.set(app_keys.THEME, "dark")
    settings.set(app_keys.SESSION_NAMES, ("a",))
    settings.set(app_keys.SESSION_AUTO_NUMBERS, ("1",))
    settings.set(app_keys.SESSION_CURRENT, 0)
    settings.set(app_keys.MAIN_GEOMETRY, b"geo")
    settings.reset_profile()
    assert "ui/theme" not in store.values
    # Sessions and window geometry are the user's data, not the look (UX73).
    assert store.values["session/names"] == '["a"]'
    assert store.values["session/auto_numbers"] == '["1"]'
    assert store.values["window/main/geometry"] == "Z2Vv"
    assert store.values[FORMAT_KEY.name] == str(CURRENT_FORMAT)
    assert store.syncs >= 2


@pytest.mark.parametrize(
    "key",
    [
        app_keys.SESSION_NAMES,
        app_keys.SESSION_AUTO_NUMBERS,
        app_keys.SESSION_CURRENT,
        app_keys.MAIN_GEOMETRY,
        app_keys.SETTINGS_GEOMETRY,
        app_keys.LICENCES_GEOMETRY,
        app_keys.MAIN_STATE,
        app_keys.SETTINGS_PAGE,
    ],
    ids=lambda k: k.name,
)
def test_user_data_is_not_in_the_profile(make_settings: MakeSettings, key: AnyKey) -> None:
    settings, _ = make_settings()
    assert key.name not in settings.profile_texts()


def test_profile_texts_and_check_text(make_settings: MakeSettings) -> None:
    settings, _ = make_settings({"ui/theme": "nord"})
    texts = settings.profile_texts()
    assert texts["ui/theme"] == "nord"
    assert texts["ui/language"] == "en"
    assert FORMAT_KEY.name not in texts
    assert settings.check_text("ui/theme", "dark")
    assert not settings.check_text("ui/theme", "neon")
    assert not settings.check_text("no/such", "x")


def test_apply_texts_is_all_or_nothing(make_settings: MakeSettings) -> None:
    settings, store = make_settings()
    with pytest.raises(SettingValueError):
        settings.apply_texts({"ui/theme": "dark", "ui/language": "de"})
    assert store.values == {}
    settings.apply_texts({"ui/theme": "dark", "ui/language": "ru"})
    assert store.values == {"ui/theme": "dark", "ui/language": "ru"}


def test_migrate(make_settings: MakeSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, store = make_settings()
    report = settings.migrate()
    assert (report.found, report.applied, report.newer) == (None, (), False)
    assert store.values[FORMAT_KEY.name] == "1"

    newer, newer_store = make_settings({FORMAT_KEY.name: "7", "ui/theme": "dark"})
    assert newer.migrate().newer
    assert newer_store.values[FORMAT_KEY.name] == "7"

    broken, broken_store = make_settings({FORMAT_KEY.name: "x"})
    assert broken.migrate().found is None
    assert broken_store.values[FORMAT_KEY.name] == "1"

    from protobench.application.settings import facade

    monkeypatch.setattr(facade, "CURRENT_FORMAT", 3)
    old, old_store = make_settings({FORMAT_KEY.name: "1", "ui/old": "dark"})

    def one_to_two(store: object) -> None:
        assert isinstance(store, MemoryStore)
        store.values["ui/theme"] = store.values.pop("ui/old")

    report = old.migrate({1: one_to_two})
    assert report.applied == (1,)
    assert old_store.values["ui/theme"] == "dark"
    assert old_store.values[FORMAT_KEY.name] == "3"


def test_registry_gets_the_format_key_once() -> None:
    registry = SettingsRegistry([FORMAT_KEY])
    Settings(MemoryStore(), registry)
    Settings(MemoryStore(), registry)
    assert registry.names() == frozenset({FORMAT_KEY.name})
    assert Settings(MemoryStore(), registry).registry is registry


# ----- profile service ---------------------------------------------------------------------
def test_export_import_roundtrip(make_settings: MakeSettings, tmp_path: Path) -> None:
    settings, _ = make_settings()
    settings.set(app_keys.THEME, "nord")
    settings.set(app_keys.shortcut_key("file_new_session"), ("Ctrl+Shift+N",))
    service = ProfileService(settings, IniProfileFile())
    path = tmp_path / "p.ini"
    service.export(path)

    target, store = make_settings()
    other = ProfileService(target, IniProfileFile())
    plan = other.plan_import(path)
    names = {c.name for c in plan.changes}
    assert names == {"ui/theme", "keys/file_new_session"}
    assert plan.source == path
    change = next(c for c in plan.changes if c.name == "ui/theme")
    assert (change.old_text, change.new_text) == ("system", "nord")
    other.apply(plan)
    assert target.get(app_keys.THEME) == "nord"
    assert target.get(app_keys.shortcut_key("file_new_session")) == ("Ctrl+Shift+N",)
    other.reset()
    assert "ui/theme" not in store.values


@pytest.mark.parametrize(
    ("entries", "codes"),
    [
        ({"ui/theme": "neon"}, ["profile.error.bad_value"]),
        ({"ui/unknown": "x"}, ["profile.error.unknown_key"]),
        ({"meta/format": "9"}, ["profile.error.format_version"]),
        ({"meta/format": "x"}, ["profile.error.format_version"]),
        (
            {"ui/theme": "neon", "ui/unknown": "x"},
            ["profile.error.bad_value", "profile.error.unknown_key"],
        ),
    ],
)
def test_import_refusals(
    make_settings: MakeSettings, tmp_path: Path, entries: dict[str, str], codes: list[str]
) -> None:
    settings, store = make_settings()
    path = tmp_path / "p.ini"
    path.write_text(render_ini(entries), encoding="utf-8")
    with pytest.raises(ProfileImportError) as info:
        ProfileService(settings, IniProfileFile()).plan_import(path)
    assert [i.code for i in info.value.issues] == codes
    assert store.values == {}


def test_import_of_unchanged_values_has_no_changes(
    make_settings: MakeSettings, tmp_path: Path
) -> None:
    settings, _ = make_settings()
    path = tmp_path / "p.ini"
    path.write_text(render_ini({"ui/theme": "system", "meta/format": "1"}), encoding="utf-8")
    assert ProfileService(settings, IniProfileFile()).plan_import(path).changes == ()


def test_import_skips_the_keys_that_are_not_in_the_profile(
    make_settings: MakeSettings, tmp_path: Path
) -> None:
    """A copy of the settings file holds sessions and the window layout: an import skips
    them, lists them in the plan and leaves the stored values alone."""
    settings, store = make_settings()
    settings.set(app_keys.MAIN_STATE, b"live")
    path = tmp_path / "copy.ini"
    entries = {
        "ui/theme": "dark",
        "session/names": '["A", "B"]',
        "session/current": "1",
        "window/main/state": "AAAA",
        "window/settings/page": "keys",
        "meta/format": "1",
    }
    path.write_text(render_ini(entries), encoding="utf-8")
    service = ProfileService(settings, IniProfileFile())
    plan = service.plan_import(path)
    assert [c.name for c in plan.changes] == ["ui/theme"]
    assert plan.skipped == (
        "session/current",
        "session/names",
        "window/main/state",
        "window/settings/page",
    )
    service.apply(plan)
    assert settings.get(app_keys.MAIN_STATE) == b"live"
    assert settings.get(app_keys.SETTINGS_PAGE) == "view"
    assert "session/names" not in store.values


def test_general_is_allowed_below_the_top_group() -> None:
    assert SettingKey("ui/general", "", StrCodec()).name == "ui/general"
    assert SettingKey("generalities/x", "", StrCodec()).name == "generalities/x"


# ----- saving: the store reports a failed flush -------------------------------------------------
def test_sync_returns_nothing_when_the_store_saved(make_settings: MakeSettings) -> None:
    settings, store = make_settings()
    assert settings.sync() is None
    assert store.syncs == 1


@pytest.mark.parametrize("status", [SyncStatus.ACCESS_ERROR, SyncStatus.FORMAT_ERROR])
def test_sync_returns_an_issue_and_logs_when_the_store_failed(
    make_settings: MakeSettings, caplog: pytest.LogCaptureFixture, status: SyncStatus
) -> None:
    settings, store = make_settings()
    store.sync_status = status
    with caplog.at_level(logging.WARNING):
        found = settings.sync()
    assert found is not None
    assert found.code == "settings.save_failed"
    assert status.value in caplog.text


@pytest.fixture
def read_only_ini(tmp_path: Path) -> Iterator[Path]:
    """An INI file in a folder that can be made read-only; modes are restored afterwards."""
    folder = tmp_path / "ro"
    folder.mkdir()
    yield folder / "s.ini"
    folder.chmod(stat.S_IRWXU)
    for leftover in folder.iterdir():
        leftover.chmod(stat.S_IRUSR | stat.S_IWUSR)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_qsettings_store_reports_a_read_only_file(read_only_ini: Path) -> None:
    store = QSettingsStore(read_only_ini)
    store.write("a/b", "1")
    assert store.sync() is SyncStatus.OK
    read_only_ini.chmod(0o444)
    read_only_ini.parent.chmod(0o555)
    store.write("a/c", "2")
    assert store.sync() is SyncStatus.ACCESS_ERROR
    assert read_only_ini.read_text("utf-8").count("=") == 1  # the second value is not on disk
    assert store.read("a/c") == "2"  # but the session still has it


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")
def test_settings_facade_reports_a_read_only_file(read_only_ini: Path) -> None:
    store = QSettingsStore(read_only_ini)
    settings = Settings(store, app_keys.build_registry("en", []))
    settings.set(app_keys.THEME, "dark")
    assert settings.sync() is None
    read_only_ini.chmod(0o444)
    read_only_ini.parent.chmod(0o555)
    settings.set(app_keys.THEME, "nord")
    found = settings.sync()
    assert found is not None
    assert found.code == "settings.save_failed"


@pytest.mark.parametrize(
    ("qt_status", "expected"),
    [
        (QSettings.Status.NoError, SyncStatus.OK),
        (QSettings.Status.AccessError, SyncStatus.ACCESS_ERROR),
        (QSettings.Status.FormatError, SyncStatus.FORMAT_ERROR),
    ],
)
def test_qsettings_status_maps_to_sync_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qt_status: QSettings.Status,
    expected: SyncStatus,
) -> None:
    store = QSettingsStore(tmp_path / "s.ini")

    class Stub:
        def sync(self) -> None:
            pass

        def status(self) -> QSettings.Status:
            return qt_status

        def allKeys(self) -> list[str]:  # noqa: N802 - Qt name
            return ["a/b"]  # the file is missing, so it does not hold this

        def value(self, _name: str) -> str:
            return "1"

    monkeypatch.setattr(store, "_qs", Stub())
    assert store.sync() is expected


@pytest.mark.parametrize("text", ["", "a@b", "tab\there", "line\nfeed\r", "x" * MAX_TEXT])
def test_accepted_stored_text_roundtrips_unchanged(make_settings: MakeSettings, text: str) -> None:
    key = SettingKey("test/text", "", StrCodec(max_length=MAX_TEXT))
    settings, store = make_settings()
    settings.set(key, text)
    assert store.values["test/text"] == text
    assert settings.get(key) == text
    assert settings.has(key)


def test_memory_settings_store() -> None:
    from protobench.application.settings.memory_store import MemorySettingsStore

    store = MemorySettingsStore()
    store.write("ui/theme", "dark")
    assert (store.read("ui/theme"), store.names()) == ("dark", ["ui/theme"])
    store.remove("ui/theme")
    store.remove("ui/theme")
    assert (store.read("ui/theme"), store.names(), store.sync()) == (None, [], SyncStatus.OK)
