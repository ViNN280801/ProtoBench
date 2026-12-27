"""The filter bar edits a view, leaving timestamps and raw values intact."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QWidget
from pytestqt.qtbot import QtBot
from qt.layout_probe import clipped_widgets

from protobench.application.observation_filters import MAX_RULES, Filters, Rule
from protobench.presentation.context import UiContext
from protobench.presentation.observation_filters import FilterBar


@pytest.fixture
def bar(qtbot: QtBot, ui_ctx: UiContext) -> FilterBar:
    host = QWidget()
    qtbot.addWidget(host)
    result = FilterBar(ui_ctx, host)
    result.setParent(None)
    qtbot.addWidget(result)
    result.resize(900, result.sizeHint().height())
    result.show()
    return result


def test_search_and_reset(bar: FilterBar, qtbot: QtBot) -> None:
    assert bar.filters() == Filters()
    with qtbot.waitSignal(bar.changed):
        bar.mode.setCurrentIndex(1)
    bar.query.setText("A? 0Z")
    bar.show_error(5)
    assert bar.query.property("invalid") and bar.query.selectedText() == "Z"
    bar.show_error(None)
    assert not bar.query.property("invalid")
    bar.query.setText("A? 01")
    bar.manufacturer.setText("Acme")
    bar.direction.setCurrentIndex(bar.direction.findData("tx"))
    bar.expanded.click()
    bar.channel.setCurrentIndex(bar.channel.findData("usb"))
    bar.minimum.setValue(0)
    bar.maximum.setValue(10)
    bar.errors.click()
    bar.expanded.click()
    assert bar.filters() == Filters(
        query="A? 01",
        mode="hex",
        direction="tx",
        channel="usb",
        manufacturer="Acme",
        min_bytes=0,
        max_bytes=10,
        errors_only=True,
    )
    with qtbot.waitSignal(bar.changed):
        bar.clear_button.click()
    assert bar.filters() == Filters()


def test_utc_selection_keeps_exact_endpoints_until_edited(bar: FilterBar) -> None:
    start = 1_702_424_200_000_012_345
    end = start + 678
    bar.set_range(start, end)
    assert bar.filters() == Filters(after_ns=start, before_ns=end)
    assert bar.expanded.isChecked()
    bar.until.edit.setDateTime(bar.until.edit.dateTime().addMSecs(1))
    assert bar.filters().before_ns == 1_702_424_200_001_999_999
    bar.since.check.click()
    assert bar.filters().after_ns is None
    bar.reset()
    assert bar.filters() == Filters()


def test_range_preset_uses_trace_clock(bar: FilterBar) -> None:
    assert not bar.period.isEnabled()
    bar.set_anchor(50_000_000_000)
    bar.period.setCurrentIndex(1)
    assert bar.filters() == Filters(after_ns=40_000_000_000, before_ns=50_000_000_000)
    bar.set_anchor(None)
    assert not bar.period.isEnabled()


def test_context_rules_are_bounded_and_can_be_reenabled(bar: FilterBar) -> None:
    for i in range(MAX_RULES):
        bar.add_rule("name", str(i))
    assert not bar.can_add_rule("name", "extra")
    bar.add_rule("name", "extra")
    assert len(bar.filters().rules) == MAX_RULES
    bar.rule_enabled.click()
    assert bar.can_add_rule("name", str(MAX_RULES - 1))
    bar.add_rule("name", str(MAX_RULES - 1))
    assert len(bar.filters().rules) == MAX_RULES
    bar.remove_rule.click()
    assert bar.can_add_rule("name", "extra")
    assert not bar.can_add_rule("name", "extra" * 5000)
    assert not bar.can_add_rule("invalid-field", "")


def test_mid_byte_input_keeps_the_insertion_point(bar: FilterBar) -> None:
    bar.mode.setCurrentIndex(1)
    bar.query.insert("A")
    bar.show_error(1)
    bar.query.insert("5")
    assert bar.filters().query == "A5"


def test_named_preset_reuses_metadata_without_payload(bar: FilterBar) -> None:
    bar.set_range(4000, 8000)
    bar.direction.setCurrentIndex(bar.direction.findData("rx"))
    bar.errors.click()
    bar.add_rule("serial", "sample")
    expected = bar.filters()
    bar.add_rule("data", "CA FE")
    bar.query.setText("private payload")
    bar.presets.names.setEditText("Lab")
    bar.presets.save.click()
    assert not bar.presets.save.isEnabled()
    bar.reset()
    bar.presets.apply.click()
    assert bar.filters() == expected
    bar.presets.remove.click()
    assert bar.presets.names.count() == 0 and not bar.presets.apply.isEnabled()


@pytest.mark.parametrize("language,theme", [("ru", "dark"), ("en", "light")])
def test_rules_retranslate_without_altering_filters(
    bar: FilterBar, ui_ctx: UiContext, language: str, theme: str
) -> None:
    bar.add_rule("name", "Lab")
    bar.add_rule("name", "Lab")
    bar.add_rule("data", "01 AB " * 1024, exclude=True)
    bar.rule_enabled.click()
    assert bar.filters().rules == (Rule("name", "Lab"),)
    ui_ctx.translator.set_language(language)
    ui_ctx.themes.apply(theme)
    bar.retranslate()
    bar.expanded.click()
    bar.resize(900, bar.sizeHint().height())
    assert bar.width() == 900 and clipped_widgets(bar) == []
    assert bar.filters().rules == (Rule("name", "Lab"),)
    bar.rule_enabled.click()
    assert bar.filters().rules[-1] == Rule("data", "01 AB " * 1024, True)
    bar.remove_rule.click()
    assert bar.filters().rules == (Rule("name", "Lab"),)
    bar.reset()
    assert bar.filters() == Filters()
    assert not bar.rule_row.isVisible()
