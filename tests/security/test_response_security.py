"""Security checks for W23 response parsers, regex matchers, imports and text display."""

from functools import partial
import json
from pathlib import Path
import shutil
import time
from typing import Any
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
import pytest

from protobench import lazy
from protobench.domain.model.layout import Field, Repeat
from protobench.domain.model.protocol import Command, Match, Protocol, Receive, Settings
from protobench.domain.model.types import Invalid
from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.infrastructure.formats import Codec, FormatError
from protobench.infrastructure.receive_regex import compile_pattern
from protobench_ui.presentation.areas.records import _value_text

yaml = lazy.load("yaml")

pytestmark = pytest.mark.security

CODEC = Codec(lazy.load)
COMP = partial(compile_pattern, load=lazy.load)


def test_redos_regex_match_bounded_on_cpu_and_wall_clock() -> None:
    plan = ResponsePlan(
        settings=Settings(receive=Receive("terminator", terminator=b"\n")),
        command_code=b"\x51",
        blocks=(Field("body", "bytes", size="rest"),),
        match=Match("regex", pattern=r"(a+)+$", timeout_ms=25),
        compiler=COMP,
    )
    framer = plan.create_framer()
    hostile = b"a" * 100_000 + b"!"
    start = time.monotonic()
    out = framer.feed(hostile + b"\n", 0)
    elapsed = time.monotonic() - start
    assert elapsed < 2.0
    assert len(out) == 1 and not out[0].matches and not framer.stopped
    clean = framer.feed(b"aa\n", time.monotonic_ns())
    assert len(clean) >= 1 and clean[-1].matches


@pytest.mark.parametrize(
    "snippet",
    [
        '"scale": NaN',
        '"scale": Infinity',
        '"scale": -Infinity',
        '"scale": 1e400',
        '"scale": 999999999999999999999999999999999999999999999',
    ],
)
def test_nonfinite_or_huge_scale_in_json_never_parses(
    snippet: str, catalogues: dict[str, Any]
) -> None:
    raw = (
        '{"format":"protobench.protocol","format_version":1,"app":{"version":"1.0.0.0"},'
        '"protocol":{"id":"p","name":"p"},'
        '"defaults":{"layout":{"blocks":[]}},'
        '"commands":[{"id":"A","name":"A","code":"01","response":{"match":{"mode":"next"},'
        '"layout":{"blocks":[{"id":"x","kind":"field","type":"u8",' + snippet + "}]}}}]}"
    ).encode()
    with pytest.raises(FormatError) as caught:
        CODEC.decode(raw, "json")
    assert caught.value.problem.code in catalogues["en"].messages
    assert caught.value.problem.code in catalogues["ru"].messages


def _repeat_tree(count_expr: str) -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": "p", "name": "p"},
        "defaults": {"layout": {"blocks": []}},
        "commands": [
            {
                "id": "A",
                "name": "A",
                "code": "01",
                "response": {
                    "match": {"mode": "next"},
                    "layout": {
                        "blocks": [
                            {"id": "n", "kind": "field", "type": "u8"},
                            {
                                "id": "r",
                                "kind": "repeat",
                                "count_expr": count_expr,
                                "blocks": [{"id": "x", "kind": "field", "type": "u8"}],
                            },
                        ]
                    },
                },
            }
        ],
    }


def test_script_expressions_never_execute_code_in_any_format(catalogues: dict[str, Any]) -> None:
    scratch = Path("build/security-scratch") / uuid4().hex
    scratch.mkdir(parents=True)
    marker = scratch / "pwned"
    try:
        payloads = [
            f"__import__('os').system('touch {marker}')",
            f"open('{marker}', 'w').write('1')",
            "().__class__.__mro__[1].__subclasses__()",
        ]
        for expr in payloads:
            raw_json = json.dumps(_repeat_tree(expr)).encode()
            raw_yaml = yaml.safe_dump(_repeat_tree(expr)).encode()
            valid_doc = CODEC.validate(_repeat_tree("1"))
            ini_base = CODEC.encode(valid_doc, "ini").decode()
            assert 'count_expr = "1"' in ini_base
            raw_ini = ini_base.replace(
                'count_expr = "1"', "count_expr = " + json.dumps(expr), 1
            ).encode()
            for fmt, raw in (("json", raw_json), ("yaml", raw_yaml), ("ini", raw_ini)):
                with pytest.raises(FormatError) as caught:
                    CODEC.decode(raw, fmt)
                assert caught.value.problem.code in catalogues["en"].messages
                assert caught.value.problem.code in catalogues["ru"].messages
            assert not marker.exists()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def test_deep_nesting_and_literal_repeat_refused_at_import() -> None:
    with pytest.raises(FormatError):
        CODEC.validate(_repeat_tree("70000"))

    deep: dict[str, Any] = {"id": "v", "kind": "field", "type": "u8"}
    for i in range(12):
        deep = {"id": f"r{i}", "kind": "repeat", "count_expr": "1", "blocks": [deep]}
    tree = _repeat_tree("1")
    tree["commands"][0]["response"]["layout"]["blocks"] = [deep]
    with pytest.raises(FormatError) as caught:
        CODEC.validate(tree)
    assert caught.value.problem.code


