"""Trace provenance per build stage and protocol block editor settings keys."""

from __future__ import annotations

from pathlib import Path

from protobench import lazy
from protobench.application.protocol_editor import Draft
from protobench.application.settings.app_keys import (
    PROTOCOL_BLOCK_SCOPE,
    PROTOCOL_BLOCK_SPLIT,
    build_registry,
)
from protobench.application.settings.facade import Settings
from protobench.infrastructure.protocol_editor import EditorFiles
from support import MemoryStore


def _settings(values: dict[str, str] | None = None) -> tuple[Settings, MemoryStore]:
    store = MemoryStore(values)
    registry = build_registry("en", ())
    return Settings(store, registry), store


def test_block_split_and_scope_settings_write_restore_and_fall_back() -> None:
    settings, store = _settings()
    assert settings.get(PROTOCOL_BLOCK_SPLIT) == 62
    assert settings.get(PROTOCOL_BLOCK_SCOPE) == "command"

    settings.set(PROTOCOL_BLOCK_SPLIT, 40)
    settings.set(PROTOCOL_BLOCK_SCOPE, "protocol")
    fresh, _ = _settings(store.values)
    assert fresh.get(PROTOCOL_BLOCK_SPLIT) == 40
    assert fresh.get(PROTOCOL_BLOCK_SCOPE) == "protocol"

    for bad in ("0", "200", "oops", ""):
        broken, _ = _settings({PROTOCOL_BLOCK_SPLIT.name: bad})
        assert broken.get(PROTOCOL_BLOCK_SPLIT) == 62
    for bad in ("variant", "send", "", "1"):
        broken, _ = _settings({PROTOCOL_BLOCK_SCOPE.name: bad})
        assert broken.get(PROTOCOL_BLOCK_SCOPE) == "command"


def test_trace_snapshots_carry_exact_origins_for_insert_remove_and_escape(tmp_path: Path) -> None:
    files = EditorFiles(lazy.load, "0.1.0.0", tmp_path / "library")
    draft = Draft(
        {
            "format": "protobench.protocol",
            "format_version": 1,
            "app": {"version": "0.1.0.0"},
            "protocol": {"id": "trace", "name": "Trace"},
            "defaults": {
                "layout": {
                    "blocks": [
                        {"id": "head", "kind": "const", "bytes": "7E 7D"},
                        {"id": "body", "kind": "field", "type": "u8", "value": 125},
                    ]
                },
                "rules": [
                    {"id": "r1", "op": "set", "stage": "logical", "index": 0, "value": "5B"},
                    {
                        "id": "r2",
                        "op": "insert",
                        "stage": "wire",
                        "index": 1,
                        "bytes": "99",
                    },
                ],
                "escaping": {"enabled": True, "preset": "hdlc"},
            },
            "commands": [{"id": "a", "name": "A", "code": "10"}],
        }
    )
    checked = files.check(draft, "a", None)
    assert checked.command_id == "a"
    assert checked.resolved is not None
    assert checked.frame.issues == ()
    assert checked.frame.wire
    for snapshot in checked.frame.stages:
        assert len(snapshot.data) == len(snapshot.origins)
    wire_origins = next(s for s in checked.frame.stages if s.stage == "wire").origins
    assert wire_origins == checked.frame.origins
    assert any(o.rule == "r2" for o in wire_origins)
    assert wire_origins[0].block == "head"

    empty = files.check(draft, "", None)
    assert empty.command_id == ""
