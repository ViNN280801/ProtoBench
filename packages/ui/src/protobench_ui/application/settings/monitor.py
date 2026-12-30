"""View preferences, excluding payloads and private paths from profile exchange."""

from protobench_observation.exchange import VIEWS, TIMES, FORMATS
from protobench_ui.application.settings.keys import (
    AnyKey,
    BoolCodec,
    ChoiceCodec,
    IntCodec,
    SettingKey,
    StrCodec,
    StrListCodec,
)
from protobench_ui.domain.terminal import ENDINGS

LIMIT = SettingKey("exchange/limit", 200000, IntCodec(1, 2000000))
DECODE = SettingKey("exchange/decode", True, BoolCodec())
FOLLOW = SettingKey("exchange/follow", True, BoolCodec())
VIEW = SettingKey("exchange/view", "hex", ChoiceCodec(VIEWS))
CLOCK = SettingKey("exchange/clock", "absolute", ChoiceCodec(TIMES))
TIME_ZONE = SettingKey("exchange/time_zone", "UTC", StrCodec(128))
PRECISION = SettingKey("exchange/precision", 6, IntCodec(0, 6))
COLUMNS = SettingKey("exchange/columns", (), StrListCodec(12, 16))
MAX_COLUMN_WIDTH = 8192
# Zero lets the current Qt style supply the default width.
EVENT_WIDTHS = (
    SettingKey("exchange/event_time_width", 0, IntCodec(0, MAX_COLUMN_WIDTH)),
    SettingKey("exchange/event_source_width", 0, IntCodec(0, MAX_COLUMN_WIDTH)),
)
PROBLEM_WIDTHS = (
    SettingKey("exchange/problem_severity_width", 0, IntCodec(0, MAX_COLUMN_WIDTH)),
    SettingKey("exchange/problem_where_width", 0, IntCodec(0, MAX_COLUMN_WIDTH)),
)
COLLAPSED = SettingKey("exchange/collapsed", False, BoolCodec(), in_profile=False)
FOLDER = SettingKey("capture/folder", "", StrCodec(), in_profile=False)
FORMAT = SettingKey("capture/format", "jsonl", ChoiceCodec(FORMATS))
SIZE = SettingKey("capture/size", 64, IntCodec(1, 64))
COUNT = SettingKey("capture/count", 10, IntCodec(1, 10))
QUICK = SettingKey("terminal/buttons", (), StrListCodec(32, 2048), in_profile=False)
PERIOD = SettingKey("terminal/period", 1000, IntCodec(1, 3600000))
TIMES_SENT = SettingKey("terminal/count", 0, IntCodec(0, 1000000))
ENDING = SettingKey("terminal/ending", "none", ChoiceCodec(tuple(ENDINGS)))
MODE = SettingKey("terminal/mode", "hex", ChoiceCodec(("hex", "text", "command")))
LAYOUTS = SettingKey("window/layouts", (), StrListCodec(32, 1024), in_profile=False)
LAST_LAYOUT = SettingKey("window/current_layout", "", StrCodec(1024), in_profile=False)
KEYS: tuple[AnyKey, ...] = (
    LIMIT,
    DECODE,
    FOLLOW,
    VIEW,
    CLOCK,
    TIME_ZONE,
    PRECISION,
    COLUMNS,
    *EVENT_WIDTHS,
    *PROBLEM_WIDTHS,
    COLLAPSED,
    FOLDER,
    FORMAT,
    SIZE,
    COUNT,
    QUICK,
    PERIOD,
    TIMES_SENT,
    ENDING,
    MODE,
    LAYOUTS,
    LAST_LAYOUT,
)
