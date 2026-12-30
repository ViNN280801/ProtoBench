"""Qt checks for decoded response blocks, unsolicited labels, i18n, layout and contrast."""

import json
import os
from pathlib import Path
import random
import subprocess
import sys

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QApplication, QMainWindow
import pytest
from pytestqt.qtbot import QtBot
from support import source_pythonpath

from protobench.application.exchange import Exchange
from protobench.application.themes import contrast_failures
from protobench.domain.receive import BlockValue, Received
from protobench.domain.transport import ChannelError, Frame, Rx, Tx
from protobench.presentation.areas.exchange_dock import ExchangeDock
from protobench.presentation.context import UiContext

pytestmark = pytest.mark.qt

ROOT = Path(__file__).resolve().parents[2]


def block_values(abs_scaled: float = 12.345) -> tuple[BlockValue, ...]:
    return (
        BlockValue("head", "head", "const", 0, 2, b"\xe6\x08", b"\xe6\x08"),
        BlockValue(
            "time", "time", "field", 2, 6, 1000, (1000).to_bytes(4, "little"), unit="ms", field=True
        ),
        BlockValue(
            "absorption",
            "absorption",
            "field",
            6,
            10,
            abs_scaled,
            int(12345).to_bytes(4, "little"),
            unit="mAU",
            field=True,
        ),
        BlockValue(
            "photo", "photo", "field", 10, 14, 12000, int(12000).to_bytes(4, "little"), field=True
        ),
        BlockValue(
            "ref", "ref", "field", 14, 18, 11900, int(11900).to_bytes(4, "little"), field=True
        ),
    )


def sample_log() -> tuple[Exchange, dict[str, int]]:
    log = Exchange("s1")
    wire_m = b"\xe6\x08" + bytes(16)
    wire_u = b"\xe6\x08" + bytes(range(16))
    log.post(Tx(10, b"\xe6\x02\x02", 1))
    # Matched reply for tx_id 7 and an unsolicited measurement frame.
    m = Received(
        wire_m,
        wire_m,
        20,
        blocks=(),
        matches=True,
        values=block_values(12.345),
        command_id="read_param",
        unsolicited=False,
    )
    log.post(Rx(20, wire_m, matched_tx_id=7))
    log.post(Frame(20, wire_m, 7, "", m))

    u = Received(
        wire_u,
        wire_u,
        30,
        matches=False,
        values=block_values(12.5),
        command_id="measurement_result",
        unsolicited=True,
    )
    log.post(Rx(30, wire_u, matched_tx_id=None))
    log.post(Frame(30, wire_u, None, "", u))

    # Unmatched raw frame (no unsolicited layout matched).
    raw_w = b"\x99\x01"
    raw_r = Received(raw_w, raw_w, 40, matches=False, values=(), command_id=None, unsolicited=True)
    log.post(Rx(40, raw_w))
    log.post(Frame(40, raw_w, None, "", raw_r))

    # Invalid frame (bad checksum).
    bad_w = b"\xe6\x08BAD"
    from protobench.domain.validation import issue

    bad_r = Received(
        bad_w,
        bad_w,
        50,
        problem=issue("receive.error.checksum", "sum"),
        matches=False,
        unsolicited=True,
    )
    log.post(Rx(50, bad_w))
    log.post(Frame(50, bad_w, None, "", bad_r))
    log.post(ChannelError("receive.error.checksum", (), 50))
    return log, {"matched": 1, "unsolicited": 2}


def make_dock(
    ctx: UiContext, qtbot: QtBot, log: Exchange | None = None
) -> tuple[QMainWindow, ExchangeDock]:
    log = log or sample_log()[0]
    win = QMainWindow()
    dock = ExchangeDock(ctx)
    win.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
    qtbot.addWidget(win)
    dock.bind({"s1": log}, {"s1": "Session One"}, "s1")
    dock.refresh(True)
    return win, dock


def _select_command(dock: ExchangeDock, command_id: str | None, tx_ref: int | None) -> None:
    for i, r in enumerate(dock.table.rows):
        if r.command_id == command_id and r.tx_ref == tx_ref and r.direction == "rx":
            dock.view.selectRow(i)
            dock._detail()
            return
    raise AssertionError(f"row not found: {command_id} {tx_ref}")


