"""Theme token files: loading, checks and WCAG contrast (product spec 14.7, UX84-UX96).

``tokens.base.toml`` holds fonts, sizes and motion; one colour file per theme holds exactly
:data:`COLOR_TOKENS`. The loader names missing and extra keys. ``system`` has no file: it
follows the OS between ``light`` and ``dark``.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass

THEME_ORDER = (
    "system",
    "light",
    "dark",
    "ocean",
    "forest",
    "graphite",
    "nord",
    "sepia",
    "dusk",
    "sunrise",
    "lagoon",
)
SYSTEM = "system"

COLOR_TOKENS = frozenset(
    {
        "window", "window_text", "base", "alt_base", "text", "button", "button_text",
        "highlight", "highlighted_text", "border", "ctl", "muted_text", "placeholder_text",
        "disabled_text", "danger", "danger_bg", "accent", "grid", "canvas_bg", "selection",
        "ok", "ok_bg", "warn", "warn_bg", "tx", "rx", "highlight_soft",
        "prefix", "address", "code", "length", "payload", "checksum", "suffix",
        "series_1", "series_2", "series_3", "series_4",
        "series_5", "series_6", "series_7", "series_8",
    }
)  # fmt: skip
BASE_TOKENS = frozenset(
    {"font_ui", "font_mono", "mono_size_pt", "radius_px", "focus_px", "motion_ms"}
)

#: (foreground, background, minimum ratio): text 4.5:1, borders and marks 3:1 (WCAG 2.1
#: 1.4.3 and 1.4.11).
CONTRAST_PAIRS: tuple[tuple[str, str, float], ...] = (
    ("text", "base", 4.5),
    ("window_text", "window", 4.5),
    ("muted_text", "base", 4.5),
    ("muted_text", "window", 4.5),
    ("highlighted_text", "highlight", 4.5),
    ("button_text", "button", 4.5),
    ("danger", "base", 4.5),
    ("accent", "base", 4.5),
    ("placeholder_text", "base", 4.5),
    ("ctl", "base", 3.0),
    ("highlight", "window", 3.0),
    ("disabled_text", "base", 3.0),
    ("disabled_text", "window", 3.0),
    ("ok", "base", 4.5),
    ("ok", "window", 4.5),
    ("warn", "base", 4.5),
    ("warn", "window", 4.5),
    ("tx", "base", 4.5),
    ("tx", "window", 4.5),
    ("rx", "base", 4.5),
    ("rx", "window", 4.5),
    ("prefix", "base", 3.0),
    ("address", "base", 3.0),
    ("code", "base", 3.0),
    ("length", "base", 3.0),
    ("payload", "base", 3.0),
    ("checksum", "base", 3.0),
    ("suffix", "base", 3.0),
)

_COLOR_RE = re.compile(r"#[0-9a-f]{6}")


class ThemeError(ValueError):
    """A refused token file: ``code`` and the offending keys."""

    def __init__(self, code: str, keys: tuple[str, ...] = ()) -> None:
        super().__init__(f"{code}: {', '.join(keys)}" if keys else code)
        self.code = code
        self.keys = keys


@dataclass(frozen=True, slots=True)
class Theme:
    """One colour theme."""

    id: str
    name_key: str
    scheme: str
    colors: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class BaseTokens:
    """Fonts, sizes and motion shared by every theme."""

    font_ui: str
    font_mono: str
    mono_size_pt: int
    radius_px: int
    focus_px: int
    motion_ms: int


def _parse(data: bytes) -> dict[str, object]:
    try:
        return tomllib.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ThemeError("syntax") from exc


def _exact_keys(table: Mapping[str, object], expected: frozenset[str]) -> None:
    missing = tuple(sorted(expected - set(table)))
    if missing:
        raise ThemeError("missing", missing)
    extra = tuple(sorted(set(table) - expected))
    if extra:
        raise ThemeError("extra", extra)


def load_theme(data: bytes, theme_id: str) -> Theme:
    """Parse a colour file: ``name_key``, ``scheme`` and a ``[colors]`` table."""
    doc = _parse(data)
    _exact_keys(doc, frozenset({"name_key", "scheme", "colors"}))
    name_key, scheme, colors = doc["name_key"], doc["scheme"], doc["colors"]
    if (
        not isinstance(name_key, str)
        or scheme not in ("light", "dark")
        or not isinstance(colors, dict)
    ):
        raise ThemeError("header")
    table: dict[str, object] = colors  # pyright: ignore[reportUnknownVariableType]
    _exact_keys(table, COLOR_TOKENS)
    bad = tuple(
        sorted(k for k, v in table.items() if not (isinstance(v, str) and _COLOR_RE.fullmatch(v)))
    )
    if bad:
        raise ThemeError("color", bad)
    return Theme(theme_id, name_key, str(scheme), {k: str(v) for k, v in table.items()})


def load_base_tokens(data: bytes) -> BaseTokens:
    """Parse ``tokens.base.toml``."""
    doc = _parse(data)
    _exact_keys(doc, BASE_TOKENS)
    texts = (doc["font_ui"], doc["font_mono"])
    numbers = (doc["mono_size_pt"], doc["radius_px"], doc["focus_px"], doc["motion_ms"])
    if not all(isinstance(t, str) for t in texts) or not all(
        isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 1000 for n in numbers
    ):
        raise ThemeError("base")
    font_ui, font_mono = (str(t) for t in texts)
    size, radius, focus, motion = (int(n) for n in numbers)  # type: ignore[call-overload]
    return BaseTokens(font_ui, font_mono, size, radius, focus, motion)


def _channel(value: int) -> float:
    c = value / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def luminance(color: str) -> float:
    """Relative luminance of ``#rrggbb`` (WCAG 2.1)."""
    r, g, b = (int(color[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast(first: str, second: str) -> float:
    """WCAG contrast ratio of two colours."""
    a, b = sorted((luminance(first), luminance(second)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def contrast_failures(theme: Theme) -> list[tuple[str, str, float, float]]:
    """Pairs of :data:`CONTRAST_PAIRS` below their minimum: (fg, bg, ratio, minimum)."""
    out: list[tuple[str, str, float, float]] = []
    for fg, bg, minimum in CONTRAST_PAIRS:
        ratio = contrast(theme.colors[fg], theme.colors[bg])
        if ratio < minimum:
            out.append((fg, bg, ratio, minimum))
    return out


def resolve(theme_id: str, os_is_dark: bool) -> str:
    """Concrete theme for ``theme_id``: ``system`` follows the OS."""
    if theme_id == SYSTEM:
        return "dark" if os_is_dark else "light"
    return theme_id
