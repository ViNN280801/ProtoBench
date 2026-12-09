"""Theme token files and WCAG contrast; lazy imports, resources, version, paths, issues."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path

import pytest

from protobench import lazy, resource_files, version
from protobench.application.themes import (
    BASE_TOKENS,
    COLOR_TOKENS,
    SYSTEM,
    THEME_ORDER,
    ThemeError,
    contrast,
    contrast_failures,
    load_base_tokens,
    load_theme,
    resolve,
)
from protobench.domain.validation import Level, issue
from protobench.infrastructure.paths import config_dir, settings_path
from protobench.resource_files import read_resource

FILE_THEMES = [t for t in THEME_ORDER if t != SYSTEM]


@pytest.mark.parametrize("theme_id", FILE_THEMES)
def test_shipped_themes_pass_every_contrast_pair(theme_id: str) -> None:
    theme = load_theme(read_resource("themes", f"{theme_id}.toml"), theme_id)
    assert theme.name_key == f"theme.{theme_id}"
    assert set(theme.colors) == COLOR_TOKENS
    assert contrast_failures(theme) == []


def test_light_and_dark_schemes() -> None:
    assert load_theme(read_resource("themes", "light.toml"), "light").scheme == "light"
    assert load_theme(read_resource("themes", "dark.toml"), "dark").scheme == "dark"


def colors_toml(colors: dict[str, str]) -> str:
    return "\n".join(f'{k} = "{v}"' for k, v in sorted(colors.items()))


def theme_bytes(
    colors: dict[str, str], header: str = 'name_key = "n"\nscheme = "light"\n'
) -> bytes:
    return (header + "[colors]\n" + colors_toml(colors) + "\n").encode()


FULL = {k: "#000000" for k in COLOR_TOKENS} | {"base": "#ffffff", "window": "#ffffff"}


def test_contrast_failures_name_the_pairs() -> None:
    theme = load_theme(theme_bytes(FULL), "t")
    failures = contrast_failures(theme)
    assert ("highlighted_text", "highlight", 1.0, 4.5) in failures
    assert all(ratio < minimum for _, _, ratio, minimum in failures)


@pytest.mark.parametrize(
    ("data", "code", "keys"),
    [
        (b"\xff", "syntax", ()),
        (b"x = ", "syntax", ()),
        (theme_bytes({k: v for k, v in FULL.items() if k != "tx"}), "missing", ("tx",)),
        (theme_bytes(FULL | {"zz": "#000000"}), "extra", ("zz",)),
        (theme_bytes(FULL | {"tx": "#FFF"}), "color", ("tx",)),
        (theme_bytes(FULL | {"rx": "#ABCDEF"}), "color", ("rx",)),
        (theme_bytes(FULL, 'name_key = "n"\nscheme = "blue"\n'), "header", ()),
        (b'name_key = "n"\nscheme = "light"\n', "missing", ("colors",)),
        (b'name_key = "n"\nscheme = "light"\ncolors = 1\nx = 2\n', "extra", ("x",)),
        (b'name_key = "n"\nscheme = "light"\ncolors = 1\n', "header", ()),
    ],
)
def test_theme_refusals(data: bytes, code: str, keys: tuple[str, ...]) -> None:
    with pytest.raises(ThemeError) as info:
        load_theme(data, "t")
    assert (info.value.code, info.value.keys) == (code, keys)


def test_theme_error_text() -> None:
    assert str(ThemeError("missing", ("a", "b"))) == "missing: a, b"
    assert str(ThemeError("syntax")) == "syntax"


def test_base_tokens() -> None:
    tokens = load_base_tokens(read_resource("themes", "tokens.base.toml"))
    assert tokens.mono_size_pt > 0
    good = {k: 1 for k in BASE_TOKENS} | {"font_ui": '"A"', "font_mono": '"B"'}

    def data(values: Mapping[str, object]) -> bytes:
        return "\n".join(f"{k} = {v}" for k, v in values.items()).encode()

    assert load_base_tokens(data(good)).font_mono == "B"
    for bad in (good | {"radius_px": "true"}, good | {"motion_ms": 1001}, good | {"font_ui": 3}):
        with pytest.raises(ThemeError):
            load_base_tokens(data(bad))


def test_contrast_and_resolve() -> None:
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#ffffff", "#000000") == pytest.approx(21.0)
    assert contrast("#777777", "#777777") == pytest.approx(1.0)
    assert resolve(SYSTEM, True) == "dark"
    assert resolve(SYSTEM, False) == "light"
    assert resolve("nord", True) == "nord"


# ----- lazy imports, resources, version, paths -----------------------------------------------
def test_lazy_refuses_other_modules() -> None:
    with pytest.raises(ValueError):
        lazy.load("os")


@pytest.mark.parametrize("name", lazy.LAZY_MODULES)
def test_lazy_accessors_import_their_module(
    name: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / f"{name}.py").write_text("MARK = 1\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, name, raising=False)
    module = getattr(lazy, name)()
    assert module.MARK == 1
    # Not through monkeypatch: its undo would put the stand-in back (pytest.approx looks
    # for numpy in sys.modules).
    sys.modules.pop(name, None)


def test_resources_dir_in_a_frozen_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert (resource_files.resources_dir() / "actions.toml").is_file()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resource_files.resources_dir() == tmp_path / "protobench" / "resources"


def test_version(monkeypatch: pytest.MonkeyPatch) -> None:
    assert version.version().count(".") == 3

    def missing(_name: str) -> str:
        raise metadata.PackageNotFoundError(_name)

    monkeypatch.setattr(metadata, "version", missing)
    assert version.version() == "0.0.0.0"


def test_paths() -> None:
    assert config_dir("win32", {"APPDATA": "C:/Users/u/AppData/Roaming"}) == Path(
        "C:/Users/u/AppData/Roaming/ProtoBench"
    )
    assert config_dir("win32", {}).name == "ProtoBench"
    assert config_dir("linux", {"XDG_CONFIG_HOME": "/x/conf"}) == Path("/x/conf/ProtoBench")
    assert config_dir("linux", {"XDG_CONFIG_HOME": "relative"}) == (
        Path.home() / ".config" / "ProtoBench"
    )
    assert config_dir("darwin", {}) == Path.home() / ".config" / "ProtoBench"
    assert settings_path("linux", {"XDG_CONFIG_HOME": "/c"}) == Path("/c/ProtoBench/ProtoBench.ini")
    assert settings_path().name == "ProtoBench.ini"


def test_issue() -> None:
    found = issue("a.b", "path", Level.WARNING, z=1, a="x")
    assert found.args == (("a", "x"), ("z", "1"))
    assert found.arguments() == {"a": "x", "z": "1"}
    assert (found.level, found.path) == (Level.WARNING, "path")
    assert issue("c").level == Level.ERROR