def test_decoded_blocks_reach_summary_and_detail_for_matched_and_unsolicited(
    ui_ctx: UiContext, qtbot: QtBot
) -> None:
    log = sample_log()[0]
    win, dock = make_dock(ui_ctx, qtbot, log)
    assert len(dock.table.rows) == 6  # 1 TX + 4 RX + 1 error event (Frame adds no duplicate row)

    _select_command(dock, "read_param", 7)
    matched_row = dock.table.rows[dock.view.currentIndex().row()]
    summary = dock.table.cell(matched_row, 5)
    assert "read_param" in summary and "12.345" in summary and "mAU" in summary
    detail = dock.detail_hint.text()
    assert "read_param" in detail
    assert "absorption  [6:10]" in detail and "mAU" in detail and "12.345" in detail
    assert "time  [2:6]" in detail and "ms" in detail
    assert "E6 08" in detail
    assert not matched_row.unsolicited

    _select_command(dock, "measurement_result", None)
    u_row = dock.table.rows[dock.view.currentIndex().row()]
    assert u_row.unsolicited and u_row.tx_ref is None
    assert "measurement_result" in dock.table.cell(u_row, 5)
    assert (
        ui_ctx.t("exchange.decoded.unsolicited_header", command="measurement_result")
        in dock.detail_hint.text()
    )
    assert "12.5" in dock.detail_hint.text()

    # Unmatched frame is still visible in the log with an explicit unsolicited label.
    for i, r in enumerate(dock.table.rows):
        if r.raw == b"\x99\x01" and r.direction == "rx":
            dock.view.selectRow(i)
            dock._detail()
            break
    assert ui_ctx.t("exchange.decoded.unsolicited_raw") in dock.detail_hint.text()
    assert dock.table.cell(dock.table.rows[dock.view.currentIndex().row()], 5)

    # Rejected frame shows its translated reason and logs a filterable error event.
    row_idx, row = next(
        (i, r) for i, r in enumerate(dock.table.rows) if r.problem == "receive.error.checksum"
    )
    dock.view.selectRow(row_idx)
    dock._detail()
    assert ui_ctx.t("receive.error.checksum") in dock.detail_hint.text()
    assert ui_ctx.t("receive.error.checksum") in dock.table.cell(row, 5)
    from protobench.presentation.areas.records import Filter

    error_event = next(
        r for r in dock.table.rows if r.event == "receive.error.checksum" and r.error
    )
    assert not Filter(direction="errors").accepts(row)
    assert Filter(direction="errors").accepts(error_event)
    assert not Filter(direction="errors").accepts(matched_row)
    win.close()


@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_retranslation_and_block_presentation_in_both_languages_and_themes(
    ui_ctx: UiContext, qtbot: QtBot, language: str, theme: str
) -> None:
    old_lang = ui_ctx.translator.language
    try:
        ui_ctx.translator.set_language(language)
        ui_ctx.themes.apply(theme)
        win, dock = make_dock(ui_ctx, qtbot)
        _select_command(dock, "read_param", 7)
        text = dock.detail_hint.text()
        assert ui_ctx.t("exchange.decoded.matched_header", command="read_param") in text
        if language == "en":
            assert "Matched command: read_param" in text
        # Live switch without restart retranslates the open detail pane through retranslate().
        other = "en" if language == "ru" else "ru"
        ui_ctx.translator.set_language(other)
        dock.retranslate()
        text2 = dock.detail_hint.text()
        assert ("Matched command: read_param" in text2) is (other == "en")
        assert ui_ctx.themes.theme.id == theme
        assert contrast_failures(ui_ctx.themes.theme) == []
        assert not ui_ctx.translator.missing
        win.close()
    finally:
        ui_ctx.translator.set_language(old_lang)
        ui_ctx.themes.apply("light")


def test_lazy_block_cache_is_bounded_and_reused(ui_ctx: UiContext, qtbot: QtBot) -> None:
    log = sample_log()[0]
    win, dock = make_dock(ui_ctx, qtbot, log)
    r = next(row for row in dock.table.rows if row.command_id == "read_param")
    a = dock.table.block_rows(r)
    b = dock.table.block_rows(r)
    assert a is b and len(a) >= 5
    for n in range(300):
        from dataclasses import replace

        dock.table.block_rows(replace(r, seq=1000 + n))
    assert len(dock.table._block_cache) <= 256
    win.close()


