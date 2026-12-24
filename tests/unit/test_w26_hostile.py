"""Hostile, truncated and boundary inputs for W26 experiment editor file/edit paths."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest

from protobench.application.experiment_editor import ExperimentEditor
from protobench.domain.formats.document import FormatError
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files


def _codec() -> ExperimentCodec:
    return ExperimentCodec(importlib.import_module)


def _minimal_tree() -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "hostile_test",
        "name": "Hostile input program",
        "roles": [{"id": "meter", "protocol": {"id": "meter_proto"}, "response_timeout_ms": 100}],
        "program": [{"id": "s1", "kind": "send", "send": {"role": "meter", "command": "read"}}],
    }


def test_truncated_and_garbage_files_rejected_cleanly(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    p = tmp_path / "bad.json"
    for payload in (
        b"",
        b"{",
        b'{"format":"protobench.experiment",',
        b"\xff\xfe invalid utf8",
        b"[1,2,3]",
        b'"string root"',
        b'{"format":"protobench.protocol"}',
        b'{"format":"protobench.experiment","format_version":1}',
    ):
        p.write_bytes(payload)
        with pytest.raises(FormatError):
            ExperimentEditor.open_file(p, codec=codec, files=files)
    # Non-existent file path also mapped to FormatError, not raw OSError.
    with pytest.raises(FormatError):
        ExperimentEditor.open_file(tmp_path / "missing.json", codec=codec, files=files)


def test_hostile_step_depth_and_huge_inputs_never_crash_or_write_bad_files(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    # Deeply nested loop tree (40 levels > MAX_DEPTH) -> codec or preflight refuses cleanly.
    node: dict[str, Any] = {
        "id": "deep0",
        "kind": "send",
        "send": {"role": "meter", "command": "read"},
    }
    steps = [node]
    for i in range(40):
        wrapper = {"id": f"deep{i + 1}", "kind": "loop", "count": 1, "steps": steps}
        steps = [wrapper]
    tree = _minimal_tree()
    tree["program"] = steps
    with pytest.raises(FormatError):
        codec.validate(tree)

    # Wrong-type fields from hostile file -> FormatError, never TypeError crash.
    for key, val in (("roles", "not-list"), ("program", None), ("fault_policy", []), ("id", 123)):
        t = _minimal_tree()
        t[key] = val
        with pytest.raises(FormatError):
            codec.validate(t)

    # Editor receives huge title and invalid extension shapes via preserved doc merge.
    t = _minimal_tree()
    t["x-huge"] = {"text": "x" * 5000, "arr": list(range(50))}
    doc = codec.validate(t)
    ed = ExperimentEditor(preserved_doc=doc, codec=codec, files=files)
    assert not ed.update_step("s1", title=12345)
    assert ed.update_step("s1", title="T" * 500)
    # Schema-invalid document id is blocked by save gate (never crashes or writes).
    huge_model = ed.model
    from dataclasses import replace

    bad_model = replace(huge_model, id="bad id with spaces")
    ed.document._replace(bad_model)  # test-only invalid snapshot to exercise save gate
    res = ed.save(tmp_path / "overlong.json")
    assert not res.ok and not (tmp_path / "overlong.json").exists()


def test_merge_with_unknown_extension_types_and_copied_subtrees() -> None:
    codec = _codec()
    t = _minimal_tree()
    t["x-ext"] = {"nested": {"k": [1, {"deep": True}]}}
    t["program"][0]["x-step"] = [1, 2, {"z": 3}]
    doc = codec.validate(t)
    ed = ExperimentEditor(preserved_doc=doc, codec=codec)
    assert ed.set_send_param("s1", "p", "value with spaces & symbols")
    all_ids = [s.id for s in ed.model.all_steps()]
    assert len(all_ids) == len(set(all_ids))
    m1 = ed.merged_tree()
    m2 = ed.merged_tree()
    m1["x-ext"]["nested"]["k"].append("mutated copy")
    assert ed.merged_tree() == m2  # caller mutation of returned tree never corrupts editor


def test_open_conflict_digest_from_different_path_not_sent_as_expected(tmp_path: Path) -> None:
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    t = _minimal_tree()
    src = tmp_path / "src.json"
    files.save(codec.validate(t), src)
    ed = ExperimentEditor.open_file(src, codec=codec, files=files)
    # Save As to a brand-new path must not pass old file's disk_digest as target digest.
    dst = tmp_path / "copy.json"
    assert ed.save(dst).ok and dst.exists()
    # Saving onto an unseen pre-existing file without its digest fails conflict, never clobbers.
    other = tmp_path / "unseen.json"
    other.write_bytes(b'{"existing": true}')
    res = ed.save(other)
    assert not res.ok and other.read_bytes() == b'{"existing": true}'
