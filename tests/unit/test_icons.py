"""Approved SVG, platform icon, action coverage and packaging resource checks."""

from __future__ import annotations

import re
import shutil
import struct
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

import pytest

from buildtools import package
from protobench.application.licences import load_licences
from protobench.application.themes import THEME_ORDER, Theme, contrast, load_theme
from protobench.resource_files import read_resource

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "src" / "protobench" / "resources"
ICONS = RES / "icons"
ACTIONS_TOML = RES / "actions.toml"
PACKAGING = REPO / "packaging" / "icons"

APPROVED_ACTIONS = frozenset(
    """
    about add-command add-group add-series add-step block-add block-merge block-remove
    block-split bt-checksum bt-const bt-escape bt-field bt-length bt-prefix bt-suffix
    byte-rule ch-eth ch-serial ch-tcp ch-udp ch-usb clear-log conn-profile connect copy
    cursor delete disconnect discover dock-bottom drag-handle dry-run duplicate exit
    export-data export-image export-protocol filter follow-tail frame-preview import-protocol
    keys licences log-both log-decoded log-raw move-down move-up open paste pause-log pause
    plot-settings profile-export profile-import profile-reset quick-send reconnect redo
    reset-layout run save-as save-log save search send-break send-repeat send session-close
    session-new settings stats step-cond step-log step-loop step-prompt step-record step-var
    step-wait step stop undo validate zoom-reset
    """.split()
)
MARK_TONE = {
    "connected": "ok",
    "connecting": "accent",
    "disconnected": "muted_text",
    "error": "danger",
    "warning": "warn",
    "timeout": "warn",
    "tx": "accent",
    "rx": "rx",
    "running": "accent",
    "paused": "warn",
    "idle": "muted_text",
    "finished": "ok",
    "valid": "ok",
    "overridden": "prefix",
    "inherited": "muted_text",
}
ICO_SIZES = {16, 20, 24, 32, 40, 48, 64, 128, 256}
ICNS_SLOTS = {
    "icp4": 16,
    "icp5": 32,
    "icp6": 64,
    "ic07": 128,
    "ic08": 256,
    "ic09": 512,
    "ic10": 1024,
    "ic11": 32,
    "ic12": 64,
    "ic13": 256,
    "ic14": 512,
}
NS = "{http://www.w3.org/2000/svg}"
ALLOWED = {
    "svg": {
        "xmlns",
        "version",
        "baseProfile",
        "width",
        "height",
        "viewBox",
        "fill",
        "stroke",
        "stroke-width",
        "stroke-linecap",
        "stroke-linejoin",
    },
    "g": {"transform"},
    "path": {
        "d",
        "fill",
        "stroke",
        "stroke-width",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-dasharray",
        "fill-rule",
        "fill-opacity",
        "stroke-opacity",
        "transform",
    },
    "rect": {
        "x",
        "y",
        "width",
        "height",
        "rx",
        "fill",
        "stroke",
        "stroke-width",
        "stroke-dasharray",
        "fill-opacity",
        "stroke-opacity",
        "stroke-linecap",
        "stroke-linejoin",
        "transform",
    },
    "circle": {
        "cx",
        "cy",
        "r",
        "fill",
        "stroke",
        "stroke-width",
        "stroke-dasharray",
        "transform",
    },
    "defs": set(),
    "linearGradient": {"id", "x1", "y1", "x2", "y2"},
    "stop": {"offset", "stop-color"},
}


def all_svgs() -> list[Path]:
    return sorted(ICONS.rglob("*.svg"))


def action_icons() -> dict[str, str]:
    """Action icon overrides, falling back to the action id."""
    data = tomllib.loads(ACTIONS_TOML.read_text(encoding="utf-8"))
    return {
        action_id: str(spec.get("icon", action_id))
        for action_id, spec in data.items()
        if isinstance(spec, dict)
    }


def themes() -> Iterator[tuple[str, Theme]]:
    for theme_id in THEME_ORDER:
        if theme_id != "system":
            yield theme_id, load_theme(read_resource("themes", f"{theme_id}.toml"), theme_id)


