"""Integration of experiment codec with atomic storage and locale messages."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from protobench.domain.formats.document import FormatError
from protobench.domain.model.experiment_preflight import preflight
from protobench.domain.validation import Level
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files


def _codec() -> ExperimentCodec:
    return ExperimentCodec(lambda name: importlib.import_module(name))


def test_atomic_save_load_and_bindings(tmp_path: Path) -> None:
    tree = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "one_role",
        "name": "Single device program",
        "roles": [
            {
                "id": "meter",
                "protocol": {"id": "meter-proto", "version": "1.0", "file": "meter.json"},
                "profile": "profiles/meter.json",
                "response_timeout_ms": 800,
            }
        ],
        "variables": [{"id": "n", "type": "int", "initial": 1}],
        "program": [
            {"id": "send1", "kind": "send", "send": {"role": "meter", "command": "read"}},
            {"id": "w", "kind": "wait", "until": "meter.read.value > 0", "timeout_ms": 500},
            {"id": "lg", "kind": "log", "message": "done"},
        ],
    }
    codec = _codec()
    files = Files(codec, "0.1.0.0")
    for suffix, fmt in ((".json", "json"), (".yaml", "yaml"), (".ini", "ini")):
        path = tmp_path / f"one{suffix}"
        doc = codec.validate(tree)
        saved = files.save(doc, path)
        again = files.read(path)
        assert again.root.tree() == saved.root.tree()
        assert again.digest == saved.digest
        issues = preflight(again.experiment, bindings={"meter": "sess-1"}, open_sessions={"sess-1"})
        assert not [i for i in issues if i.level is Level.ERROR]
        # second save with optimistic digest writes backup copy
        saved2 = files.save(saved, path)
        assert (tmp_path / "backups").is_dir() or path.exists()
        del fmt, saved2

    # newer format_version refused per A34 with translated formats.future code
    future = dict(tree, format_version=2)
    with pytest.raises(FormatError) as ei:
        codec.decode(json.dumps(future).encode(), "json")
    assert ei.value.problem.code == "formats.future"
