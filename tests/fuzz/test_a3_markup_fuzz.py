"""Hypothesis properties for A3 program and device tooltip markup escaping."""

from __future__ import annotations

import html
from html.parser import HTMLParser
from typing import Literal, cast

from hypothesis import example, given, strategies as st
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox

from protobench.domain.model.experiment import (
    ExperimentDocument,
    IfStep,
    LogStep,
    PromptStep,
)
from protobench.presentation.connection.connection_panel import (
    SECOND_LINE_ROLE,
    DeviceComboModel,
)
from protobench.presentation.connection.device_text import escape_tooltip
from protobench.presentation.program_tab.step_model import StepTreeModel

_NO_SURROGATES: tuple[Literal["Cs"], ...] = ("Cs",)
_TEXT = st.text(alphabet=st.characters(blacklist_categories=_NO_SURROGATES), max_size=512)


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.data: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)

    def handle_data(self, data: str) -> None:
        self.data.append(data)


def _assert_single_escaped_literal(escaped: str, raw: str) -> None:
    assert "<" not in escaped and ">" not in escaped
    parser = _Parser()
    parser.feed(escaped)
    parser.close()
    assert parser.tags == []
    assert html.unescape(escaped) == raw
    assert "".join(parser.data) == raw


def _assert_literal_tooltip(tip: str, raw: str) -> None:
    escaped = html.escape(raw, quote=True)
    if escaped == raw:
        assert tip == raw
    else:
        assert tip == f'<span style="white-space: pre-wrap">{escaped}</span>'
    _assert_single_escaped_literal(escaped, raw)


def _t(key: str, /, **kw: object) -> str:
    if "message" in kw:
        return str(kw["message"])
    return key


@given(text=_TEXT)
@example(text="<font color='#ff0000'>QZLEG7</font>")
@example(text="<img src=x>")
@example(text="<img src=x onerror=alert(1)>")
@example(text="<qt>")
@example(text="<table><tr><td>x")
@example(text="&lt;font color=&#x27;#ff0000&#x27;&gt;QZLEG7&lt;/font&gt;")
@example(text="&lt;script&gt;&amp;&#39;<img src=x onerror=alert(1)>")
@example(text='line1\n" onclick="alert(1)" \'<svg/onload=alert(1)>')
@example(text="")
def test_escape_tooltip_literal_roundtrip_bounded(text: str) -> None:
    escaped = escape_tooltip(text)
    assert escaped == html.escape(text, quote=True)
    _assert_single_escaped_literal(escaped, text)


@given(message=_TEXT, issue=_TEXT)
@example(message="<font color='#ff0000'>QZLEG7</font>", issue="")
@example(message="<font color='#ff0000'>QZLEG7</font>", issue="<b>bad</b>")
@example(message="<qt>", issue="<img src=x>")
@example(message="<table><tr><td>x", issue="&lt;already&gt;")
@example(message="", issue="<font color='#ff0000'>QZLEG7</font>")
@example(message="line1\n<font color='#ff0000'>QZLEG7</font>", issue="\"q\" 'a' &amp;")
def test_step_model_tooltip_escapes_summary_and_issue_once(message: str, issue: str) -> None:
    step = PromptStep(id="p1", message=message)
    branch = IfStep(
        id="if1",
        when="1",
        then_steps=(),
        else_steps=(LogStep(id="e1", message="plain"),),
    )
    model = StepTreeModel()
    model.set_translator(_t, "hold", [])
    model.set_document(ExperimentDocument(id="d", name="n", program=(step, branch)))
    model.set_step_issues({"p1": issue} if issue else {})

    idx = model.index_of_step("p1", 2)
    assert idx.isValid()
    tip = model.data(idx, Qt.ItemDataRole.ToolTipRole)
    assert isinstance(tip, str)
    expected = f"{message}\n{issue}" if issue else message
    _assert_literal_tooltip(tip, expected)
    assert model.data(idx, Qt.ItemDataRole.DisplayRole) == message

    branch_index = model.index_of_step("if1", 0)
    group_index = model.index(0, 2, branch_index)
    group_node = model.node_at(group_index)
    assert group_node is not None and group_node.step is None
    group_tip = model.data(group_index, Qt.ItemDataRole.ToolTipRole)
    group_col2 = model.data(group_index, Qt.ItemDataRole.DisplayRole)
    group_col1 = model.data(model.index(0, 1, branch_index), Qt.ItemDataRole.DisplayRole)
    group_display = group_col2 or group_col1
    assert isinstance(group_tip, str) and isinstance(group_display, str)
    _assert_literal_tooltip(group_tip, group_display)


@given(second=_TEXT, main=_TEXT)
@example(
    second="no own name - SN <font color='#ff0000'>QZLEG7</font>",
    main="Device <b>1</b>",
)
@example(second="<qt>", main="combo")
@example(second="<img src=x onerror=alert(1)>", main="")
@example(second="<table><tr><td>x", main="m")
@example(second="&lt;img src=x&gt; & ' \"", main="m")
def test_device_combo_tooltip_escaped_second_line_raw(second: str, main: str) -> None:
    model = DeviceComboModel(cast(QComboBox, None))
    model.set_rows((("id-1", main, second, True, True),))
    idx = model.index(0, 0)
    tip = model.data(idx, int(Qt.ItemDataRole.ToolTipRole))
    assert isinstance(tip, str)
    _assert_literal_tooltip(tip, second)
    assert model.data(idx, SECOND_LINE_ROLE) == second
    assert model.data(idx, int(Qt.ItemDataRole.DisplayRole)) == main