def test_every_action_has_an_icon_and_the_approved_set_is_complete() -> None:
    names = set(action_icons().values())
    assert action_icons()
    for size in ("24", "16"):
        files = {path.stem for path in (ICONS / "actions" / size).glob("*.svg")}
        assert not names - files, f"actions without a {size} px icon: {sorted(names - files)}"
        assert files == APPROVED_ACTIONS


def test_presentation_icon_literals_resolve_to_approved_actions() -> None:
    available = {path.stem for path in (ICONS / "actions" / "24").glob("*.svg")}
    used = set()
    for source in (REPO / "src" / "protobench" / "presentation").rglob("*.py"):
        used.update(re.findall(r'icons\.icon\("([a-z0-9-]+)"\)', source.read_text("utf-8")))
    assert used
    assert used - available == set()


def test_application_masters_are_complete() -> None:
    assert {path.name for path in (ICONS / "app").glob("*.svg")} == {
        "app-16.svg",
        "app-32.svg",
        "app-64.svg",
        "app-256.svg",
        "app-macos-32.svg",
        "app-macos-64.svg",
        "app-macos-1024.svg",
        "splash.svg",
    }


def test_every_mark_in_both_sizes() -> None:
    for size in ("24", "16"):
        assert {path.stem for path in (ICONS / "marks" / size).glob("*.svg")} == set(MARK_TONE)


@pytest.mark.parametrize("path", all_svgs(), ids=lambda path: str(path.relative_to(ICONS)))
def test_svg_tiny_subset(path: Path) -> None:
    root = ET.parse(path).getroot()
    assert root.tag == NS + "svg"
    assert root.get("baseProfile") == "tiny" and root.get("version") == "1.2"
    kind = path.relative_to(ICONS).parts[0]
    if kind in ("actions", "marks"):
        size = path.parent.name
        assert root.get("viewBox") == f"0 0 {size} {size}"
    for element in root.iter():
        tag = element.tag.replace(NS, "")
        assert tag in ALLOWED, f"element <{tag}>"
        assert set(element.attrib) <= ALLOWED[tag]
        assert not (element.text or "").strip(), f"text in <{tag}>"
        if tag == "path":
            assert not re.search(r"[Aa]", element.get("d") or ""), "arc in path data"
        if kind in ("actions", "marks"):
            for attribute in ("fill", "stroke"):
                assert element.get(attribute) in (None, "none", "currentColor")


def test_status_glyphs_are_cut_out_with_evenodd_paths() -> None:
    for name in ("error", "warning", "paused", "valid"):
        for size in ("24", "16"):
            root = ET.parse(ICONS / "marks" / size / f"{name}.svg").getroot()
            paths = [element for element in root.iter(NS + "path")]
            assert any(element.get("fill-rule") == "evenodd" for element in paths), (name, size)


def test_status_marks_contrast_in_every_theme() -> None:
    bad = []
    for name, theme in themes():
        base = theme.colors["base"]
        for tone in sorted(set(MARK_TONE.values())):
            color = theme.colors[tone]
            if contrast(color, base) < 3:
                bad.append(f"{name} {tone} {contrast(color, base):.2f}")
    assert not bad, "status marks below 3:1: " + ", ".join(bad)


@pytest.mark.parametrize("theme_id", ("dark", "sunrise"))
def test_menu_highlight_reaches_the_approved_target(theme_id: str) -> None:
    theme = load_theme(read_resource("themes", f"{theme_id}.toml"), theme_id)
    assert contrast(theme.colors["highlighted_text"], theme.colors["highlight"]) >= 4.5


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_ico_holds_every_size() -> None:
    data = (PACKAGING / "windows" / "protobench.ico").read_bytes()
    _reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert kind == 1
    sizes = set()
    for index in range(count):
        width, height, _colors, _reserved, _planes, _bits, size, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * index : 22 + 16 * index]
        )
        assert png_size(data[offset : offset + size]) == (width or 256, height or 256)
        sizes.add(width or 256)
    assert sizes == ICO_SIZES


