"""Settings: codecs, keys, registry, the facade, the profile service."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from support import MemoryStore

from protobench.application.settings import app_keys
from protobench.application.settings.facade import (
    CURRENT_FORMAT,
    FORMAT_KEY,
    Settings,
    SettingValueError,
)
from protobench.application.settings.keys import (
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

ZHE = chr(0x436)  # a non-ASCII letter, kept out of the source text

type MakeSettings = Callable[..., tuple[Settings, MemoryStore]]


# ----- stored text and codecs ----------------------------------------------------------------
@pytest.mark.parametrize(
    "text", ["@Variant(x)", "@", "a\x00b", "a\x1bb", "\x7f", "x" * (MAX_TEXT + 1)]
)
def test_refused_stored_text(text: str) -> None:
    with pytest.raises(ValueError):
        check_stored_text(text)


@pytest.mark.parametrize("text", ["", "a@b", "tab\there", "line\nfeed\r", "x" * MAX_TEXT])
def test_accepted_stored_text(text: str) -> None:
    check_stored_text(text)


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
    settings.reset_profile()
    assert "ui/theme" not in store.values
    assert "session/names" not in store.values
    assert store.values[FORMAT_KEY.name] == str(CURRENT_FORMAT)
    assert store.syncs >= 2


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


def test_general_is_allowed_below_the_top_group() -> None:
    assert SettingKey("ui/general", "", StrCodec()).name == "ui/general"
    assert SettingKey("generalities/x", "", StrCodec()).name == "generalities/x"