def test_runtime_repeat_overflow_returns_problem_without_allocating() -> None:
    cmd = Command(
        "A",
        b"\x01",
        response=(
            Field("n", "u8"),
            Repeat("r", count_expr="n * 100", blocks=(Field("x", "u8"),)),
        ),
        match=Match("next"),
    )
    proto = Protocol((), (cmd,), Settings(receive=Receive("none")))
    plan = ResponsePlan.for_command(resolve(proto, "A"))
    framer = plan.create_framer(datagram=True)
    start = time.monotonic()
    frames = framer.feed(b"\xff", 0, complete=True)
    assert time.monotonic() - start < 0.5
    assert len(frames) == 1 and frames[0].problem is not None and not frames[0].matches
    assert framer.errors == 1 and len(frames[0].values) == 0
    with pytest.raises(Invalid):
        plan.decode(b"\xff")


def test_exchange_detail_is_plain_text_and_newlines_escaped(ui_ctx: Any, qtbot: Any) -> None:
    from protobench.application.exchange import Exchange
    from protobench.domain.receive import BlockValue
    from protobench.domain.transport import Frame, Rx
    from protobench.domain.receive import Received
    from protobench.presentation.areas.exchange_dock import ExchangeDock

    app = QApplication.instance()
    assert app is not None
    exchange = Exchange("sec")
    received = Received(
        wire=b"<b>EVIL</b>",
        logical=b"<b>EVIL</b>",
        t_ns=1,
        values=(
            BlockValue(
                "evil",
                "evil",
                "field",
                0,
                4,
                "<b>hi</b>\nnext =1",
                b"<b>E",
                unit="x",
                field=True,
            ),
        ),
        command_id="cmd",
    )
    exchange.post(Rx(1, b"<b>EVIL</b>"))
    exchange.post(Frame(1, b"<b>EVIL</b>", None, "", received))

    dock = ExchangeDock(ui_ctx)
    qtbot.addWidget(dock)
    dock.table.collect([exchange], reset=True)
    assert len(dock.table.rows) == 1
    row = dock.table.rows[0]
    assert _value_text("a\nb") == "a\\nb"
    assert "\nnext" not in _value_text("<b>hi</b>\nnext =1")
    detail = dock.table.detail(row)
    assert "<b>hi</b>" in detail
    dock.detail_hint.setText(detail)
    assert dock.detail_hint.textFormat() == Qt.TextFormat.PlainText
    assert dock.detail_hint.text() == detail
    tooltip = dock.table.data(dock.table.index(0, 5), Qt.ItemDataRole.ToolTipRole)
    assert isinstance(tooltip, str) and "&lt;b&gt;" in tooltip


def test_w23_sources_have_no_hub_paths() -> None:
    root = Path(__file__).resolve().parents[2]
    needle = "." + "hub/"
    paths = [
        "src/protobench/domain/receive/fields.py",
        "src/protobench/domain/receive/matcher.py",
        "src/protobench/domain/receive/response.py",
        "src/protobench/domain/receive/framer.py",
        "src/protobench/domain/model/layout.py",
        "src/protobench/domain/model/protocol.py",
        "packages/frames/src/protobench_frames/receive/fields.py",
        "packages/frames/src/protobench_frames/receive/matcher.py",
        "packages/frames/src/protobench_frames/receive/response.py",
        "packages/frames/src/protobench_frames/receive/framer.py",
        "packages/frames/src/protobench_frames/model/layout.py",
        "packages/frames/src/protobench_frames/model/protocol.py",
        "tests/lumex_samples.py",
        "tests/unit/test_response_fields.py",
        "tests/unit/test_response_formats.py",
        "tests/integration/test_response_simulator.py",
        "tests/fuzz/test_response_fuzz.py",
        "tests/security/test_response_security.py",
    ]
    for rel in paths:
        text = (root / rel).read_text(encoding="utf-8")
        assert needle not in text, rel