def test_icns_holds_every_slot() -> None:
    data = (PACKAGING / "macos" / "protobench.icns").read_bytes()
    assert data[:4] == b"icns" and struct.unpack(">I", data[4:8])[0] == len(data)
    slots = {}
    index = 8
    while index < len(data):
        kind = data[index : index + 4].decode("ascii")
        size = struct.unpack(">I", data[index + 4 : index + 8])[0]
        slots[kind] = png_size(data[index + 8 : index + size])
        index += size
    assert slots == {kind: (size, size) for kind, size in ICNS_SLOTS.items()}


def test_linux_hicolor_set() -> None:
    for size in (16, 22, 24, 32, 48, 64, 128, 256, 512):
        path = PACKAGING / "linux" / "hicolor" / f"{size}x{size}" / "apps" / "protobench.png"
        assert png_size(path.read_bytes()) == (size, size), path
    assert (PACKAGING / "linux" / "hicolor" / "scalable" / "apps" / "protobench.svg").is_file()


def test_appimage_sources_are_the_approved_icon() -> None:
    root = PACKAGING / "linux" / "appimage"
    expected = (
        PACKAGING / "linux" / "hicolor" / "256x256" / "apps" / "protobench.png"
    ).read_bytes()
    assert (root / "protobench.png").read_bytes() == expected
    assert (root / ".DirIcon").read_bytes() == expected


def test_splash_is_svg_only() -> None:
    assert (ICONS / "app" / "splash.svg").is_file()
    assert list(ICONS.rglob("splash*.png")) == []


def test_icons_licence_record_is_merged_without_losing_components() -> None:
    components = load_licences(read_resource("licences.toml"))
    assert len({component.id for component in components}) == len(components)
    record = next(component for component in components if component.id == "protobench-icons")
    assert record.group == "icons"
    assert record.licence == "MIT"
    assert record.text == "MIT.txt"
    assert "85 action icons" in record.used


@pytest.mark.parametrize(
    ("platform", "suffix"),
    [("win32", "windows/protobench.ico"), ("darwin", "macos/protobench.icns")],
)
def test_pyinstaller_uses_the_platform_icon(platform: str, suffix: str) -> None:
    options = package.icon_options(platform)
    assert options[0] == "--icon"
    assert Path(options[1]).as_posix().endswith("packaging/icons/" + suffix)
    assert Path(options[1]).is_file()
    assert package.icon_options("linux") == ()


def test_install_appimage_icons_copies_root_and_hicolor_assets(tmp_path: Path) -> None:
    appdir = tmp_path / "AppDir"
    package.install_appimage_icons(appdir)
    source = PACKAGING / "linux"
    assert (appdir / "protobench.png").read_bytes() == (
        source / "appimage" / "protobench.png"
    ).read_bytes()
    assert (appdir / ".DirIcon").read_bytes() == (source / "appimage" / ".DirIcon").read_bytes()
    for size in (16, 22, 24, 32, 48, 64, 128, 256, 512):
        relative = f"{size}x{size}/apps/protobench.png"
        assert (appdir / "usr" / "share" / "icons" / "hicolor" / relative).read_bytes() == (
            source / "hicolor" / relative
        ).read_bytes()
    assert (
        appdir / "usr" / "share" / "icons" / "hicolor" / "scalable" / "apps" / "protobench.svg"
    ).is_file()


@pytest.mark.parametrize("platform", ("win32", "darwin"))
def test_pyinstaller_command_carries_the_approved_icon(
    platform: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []
    revision = "0123456789abcdef0123456789abcdef01234567"

    def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if command == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(command, 0, stdout=f"{revision}\n")
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(package, "WORK", tmp_path / "work")
    monkeypatch.setattr(package, "RELEASE", tmp_path / "release")
    monkeypatch.setattr(shutil, "copytree", lambda *args, **kwargs: None)
    target = package.Target("1.2.3.4", "6.22.3", "3.12", "windows", "x86_64")
    package.pyinstaller(target)
    (command,) = commands
    icon = package.icon_options(platform)
    index = command.index("--icon")
    assert tuple(command[index : index + 2]) == icon
    entry = (tmp_path / "work" / "protobench_entry.py").read_text(encoding="utf-8")
    assert f"SMOKE_BUILD_ID = {revision!r}" in entry