@pytest.mark.parametrize("size_name", ["min", "large"])
@pytest.mark.parametrize("language", ["en", "ru"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_decoded_exchange_adaptive_layout_and_screenshots(
    ui_ctx: UiContext, qtbot: QtBot, tmp_path: Path, size_name: str, language: str, theme: str
) -> None:
    from qt.layout_probe import clipped_widgets

    old_lang = ui_ctx.translator.language
    out_dir = ROOT / "build" / "screenshots" / "w23"
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        ui_ctx.translator.set_language(language)
        ui_ctx.themes.apply(theme)
        ui_ctx.icons.set_theme(ui_ctx.themes.theme)
        win, dock = make_dock(ui_ctx, qtbot)
        win.resize(QSize(1180, 620) if size_name == "large" else QSize(760, 480))
        win.show()
        qtbot.waitExposed(win)
        QApplication.processEvents()
        QApplication.processEvents()
        _select_command(dock, "measurement_result", None)
        dock._detail()
        QApplication.processEvents()
        problems = clipped_widgets(win)
        assert problems == [], problems
        assert contrast_failures(ui_ctx.themes.theme) == []
        target = out_dir / f"exchange_{language}_{theme}_{size_name}.png"
        assert dock.grab().save(str(target), "PNG") and target.stat().st_size > 1000
        win.close()
    finally:
        ui_ctx.translator.set_language(old_lang)
        ui_ctx.themes.apply("light")


def test_monkey_interactions_keep_strings_translated_and_ui_alive(
    ui_ctx: UiContext, qtbot: QtBot
) -> None:
    old_lang = ui_ctx.translator.language
    rng = random.Random(23)
    try:
        win, dock = make_dock(ui_ctx, qtbot)
        win.resize(900, 560)
        win.show()
        for _ in range(80):
            action = rng.randrange(7)
            if action == 0 and dock.table.rows:
                dock.view.selectRow(rng.randrange(len(dock.table.rows)))
                dock._detail()
            elif action == 1:
                dock.decode.toggle()
            elif action == 2:
                dock.byte_mode.setCurrentIndex(rng.randrange(dock.byte_mode.count()))
            elif action == 3:
                ui_ctx.translator.set_language(rng.choice(["en", "ru"]))
                dock.retranslate()
            elif action == 4:
                ui_ctx.themes.apply(rng.choice(["light", "dark"]))
            elif action == 5:
                dock.search.setText(rng.choice(["", "51", "nope", "e6"]))
            else:
                dock.reset()
            QApplication.processEvents()
        assert not ui_ctx.translator.missing
        win.close()
    finally:
        ui_ctx.translator.set_language(old_lang)
        ui_ctx.themes.apply("light")


def test_exchange_decoding_at_200_percent_scale_in_subprocess() -> None:
    code = r"""
import json, sys, tempfile
from pathlib import Path
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMainWindow
from protobench.app import build
from protobench.application.exchange import Exchange
from protobench.application.themes import contrast_failures
from protobench.domain.receive import BlockValue, Received
from protobench.domain.transport import Frame, Rx
from protobench.presentation.areas.exchange_dock import ExchangeDock
from qt.layout_probe import clipped_widgets

root = Path.cwd()
folder = tempfile.mkdtemp(dir=root / 'build')
app = QApplication.instance() or QApplication([])
ctx = build(app, Path(folder) / 'settings.ini')
log = Exchange('s1')
wire = b'\xe6\x08' + bytes(16)
vals = (
    BlockValue('head', 'head', 'const', 0, 2, b'\xe6\x08', b'\xe6\x08'),
    BlockValue(
        'absorption', 'absorption', 'field', 6, 10, 12.345,
        (12345).to_bytes(4, 'little'), unit='mAU', field=True,
    ),
)
log.post(Rx(20, wire, matched_tx_id=7))
log.post(Frame(
    20, wire, 7, '',
    Received(wire, wire, 20, matches=True, values=vals, command_id='read_param'),
))
win = QMainWindow()
dock = ExchangeDock(ctx)
win.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
dock.bind({'s1': log}, {'s1': 'S'}, 's1')
win.resize(760, 480)
win.show()
app.processEvents()
dock.refresh(True)
for i, r in enumerate(dock.table.rows):
    if r.command_id == 'read_param':
        dock.view.selectRow(i)
        dock._detail()
app.processEvents()
clipped = clipped_widgets(win)
print('REPORT ' + json.dumps({'scale': app.devicePixelRatio(), 'clipped': clipped}))
assert app.devicePixelRatio() == 2.0 and not clipped, clipped
assert contrast_failures(ctx.themes.theme) == []
"""
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        QT_SCALE_FACTOR="2",
        PYTHONPATH=source_pythonpath(ROOT / "tests", ROOT),
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert done.returncode == 0 and "REPORT " in done.stdout, done.stderr[-2000:]
    report_line = next(ln for ln in done.stdout.splitlines() if ln.startswith("REPORT "))
    report = json.loads(report_line.removeprefix("REPORT "))
    assert report == {"scale": 2.0, "clipped": []}


def test_late_decoded_metadata_refreshes_visible_row_cache_and_signal(
    ui_ctx: UiContext, qtbot: QtBot
) -> None:
    log = Exchange("s1")
    w = b"\x51\x00\x2a"
    log.post(Rx(20, w, matched_tx_id=7))
    win, dock = make_dock(ui_ctx, qtbot, log)
    table = dock.table
    idx, r0 = next((i, r) for i, r in enumerate(table.rows) if r.direction == "rx")
    assert table.block_rows(r0) == ()
    emitted: list[object] = []
    table.dataChanged.connect(lambda *args: emitted.append(args))
    vals = (BlockValue("v", "v", "field", 0, 1, 42, b"\x2a", field=True),)
    log.post(Frame(20, w, 7, "", Received(w, w, 20, values=vals, command_id="cmdLate")))
    table.collect([log])
    r1 = table.rows[idx]
    assert r1 is not r0 and r1.command_id == "cmdLate"
    assert table.block_rows(r1) and table.block_rows(r1)[0][2] == "42"
    assert emitted, "dataChanged must be emitted when late decoded metadata lands"
    assert "cmdLate" in table.cell(r1, 5)

    # Cache keys never collide across different Exchange instances sharing session/seq.
    other = Exchange("s1")
    other.post(Rx(20, w, matched_tx_id=7))
    other.post(Frame(20, w, 7, "", Received(w, w, 20, values=(), command_id="otherCmd")))
    other_row = next(r for r in other.since(0).records if r.direction == "rx")
    assert table.block_rows(r1) != table.block_rows(other_row) or table.block_rows(other_row) == ()
    win.close()
