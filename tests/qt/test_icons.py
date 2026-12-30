"""QtSvg rendering, themed action/status icons, cache and approval PNG comparisons."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from protobench.application.themes import THEME_ORDER, Theme, load_theme
from protobench.presentation.context import UiContext
from protobench.presentation.icons import IconError, IconProvider, Kind
from protobench.resource_files import read_resource, resources_dir

pytestmark = pytest.mark.qt

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" version="1.2" baseProfile="tiny" '
    'viewBox="0 0 24 24"><rect width="24" height="24" fill="currentColor"/></svg>'
)
DISABLED_MIX = 0.45


def themes_of(ui_ctx: UiContext) -> tuple[Theme, Theme]:
    ui_ctx.themes.apply("light")
    light = ui_ctx.themes.theme
    ui_ctx.themes.apply("dark")
    dark = ui_ctx.themes.theme
    return light, dark


def mix(first: str, second: str, amount: float) -> str:
    left = [int(first[index : index + 2], 16) for index in (1, 3, 5)]
    right = [int(second[index : index + 2], 16) for index in (1, 3, 5)]
    return "#" + "".join(
        f"{round(a * amount + b * (1 - amount)):02x}" for a, b in zip(left, right, strict=True)
    )


def pixel(icon: QIcon, mode: QIcon.Mode, state: QIcon.State, size: int = 24) -> QColor:
    image = icon.pixmap(QSize(size, size), mode, state).toImage()
    return image.pixelColor(size // 2, size // 2)


def render(svg_text: str, size: int, height: int | None = None) -> QImage:
    renderer = QSvgRenderer(QByteArray(svg_text.encode("utf-8")))
    assert renderer.isValid()
    image = QImage(size, height or size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    renderer.render(painter, QRectF(0, 0, size, height or size))
    painter.end()
    return image.convertToFormat(QImage.Format.Format_ARGB32)


def opaque_colors(image: QImage) -> set[str]:
    return {
        image.pixelColor(x, y).name()
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() == 255
    }


def assert_channel_delta_at_most_two(actual: QImage, expected: QImage) -> None:
    assert actual.size() == expected.size()
    bad = []
    for y in range(actual.height()):
        for x in range(actual.width()):
            left = actual.pixelColor(x, y)
            right = expected.pixelColor(x, y)
            delta = max(
                abs(left.red() - right.red()),
                abs(left.green() - right.green()),
                abs(left.blue() - right.blue()),
                abs(left.alpha() - right.alpha()),
            )
            if delta > 2:
                bad.append((x, y, left.getRgb(), right.getRgb()))
    assert not bad, f"{len(bad)} pixels differ by more than 2 per channel: {bad[:5]}"


def test_missing_action_icon_is_refused(ui_ctx: UiContext, tmp_path: Path) -> None:
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert not provider.has_file("missing")
    with pytest.raises(IconError):
        provider.svg_text("missing", small=False)
    with pytest.raises(IconError):
        provider.icon("missing")


def test_svg_text_prefers_the_separate_small_drawing(ui_ctx: UiContext, tmp_path: Path) -> None:
    for size, text in ((24, "big"), (16, "small")):
        folder = tmp_path / "actions" / str(size)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "x.svg").write_text(text, "utf-8")
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert provider.has_file("x")
    assert provider.svg_text("x", small=False) == "big"
    assert provider.svg_text("x", small=True) == "small"


def test_small_only_file_is_not_used_for_large(ui_ctx: UiContext, tmp_path: Path) -> None:
    folder = tmp_path / "actions" / "16"
    folder.mkdir(parents=True)
    (folder / "y.svg").write_text("small", "utf-8")
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert not provider.has_file("y")
    with pytest.raises(IconError):
        provider.svg_text("y", small=False)


def test_icon_colours_follow_state_tokens(ui_ctx: UiContext, tmp_path: Path) -> None:
    for size in (16, 24):
        folder = tmp_path / "actions" / str(size)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "solid.svg").write_text(SVG, "utf-8")
    light, _dark = themes_of(ui_ctx)
    icon = IconProvider(tmp_path, light).icon("solid")
    colors = light.colors
    assert pixel(icon, QIcon.Mode.Normal, QIcon.State.Off).name() == colors["text"]
    assert pixel(icon, QIcon.Mode.Disabled, QIcon.State.Off).name() == mix(
        colors["text"], colors["base"], DISABLED_MIX
    )
    assert pixel(icon, QIcon.Mode.Normal, QIcon.State.On).name() == colors["accent"]
    assert pixel(icon, QIcon.Mode.Selected, QIcon.State.Off).name() == colors["highlighted_text"]


def test_icon_is_cached_per_theme_state_and_scale(
    ui_ctx: UiContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for size in (16, 24):
        folder = tmp_path / "actions" / str(size)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "solid.svg").write_text(SVG, "utf-8")
    light, dark = themes_of(ui_ctx)
    provider = IconProvider(tmp_path, light)
    calls: list[tuple[str, int, str]] = []
    original = provider._render

    def recording(kind: Kind, name: str, size: int, color: str) -> QPixmap:
        calls.append((kind, size, color))
        return original(kind, name, size, color)

    monkeypatch.setattr(provider, "_render", recording)
    first = provider.icon("solid")
    assert provider.icon("solid") is first
    first.pixmap(QSize(16, 16))
    first.pixmap(QSize(24, 24), QIcon.Mode.Disabled, QIcon.State.Off)
    assert {size for _kind, size, _color in calls} == {16, 24, 32, 48}
    assert len(calls) == len({(size, color) for _kind, size, color in calls})
    count = len(calls)
    provider.set_theme(light)
    assert provider.icon("solid") is first
    assert len(calls) == count
    provider.set_theme(dark)
    fresh = provider.icon("solid")
    assert fresh is not first
    assert len(calls) > count
    assert pixel(fresh, QIcon.Mode.Normal, QIcon.State.Off).name() == dark.colors["text"]


def test_icon_reads_each_master_once_across_states_and_themes(
    ui_ctx: UiContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    light, dark = themes_of(ui_ctx)
    provider = IconProvider(resources_dir() / "icons", light)
    masters: list[bool] = []
    source = provider.svg_text

    def read(name: str, small: bool, kind: Kind = "actions") -> str:
        masters.append(small)
        return source(name, small, kind)

    monkeypatch.setattr(provider, "svg_text", read)
    provider.icon("save")
    provider.set_theme(dark)
    provider.icon("save")
    assert sorted(masters) == [False, True]


def test_context_icons_provide_every_action_icon(ui_ctx: UiContext) -> None:
    for spec in ui_ctx.action_specs:
        assert ui_ctx.icons.has_file(spec.icon or spec.id), spec.id
        assert not ui_ctx.icons.icon(spec.icon or spec.id).isNull()


def test_status_mark_uses_its_token_in_every_mode(ui_ctx: UiContext) -> None:
    ui_ctx.themes.apply("dark")
    provider = ui_ctx.icons
    provider.set_theme(ui_ctx.themes.theme)
    icon = provider.mark("error")
    expected = ui_ctx.themes.theme.colors["danger"]
    for mode in (QIcon.Mode.Normal, QIcon.Mode.Disabled):
        colors = opaque_colors(icon.pixmap(QSize(24, 24), mode).toImage())
        assert colors
        assert all(
            max(
                abs(int(color[index : index + 2], 16) - int(expected[index : index + 2], 16))
                for index in (1, 3, 5)
            )
            <= 2
            for color in colors
        )


def test_application_icon_has_pixmaps_at_every_master_scale(ui_ctx: UiContext) -> None:
    icon = ui_ctx.icons.app_icon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        assert not icon.pixmap(QSize(size, size)).isNull(), size


@pytest.mark.parametrize("icon_name", ["save", "run", "dock-bottom", "byte-rule"])
def test_tint_per_theme(icon_name: str, qapp: object) -> None:
    root = resources_dir() / "icons" / "actions"
    for theme_id in THEME_ORDER:
        if theme_id == "system":
            continue
        theme = load_theme(read_resource("themes", f"{theme_id}.toml"), theme_id)
        text = theme.colors["text"]
        base = theme.colors["base"]
        accent = theme.colors["accent"]
        for wanted in (text, accent, mix(text, base, DISABLED_MIX)):
            for size in ("24", "16"):
                svg = (root / size / f"{icon_name}.svg").read_text(encoding="utf-8")
                solid = opaque_colors(render(svg.replace("currentColor", wanted), int(size) * 2))
                off = [
                    color
                    for color in solid
                    if max(
                        abs(int(color[index : index + 2], 16) - int(wanted[index : index + 2], 16))
                        for index in (1, 3, 5)
                    )
                    > 2
                ]
                assert solid and not off, (icon_name, size, theme_id, sorted(solid), wanted)


@pytest.mark.parametrize(
    ("size", "master"),
    [(16, "app-16"), (32, "app-32"), (64, "app-64"), (256, "app-256")],
)
def test_hicolor_png_matches_the_qtsvg_approval_render(
    size: int, master: str, qapp: object
) -> None:
    svg = read_resource("icons", "app", f"{master}.svg").decode("utf-8")
    actual = render(svg, size)
    reference_path = (
        Path(__file__).resolve().parents[2]
        / "packaging"
        / "icons"
        / "linux"
        / "hicolor"
        / f"{size}x{size}"
        / "apps"
        / "protobench.png"
    )
    expected = QImage(str(reference_path)).convertToFormat(QImage.Format.Format_ARGB32)
    assert not expected.isNull(), reference_path
    assert_channel_delta_at_most_two(actual, expected)


def test_action_id_fallback_allows_underscores(ui_ctx: UiContext, tmp_path: Path) -> None:
    for size in (16, 24):
        folder = tmp_path / "actions" / str(size)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "my_action.svg").write_text(SVG, "utf-8")
    provider = IconProvider(tmp_path, ui_ctx.themes.theme)
    assert provider.svg_text("my_action", small=False) == SVG
    assert not provider.icon("my_action").isNull()


@pytest.mark.parametrize("name", ("../save", "/absolute", "save.svg", "save\\other"))
def test_icon_names_cannot_escape_the_resource_root(ui_ctx: UiContext, name: str) -> None:
    with pytest.raises(IconError):
        ui_ctx.icons.svg_text(name, small=False)
