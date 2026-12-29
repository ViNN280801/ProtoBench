"""The exchange clock changes wall time on screen while preserving the recorded instants."""

from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QDateTime, QTimeZone
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot

from protobench.application.exchange import Exchange, Record
from protobench.application.settings import monitor
from protobench.application.settings.facade import Settings
from protobench.domain.devices import ChannelKind
from protobench.domain.transport import Rx
from protobench.infrastructure.settings_qt import QSettingsStore
from protobench.presentation.areas.exchange_feed import ExchangeFeed
from protobench.presentation.areas.records import Records
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt


def _record(utc: str, fraction: int = 999_999_999) -> Record:
    seconds = int(datetime.fromisoformat(utc).timestamp())
    return Record(
        "sample",
        1,
        1,
        seconds * 1_000_000_000 + fraction,
        ChannelKind.SERIAL,
        "rx",
        elapsed=2_123_456_789,
        delta=-1_987_654_321,
    )


def test_zone_round_trips_as_a_view_preference(ui_ctx: UiContext) -> None:
    key = monitor.TIME_ZONE
    settings = ui_ctx.settings
    assert key.name == "exchange/time_zone"
    assert settings.get(key) == "UTC"
    settings.set(key, "Asia/Kathmandu")
    assert settings.sync() is None

    restored = Settings(QSettingsStore(ui_ctx.settings_path), settings.registry)
    assert restored.get(key) == "Asia/Kathmandu"
    assert restored.profile_texts()[key.name] == "Asia/Kathmandu"
    restored.reset(key)
    assert restored.get(key) == "UTC"


@pytest.mark.parametrize(
    ("utc", "expected"),
    [
        ("2024-03-10T06:59:59Z", "01:59:59"),
        ("2024-03-10T07:00:00Z", "03:00:00"),
        ("2024-11-03T05:59:59Z", "01:59:59"),
        ("2024-11-03T06:00:00Z", "01:00:00"),
    ],
)
def test_zone_uses_the_record_instant_at_dst_transitions(
    ui_ctx: UiContext, utc: str, expected: str
) -> None:
    ui_ctx.settings.set(monitor.TIME_ZONE, "America/New_York")
    table = Records(ui_ctx, ui_ctx.themes)
    assert table.cell(_record(utc), 0) == f"{expected}.999999"


def test_reformat_existing_and_new_rows_without_changing_capture_time(ui_ctx: UiContext) -> None:
    table = Records(ui_ctx, ui_ctx.themes)
    record = _record("2024-01-01T22:30:01Z", 123_456_789)
    table.rows.append(record)
    index = table.index(0, 0)
    assert table.data(index) == "22:30:01.123456"

    ui_ctx.settings.set(monitor.TIME_ZONE, "Asia/Kathmandu")
    table.options()
    assert table.data(index) == "04:15:01.123456"
    assert table.cell(record, 0, full=True) == table.data(index)
    assert table.cell(_record("2024-01-01T22:30:01Z", 9_876), 0) == "04:15:01.000009"
    assert table.rows[0] is record
    assert record.stamp("absolute") == "22:30:01.123456"

    for digits, suffix in enumerate(("", ".1", ".12", ".123", ".1234", ".12345", ".123456")):
        ui_ctx.settings.set(monitor.PRECISION, digits)
        table.options()
        assert table.data(index) == "04:15:01" + suffix

    ui_ctx.settings.reset(monitor.TIME_ZONE)
    table.options()
    assert table.data(index) == "22:30:01.123456"


def test_zone_does_not_shift_durations(ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(monitor.TIME_ZONE, "UTC+05:45")
    ui_ctx.settings.set(monitor.PRECISION, 3)
    table = Records(ui_ctx, ui_ctx.themes)
    record = _record("2024-01-01T00:00:00Z")
    assert table.cell(record, 0) == "05:45:00.999"

    for clock, expected in (("relative", "2.123"), ("delta", "-1.987")):
        ui_ctx.settings.set(monitor.CLOCK, clock)
        table.options()
        assert table.cell(record, 0) == expected


@pytest.mark.parametrize("invalid", ["", "Not/AZone", "UTC+99:00", "\N{SNOWMAN}"])
def test_unavailable_zone_uses_utc(ui_ctx: UiContext, invalid: str) -> None:
    ui_ctx.settings.set(monitor.TIME_ZONE, invalid)
    table = Records(ui_ctx, ui_ctx.themes)
    assert table.time_zone == "UTC"
    assert table.cell(_record("2024-05-01T07:59:59Z"), 0) == "07:59:59.999999"


def test_system_choice_uses_local_time_for_the_record_date(ui_ctx: UiContext) -> None:
    ui_ctx.settings.set(monitor.TIME_ZONE, "system")
    table = Records(ui_ctx, ui_ctx.themes)
    assert table.time_zone == "system"
    for utc in ("2024-01-01T00:00:00Z", "2024-07-01T00:00:00Z"):
        record = _record(utc)
        local = QDateTime.fromSecsSinceEpoch(record.wall_ns // 1_000_000_000)
        assert table.cell(record, 0) == local.toString("HH:mm:ss") + ".999999"


def test_available_zones_cover_qt_catalog_once() -> None:
    from protobench.presentation.areas.log_time import available_time_zones

    ids = available_time_zones()
    expected = {bytes(zone.data()).decode("ascii") for zone in QTimeZone.availableTimeZoneIds()}
    assert len(set(ids)) == len(ids)
    assert set(ids) == expected - {"UTC", "system"}


def test_send_page_refreshes_when_only_the_zone_changes(ui_ctx: UiContext, qtbot: QtBot) -> None:
    parent = QWidget()
    qtbot.addWidget(parent)
    feed = ExchangeFeed(ui_ctx, parent)
    log = Exchange("sample")
    log.post(Rx(1, b"x"))
    feed.refresh(log)
    before = feed.view.item(0, 0)
    assert before is not None
    utc = before.text()

    ui_ctx.settings.set(monitor.TIME_ZONE, "UTC+05:45")
    feed.refresh(log)
    after = feed.view.item(0, 0)
    assert after is not None
    shifted = datetime.strptime(utc, "%H:%M:%S.%f") + timedelta(hours=5, minutes=45)
    assert after.text() == shifted.strftime("%H:%M:%S.%f")
