"""The program's setting keys (product spec section 9).

Session data and the window geometry, state and last page are the user's, not the look:
they stay out of the exported, imported and reset profile (``in_profile=False``, UX73).
"""

from __future__ import annotations

from collections.abc import Iterable

from protobench_ui.application.export_image import DPI_PRESETS, MAX_WIDTH_MM, PDF_DPI, SCREEN_DPI
from protobench_ui.application.licence_modules import MODULE_IDS
from protobench_ui.application.protocol_editor import valid_recovery_token
from protobench_ui.application.settings.keys import (
    BoolCodec,
    BytesCodec,
    ChoiceCodec,
    FloatCodec,
    IntCodec,
    SettingKey,
    SettingsRegistry,
    StrListCodec,
    StrCodec,
    MAX_TEXT,
)
from protobench_ui.application.settings.monitor import KEYS as MONITOR_KEYS
from protobench_ui.application.themes import THEME_ORDER as THEME_ORDER

LANGUAGES = ("en", "ru")
SETTINGS_PAGES = ("view", "language", "keys", "profile", "behaviour")

THEME = SettingKey("ui/theme", "lagoon", ChoiceCodec(THEME_ORDER))
MAIN_GEOMETRY = SettingKey("window/main/geometry", b"", BytesCodec(), in_profile=False)
MAIN_STATE = SettingKey("window/main/state", b"", BytesCodec(), in_profile=False)
NAV_WIDTH = SettingKey("window/main/navigation", 0, IntCodec(0, 200), in_profile=False)
CATALOG_SPLIT = SettingKey("window/main/catalog", 67, IntCodec(20, 80), in_profile=False)
OBSERVATION_SPLIT = SettingKey("window/main/observation", 69, IntCodec(20, 80), in_profile=False)
CONNECTION_SPLIT = SettingKey("window/main/connection", 62, IntCodec(20, 80), in_profile=False)
PLOT_SPLIT = SettingKey("window/main/plots", 68, IntCodec(20, 80), in_profile=False)
HISTORY_SPLIT = SettingKey("window/main/history", 67, IntCodec(20, 80), in_profile=False)
SETTINGS_GEOMETRY = SettingKey("window/settings/geometry", b"", BytesCodec(), in_profile=False)
SETTINGS_PAGE = SettingKey(
    "window/settings/page", "view", ChoiceCodec(SETTINGS_PAGES), in_profile=False
)
LICENCES_MODULE = SettingKey(
    "window/licences/module", "all", ChoiceCodec(("all", *MODULE_IDS)), in_profile=False
)
LICENCES_GEOMETRY = SettingKey("window/licences/geometry", b"", BytesCodec(), in_profile=False)
SESSION_NAMES = SettingKey(
    "session/names", (), StrListCodec(max_items=64, max_item_length=120), in_profile=False
)
SESSION_AUTO_NUMBERS = SettingKey(
    "session/auto_numbers", (), StrListCodec(max_items=64, max_item_length=20), in_profile=False
)
SESSION_CURRENT = SettingKey("session/current", 0, IntCodec(0, 63), in_profile=False)
DETAILS_OPEN = SettingKey("session/details_open", False, BoolCodec(), in_profile=False)
CONFIRM_EXIT = SettingKey("behaviour/confirm_exit", True, BoolCodec())
RESTORE_SESSIONS = SettingKey("behaviour/restore_sessions", True, BoolCodec())

# Plot templates and last plot look (UX67, PS 7): user data, not exported look-and-feel keys.
PLOT_TEMPLATE_SLOTS = tuple(
    SettingKey(f"plots/template_{index:02d}", "", StrCodec(60000), in_profile=False)
    for index in range(64)
)
PLOT_TEMPLATE_INDEX = SettingKey(
    "plots/template_index", (), StrListCodec(max_items=64, max_item_length=64), in_profile=False
)
PLOT_LAST_TEMPLATE = SettingKey("plots/last_template", "", StrCodec(128), in_profile=False)
PLOT_DEFAULT_SETTINGS = SettingKey("plots/default_look", "", StrCodec(60000), in_profile=False)
EXPORT_LAST_FOLDER = SettingKey("plots/export_last_folder", "", StrCodec(4096), in_profile=False)
EXPORT_LAYOUT = SettingKey(
    "plots/export_layout", "rows", ChoiceCodec(("rows", "long", "aligned")), in_profile=False
)
EXPORT_FORMAT = SettingKey(
    "plots/export_format", "csv", ChoiceCodec(("csv", "xlsx")), in_profile=False
)
EXPORT_DELIMITER = SettingKey(
    "plots/export_delimiter",
    "comma",
    ChoiceCodec(("comma", "semicolon", "tab")),
    in_profile=False,
)
EXPORT_BOM = SettingKey("plots/export_bom", False, BoolCodec(), in_profile=False)
EXPORT_VALUE_TIMES = SettingKey("plots/export_value_times", True, BoolCodec(), in_profile=False)
EXPORT_IMAGE_FORMAT = SettingKey(
    "plots/export_image_format",
    "png",
    ChoiceCodec(("png", "svg", "pdf")),
    in_profile=False,
)
EXPORT_IMAGE_BG = SettingKey(
    "plots/export_image_bg", "print", ChoiceCodec(("print", "screen")), in_profile=False
)
EXPORT_PNG_DPI = SettingKey(
    "plots/export_png_dpi",
    SCREEN_DPI,
    IntCodec(min(DPI_PRESETS), max(DPI_PRESETS)),
    validator=DPI_PRESETS.__contains__,
    in_profile=False,
)
EXPORT_PDF_DPI = SettingKey(
    "plots/export_pdf_dpi",
    PDF_DPI,
    IntCodec(min(DPI_PRESETS), max(DPI_PRESETS)),
    validator=DPI_PRESETS.__contains__,
    in_profile=False,
)
EXPORT_PNG_MM = SettingKey(
    "plots/export_png_mm", 0.0, FloatCodec(0.0, MAX_WIDTH_MM), in_profile=False
)
EXPORT_ALIGN_METHOD = SettingKey(
    "plots/export_align_method",
    "auto",
    ChoiceCodec(("auto", "rows", "linear", "hold", "nearest")),
    in_profile=False,
)
EXPORT_BASE_SERIES = SettingKey("plots/export_base_series", "", StrCodec(256), in_profile=False)

