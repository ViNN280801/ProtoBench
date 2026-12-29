"""Security tests: hostile experiment files refused within open-time limit."""

from __future__ import annotations

import importlib
import json
import time
from pathlib import Path

import pytest
from support import needs_symlinks

from protobench.domain.formats.document import FormatError
from protobench.infrastructure.connection_tree import MAX_BYTES
from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files


def _codec() -> ExperimentCodec:
    return ExperimentCodec(lambda name: importlib.import_module(name))


def _valid() -> dict[str, object]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "sec_exp",
        "name": "Security",
        "roles": [{"id": "r", "protocol": {"id": "p", "file": "protocols/p.json"}}],
        "program": [{"id": "s", "kind": "log", "message": "ok"}],
    }


def _elapsed(fn: object) -> tuple[float, object]:
    start = time.perf_counter()
    try:
        result = fn()  # type: ignore[operator]
    except FormatError as exc:
        return time.perf_counter() - start, exc
    return time.perf_counter() - start, result


@pytest.mark.parametrize(
    "bad_path",
    [
        "../../etc/passwd",
        "..\\..\\windows\\win.ini",
        "/dev/ttyS0",
        "/dev/sda",
        "C:/Windows",
        "/proc/self/mem",
        "x/../../y",
    ],
)
def test_path_traversal_and_device_paths_refused(bad_path: str) -> None:
    tree = _valid()
    tree["roles"][0]["protocol"]["file"] = bad_path  # type: ignore[index]
    data = json.dumps(tree).encode()
    elapsed, outcome = _elapsed(lambda: _codec().decode(data, "json"))
    assert isinstance(outcome, FormatError)
    assert elapsed < 10.0


@pytest.mark.parametrize("bad_id", ["../etc", "a/b", "a b", "A" * 65, "", ".hidden"])
def test_ids_with_path_characters_or_bad_grammar_refused(bad_id: str) -> None:
    tree = _valid()
    tree["roles"][0]["id"] = bad_id  # type: ignore[index]
    elapsed, outcome = _elapsed(lambda: _codec().decode(json.dumps(tree).encode(), "json"))
    assert isinstance(outcome, FormatError)
    assert elapsed < 10.0


def test_huge_file_size_limit_refused_before_parse() -> None:
    blob = b'{"format":"protobench.experiment","pad":"' + b"a" * (MAX_BYTES + 64)
    elapsed, outcome = _elapsed(lambda: _codec().decode(blob, "json"))
    assert isinstance(outcome, FormatError)
    assert outcome.problem.code == "formats.limit"
    assert elapsed < 2.0


def test_deep_nesting_and_depth_bomb_refused() -> None:
    deep = b"[" * 5000 + b"]" * 5000
    elapsed, outcome = _elapsed(lambda: _codec().decode(deep, "json"))
    assert isinstance(outcome, FormatError)
    assert elapsed < 10.0

    tree = _valid()
    inner: dict[str, object] = {"id": "leaf", "kind": "log", "message": "x"}
    for i in range(100):
        inner = {"id": f"d{i}", "kind": "loop", "count": 1, "steps": [inner]}
    tree["program"] = [inner]
    elapsed2, outcome2 = _elapsed(lambda: _codec().decode(json.dumps(tree).encode(), "json"))
    assert isinstance(outcome2, FormatError)
    assert elapsed2 < 10.0


def test_yaml_alias_bomb_and_tags_refused() -> None:
    bomb = (
        'format: "protobench.experiment"\n'
        "format_version: 1\n"
        'app: {version: "0.1.0.0"}\n'
        "id: a\n"
        'name: &n ["x", "y"]\n'
        "roles:\n"
        + "".join(f"  - {{id: r{i}, protocol: {{id: p}}, title: *n}}\n" for i in range(32))
        + "program: []\n"
    )
    elapsed, outcome = _elapsed(lambda: _codec().decode(bomb.encode(), "yaml"))
    assert isinstance(outcome, FormatError)
    assert elapsed < 2.0


def test_duplicate_json_keys_and_ini_sections_refused() -> None:
    dup_json = b'{"format":"protobench.experiment","format":"protobench.experiment"}'
    elapsed, outcome = _elapsed(lambda: _codec().decode(dup_json, "json"))
    assert isinstance(outcome, FormatError) and elapsed < 2.0

    ini = (
        b'[file]\nformat = "protobench.experiment"\nformat_version = 1\n'
        b'id = "x"\nname = "x"\n[file]\nname = "dup"\n'
    )
    elapsed2, outcome2 = _elapsed(lambda: _codec().decode(ini, "ini"))
    assert isinstance(outcome2, FormatError) and elapsed2 < 2.0


def test_mis_kinded_and_hundred_thousand_step_cap() -> None:
    # 10^6 steps in compact form would exceed reader node/size caps or 10000-step cap.
    steps = [{"id": f"s{i}", "kind": "log", "message": ""} for i in range(20000)]
    tree = _valid()
    tree["program"] = steps
    payload = json.dumps(tree).encode()
    assert len(payload) < MAX_BYTES
    elapsed, outcome = _elapsed(lambda: _codec().decode(payload, "json"))
    assert isinstance(outcome, FormatError)
    assert outcome.problem.code == "experiment.limit"
    assert elapsed < 10.0

    # INI sibling sections with gaps / invalid list paths
    bad_ini = (
        b'[file]\nformat = "protobench.experiment"\nformat_version = 1\n'
        b'app.version = "0.1.0.0"\nid = "a"\nname = "n"\n'
        b'[roles..bad]\nprotocol.id = "p"\n'
    )
    elapsed2, outcome2 = _elapsed(lambda: _codec().decode(bad_ini, "ini"))
    assert isinstance(outcome2, FormatError) and elapsed2 < 5.0


def test_atomic_files_storage_roundtrip_and_wrong_kind(tmp_path: Path) -> None:
    files = Files(_codec(), "0.1.0.0")
    doc = _codec().validate(_valid())
    target = tmp_path / "exp.json"
    saved = files.save(doc, target)
    loaded = files.read(target)
    assert loaded.root.tree() == saved.root.tree()

    wrong = tmp_path / "wrong.json"
    wrong.write_bytes(b'{"format":"protobench.protocol"}')
    with pytest.raises(FormatError):
        files.read(wrong)


@needs_symlinks
def test_atomic_files_storage_refuses_symlink(tmp_path: Path) -> None:
    files = Files(_codec(), "0.1.0.0")
    saved = files.save(_codec().validate(_valid()), tmp_path / "exp.json")
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"unchanged")
    link = tmp_path / "link.json"
    link.symlink_to(outside)
    with pytest.raises(FormatError):
        files.save(saved, link)
    assert outside.read_bytes() == b"unchanged"
