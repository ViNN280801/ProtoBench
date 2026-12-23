"""Scenario S8 end to end: layout edits, simulator send equality and format round trips."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

from protobench import lazy
from protobench.application.edits import Document, EditCommand
from protobench.application.frame_blocks import (
    insert_block,
    context_for,
    effective_slots,
    move_block,
    set_byte_rule,
    split_block,
    to_raw_block,
)
from protobench.application.protocol_editor import Draft, Row
from protobench.application.transport.delivery import SessionDelivery
from protobench.domain.formats.descriptors import CHOICES, RECORDS
from protobench.domain.formats.project import Projection
from protobench.domain.frame.builder import build
from protobench.domain.network import TcpSettings
from protobench.domain.resolve.resolver import resolve
from protobench.domain.simulator import Echo
from protobench.domain.transport import (
    ChannelState,
    SendRequest,
    StateChanged,
    TransactionDone,
    TxStatus,
)
from protobench.infrastructure.protocol_editor import EditorFiles
from protobench.infrastructure.simulator_net import tcp_server
from protobench.infrastructure.transports.clock import PerfCounterClock
from protobench.infrastructure.transports.tcp.backend import TcpClientBackend
from protobench.infrastructure.transports.worker import ChannelWorker
from protobench.presentation.viewmodels.frame_blocks import build_canvas_view

pytestmark = pytest.mark.integration


class _RecordingEcho(Echo):
    def __init__(self) -> None:
        super().__init__()
        self.stream = bytearray()

    def consume(self, data: bytes, now_ns: int, ready_ns: int = 0) -> None:
        self.stream.extend(data)
        super().consume(data, now_ns, ready_ns)


def _fixture_tree() -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": "s8", "name": "S8 protocol"},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "pre", "kind": "const", "bytes": "02"},
                    {
                        "id": "crc",
                        "kind": "checksum",
                        "algorithm": "XOR",
                        "range": {"from": "code", "to": "code"},
                    },
                    {"id": "code", "kind": "code"},
                    {
                        "id": "word",
                        "kind": "field",
                        "type": "u16",
                        "value": 4660,
                        "x-field": "keep",
                    },
                    {"id": "data", "kind": "payload"},
                    {"id": "tail", "kind": "const", "bytes": "03"},
                ]
            }
        },
        "commands": [
            {
                "id": "cmd_a",
                "name": "Command A",
                "code": "10",
                "payload": [{"id": "a_data", "kind": "field", "type": "u8", "value": 4}],
            },
            {
                "id": "cmd_b",
                "name": "Command B",
                "code": "11",
                "payload": [{"id": "b_data", "kind": "field", "type": "u8", "value": 5}],
            },
        ],
    }


def _clean_known(tree: dict[str, Any]) -> dict[str, Any]:
    block_fields = {m.name for name in CHOICES["Block"][1].values() for m in RECORDS[name].fields}

    def clean(node: Any) -> Any:
        if isinstance(node, dict):
            pairs = (
                node.items()
                if "kind" not in node
                else ((k, v) for k, v in node.items() if k in block_fields)
            )
            return {k: clean(v) for k, v in pairs}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    result: dict[str, Any] = clean(tree)
    return result


def _send_and_record(wire_frames: list[bytes]) -> bytes:
    device = _RecordingEcho()
    delivery = SessionDelivery(lambda _: None)
    with tcp_server(device) as server:

        def client() -> TcpClientBackend:
            return TcpClientBackend(TcpSettings(port=server.port), platform=sys.platform)

        worker = ChannelWorker(client, delivery, PerfCounterClock())
        worker.start()
        try:
            deadline = time.monotonic() + 4.0
            opened = False
            next_tx = 0
            done_ids: set[int] = set()
            while time.monotonic() < deadline:
                for event in delivery.drain_control():
                    if isinstance(event, StateChanged) and event.state is ChannelState.OPEN:
                        opened = True
                    if isinstance(event, TransactionDone):
                        assert event.status is TxStatus.SENT, event.status
                        done_ids.add(event.tx_id)
                if opened and next_tx < len(wire_frames):
                    worker.submit(SendRequest(next_tx + 1, wire_frames[next_tx]))
                    next_tx += 1
                server.poll(0.005)
                if next_tx == len(wire_frames) and done_ids == set(range(1, len(wire_frames) + 1)):
                    break
                time.sleep(0.005)
            assert done_ids == set(range(1, len(wire_frames) + 1)), (next_tx, done_ids)
        finally:
            worker.close()
            assert worker.join(2.0)
    return bytes(device.stream)


def test_s8_engine_blocks_hex_sent_bytes_undo_and_all_formats(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    draft = Draft(_fixture_tree())
    document: Document[Draft] = Document(draft)
    ctx_b = context_for(draft, Row("commands", "cmd_b"))
    commands: list[EditCommand[Draft]] = []
    expected_drafts = [draft]
    expected_wires = [files.check(draft, "cmd_b", None).frame.wire]

    def commit(updated: Draft | None) -> None:
        assert updated is not None
        cmd = EditCommand(document, updated, "editor.block_edit")
        cmd.redo()
        commands.append(cmd)
        expected_drafts.append(updated)
        expected_wires.append(files.check(updated, "cmd_b", None).frame.wire)

    # 1. Drag checksum block after the payload in command B's override context.
    commit(move_block(draft, ctx_b, "crc", "tail"))
    # 2-3. Convert typed 2-byte field to raw, then split it in two.
    commit(to_raw_block(document.snapshot, ctx_b, "word", bytes.fromhex("12 34")))
    commit(split_block(document.snapshot, ctx_b, "word", 1))
    # 4. Byte 0 = 0x5B for command B only.
    commit(set_byte_rule(document.snapshot, ctx_b, 0, 0x5B, stage="wire"))

    final = document.snapshot
    b_checked = files.check(final, "cmd_b", None)
    a_checked = files.check(final, "cmd_a", None)
    assert b_checked.frame.issues == () and a_checked.frame.issues == ()
    assert b_checked.frame.wire[0] == 0x5B and a_checked.frame.wire[0] == 0x02

    # Base layout is unchanged; command A keeps inherited order.
    assert (
        effective_slots(draft.tree(), context_for(draft, Row(), "protocol")).slots[0]["id"] == "pre"
    )
    b_slots = effective_slots(final.tree(), ctx_b).slots
    assert [b["id"] for b in b_slots].index("crc") > [b["id"] for b in b_slots].index("data")

    proto = Projection().project(_clean_known(final.tree()))
    sent_b_build = build(resolve(proto, "cmd_b"), trace=True)
    sent_a_build = build(resolve(proto, "cmd_a"), trace=True)
    assert sent_b_build.wire == b_checked.frame.wire
    assert sent_a_build.wire == a_checked.frame.wire

    view_b = build_canvas_view(final.tree(), ctx_b, b_checked, 3)
    assert view_b.concatenated_wire() == b_checked.frame.wire
    assert view_b.hex_text == b_checked.frame.wire.hex(" ").upper()

    # Real channel worker and simulator device receive the exact sent bytes.
    received = _send_and_record([sent_b_build.wire, sent_a_build.wire])
    assert received == b_checked.frame.wire + a_checked.frame.wire

    # Step-by-step undo restores every intermediate snapshot and wire, then redo restores final.
    for pos in range(3, -1, -1):
        commands[pos].undo()
        assert document.snapshot.tree() == expected_drafts[pos].tree()
    assert files.check(document.snapshot, "cmd_b", None).frame.wire == expected_wires[0]
    for pos in range(4):
        commands[pos].redo()
        assert document.snapshot.tree() == expected_drafts[pos + 1].tree()
    assert document.snapshot is final or document.snapshot.tree() == final.tree()

    # Save and reload in JSON, YAML and INI; lossless cross-format chain.
    trees: list[dict[str, Any]] = []
    paths = [tmp_path / "s8.json", tmp_path / "s8.yaml", tmp_path / "s8.ini"]
    files.save(final, paths[0], None)
    current = final
    for path in paths:
        if path.suffix != ".json":
            files.save(current, path, None)
        stored = files.read(path)
        assert stored.draft.record(Row())["app"] == {"version": "0.1.0.0"}
        trees.append(stored.draft.record(Row()))
        current = stored.draft
    for saved_tree in trees:
        assert saved_tree == final.record(Row())
    assert trees[0] == trees[1] == trees[2]


def test_protocol_and_group_scope_edits_save_round_trip(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "lib")
    tree = _fixture_tree()
    tree["groups"] = [{"id": "g", "name": "G"}]
    tree["commands"][0]["group"] = "g"
    tree["commands"][1]["group"] = "g"
    draft = Draft(tree)

    pctx = context_for(draft, Row(), "protocol")
    pmoved = move_block(draft, pctx, "crc", "tail")
    assert pmoved is not None
    assert [b["id"] for b in pmoved.tree()["defaults"]["layout"]["blocks"]][-2] == "crc"
    assert (
        "overrides" not in pmoved.record(Row("commands", "cmd_b"))
        or "layout" not in pmoved.record(Row("commands", "cmd_b"))["overrides"]
    )

    gctx = context_for(draft, Row("groups", "g"))
    gadded_draft, gid = insert_block(draft, gctx, "const", after_key="pre", block_id="g_extra")
    assert gid == "g_extra"
    assert (
        gadded_draft.record(Row("groups", "g"))["overrides"]["layout"][-1]["block"]["id"]
        == "g_extra"
    )

    path = tmp_path / "round.ini"
    files.save(pmoved, path, None)
    loaded = files.read(path).draft
    assert loaded.record(Row()) == pmoved.record(Row())