SESSION_PROFILES = SettingKey(
    "session/profile_ids", (), StrListCodec(max_items=64, max_item_length=40), in_profile=False
)
SESSION_DRAFTS = tuple(
    SettingKey(f"session/draft_{index}", "", StrCodec(MAX_TEXT), in_profile=False)
    for index in range(64)
)
PROTOCOL_COLUMNS = SettingKey(
    "protocol/columns", (), StrListCodec(max_items=16, max_item_length=64)
)
PROTOCOL_SPLIT = SettingKey("protocol/split", 55, IntCodec(15, 85))
CRC_PICKER_SPLIT = SettingKey("protocol/crc_picker_split", 40, IntCodec(20, 80))
PROTOCOL_STAGE = SettingKey("protocol/stage", 3, IntCodec(0, 3))
PROTOCOL_BLOCK_SPLIT = SettingKey("protocol/block_split", 62, IntCodec(15, 90))
PROTOCOL_BLOCK_SCOPE = SettingKey(
    "protocol/block_scope", "command", ChoiceCodec(("command", "group", "protocol"))
)
PROGRAM_SPLIT = SettingKey("programs/split", 60, IntCodec(15, 85))
PROGRAM_FOLLOW = SettingKey("programs/follow", True, BoolCodec())
PROGRAM_LAST_PATH = SettingKey("programs/last_path", "", StrCodec(4096), in_profile=False)


def _recovery_setting(token: str) -> bool:
    return not token or valid_recovery_token(token)


PROTOCOL_DRAFTS = tuple(
    SettingKey(
        f"session/protocol_draft_{i}",
        "",
        StrCodec(256),
        validator=_recovery_setting,
        in_profile=False,
    )
    for i in range(64)
)
PROTOCOL_CLEANUP = tuple(
    SettingKey(
        f"session/protocol_cleanup_{i}",
        "",
        StrCodec(256),
        validator=_recovery_setting,
        in_profile=False,
    )
    for i in range(64)
)
PROTOCOL_PATHS = tuple(
    SettingKey(f"session/protocol_{i}", "", StrCodec(4096), in_profile=False) for i in range(64)
)
KEYS_GROUP = "keys"
MAX_STORED_KEYS = 16
"""Keys stored for one action: its defaults (never cut) plus the user's own."""


def language_key(default: str) -> SettingKey[str]:
    """The interface language; the default comes from the OS locale (Q-LANG)."""
    return SettingKey("ui/language", default, ChoiceCodec(LANGUAGES))


def shortcut_key(action_id: str) -> SettingKey[tuple[str, ...]]:
    """The user's sequences of one action; absent means the defaults."""
    return SettingKey(
        f"{KEYS_GROUP}/{action_id}", (), StrListCodec(max_items=MAX_STORED_KEYS, max_item_length=64)
    )


def build_registry(default_language: str, action_ids: Iterable[str]) -> SettingsRegistry:
    """Every key the program knows; the pre-parser refuses all other names."""
    registry = SettingsRegistry(
        [
            language_key(default_language),
            THEME,
            *MONITOR_KEYS,
            MAIN_GEOMETRY,
            MAIN_STATE,
            NAV_WIDTH,
            CATALOG_SPLIT,
            OBSERVATION_SPLIT,
            CONNECTION_SPLIT,
            PLOT_SPLIT,
            HISTORY_SPLIT,
            SETTINGS_GEOMETRY,
            SETTINGS_PAGE,
            LICENCES_GEOMETRY,
            LICENCES_MODULE,
            SESSION_NAMES,
            SESSION_AUTO_NUMBERS,
            SESSION_PROFILES,
            *SESSION_DRAFTS,
            *PROTOCOL_PATHS,
            *PROTOCOL_DRAFTS,
            *PROTOCOL_CLEANUP,
            PROTOCOL_COLUMNS,
            PROTOCOL_SPLIT,
            CRC_PICKER_SPLIT,
            PROTOCOL_STAGE,
            PROTOCOL_BLOCK_SPLIT,
            PROTOCOL_BLOCK_SCOPE,
            PROGRAM_SPLIT,
            PROGRAM_FOLLOW,
            PROGRAM_LAST_PATH,
            SESSION_CURRENT,
            DETAILS_OPEN,
            CONFIRM_EXIT,
            RESTORE_SESSIONS,
            *PLOT_TEMPLATE_SLOTS,
            PLOT_TEMPLATE_INDEX,
            PLOT_LAST_TEMPLATE,
            PLOT_DEFAULT_SETTINGS,
            EXPORT_LAST_FOLDER,
            EXPORT_LAYOUT,
            EXPORT_FORMAT,
            EXPORT_DELIMITER,
            EXPORT_BOM,
            EXPORT_VALUE_TIMES,
            EXPORT_IMAGE_FORMAT,
            EXPORT_IMAGE_BG,
            EXPORT_PNG_DPI,
            EXPORT_PDF_DPI,
            EXPORT_PNG_MM,
            EXPORT_ALIGN_METHOD,
            EXPORT_BASE_SERIES,
        ]
    )
    for action_id in action_ids:
        registry.register(shortcut_key(action_id))
    return registry
