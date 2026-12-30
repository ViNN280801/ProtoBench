"""Unit tests for the pure early YAML step-limit pre-check and file caller."""

from __future__ import annotations

import ast
import importlib
import json
import os
import random
import time
from pathlib import Path
from typing import Any

import pytest

from protobench_ui.application import experiment_open_index
from protobench.application.experiment_open_index import (
    MAX_JSON_BYTES,
    json_step_limit_issue,
    yaml_step_limit_issue,
)
from protobench.domain.formats.descriptors import EXPERIMENT_KIND
from protobench.domain.formats.document import Decoder
from protobench.domain.model.experiment_preflight import MAX_STEPS
from protobench.infrastructure.formats import Document, ExperimentCodec
from protobench.infrastructure.formats.readers import Budget
from protobench_ui.presentation.areas.programs import _early_step_limit_issue

_ATTACK_HEADER = (
    "format: protobench.experiment\n"
    "format_version: 1\n"
    "app:\n"
    "  version: 0.1.0.0\n"
    "id: a3_yaml_unit\n"
    "name: YAML precheck unit\n"
    "roles:\n"
    "- id: r\n"
    "  protocol:\n"
    "    id: pr\n"
    "  response_timeout_ms: 500\n"
    "series: []\n"
    "variables: []\n"
    "program:\n"
)


def _attacker_bytes(n: int, item_indent: str = "") -> bytes:
    body = "".join(
        f"{item_indent}- id: w{i}\n{item_indent}  kind: wait\n{item_indent}  duration_ms: 1\n"
        for i in range(n)
    )
    return (_ATTACK_HEADER + body).encode("utf-8")


def _official_tree(n: int) -> dict[str, Any]:
    return {
        "format": EXPERIMENT_KIND,
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "unit_yaml",
        "name": "unit yaml",
        "roles": [{"id": "r1", "protocol": {"id": "p1"}}],
        "variables": [],
        "series": [],
        "program": [{"id": f"w{i}", "kind": "wait", "duration_ms": 1} for i in range(n)],
    }


def _official_emit(tree: dict[str, Any]) -> bytes:
    codec = ExperimentCodec(importlib.import_module)
    budget = Budget.start()
    root = Decoder(budget.check_time).record(tree, "Experiment")
    document = Document(root=root, issues=(), _projection=None, disk_digest=None)
    return codec.encode(document, "yaml")


def _assert_over_limit(data: bytes, count: int, budget_ms: float = 100.0) -> None:
    t0 = time.perf_counter()
    found = yaml_step_limit_issue(data)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert found is not None
    assert found.code == "experiment.limit"
    assert found.path == "program"
    assert found.arguments() == {
        "count": str(count),
        "maximum": str(MAX_STEPS),
        "name": "steps",
    }
    assert elapsed_ms < budget_ms, f"yaml precheck took {elapsed_ms:.2f} ms"


@pytest.mark.parametrize("count", [MAX_STEPS + 1, 11_000, 24_000, 40_000])
def test_simple_over_limit_yaml_returns_issue_fast(count: int) -> None:
    _assert_over_limit(_attacker_bytes(count), count)


@pytest.mark.parametrize("count", [0, 1, 100, MAX_STEPS - 1, MAX_STEPS])
def test_under_limit_simple_yaml_returns_none(count: int) -> None:
    assert yaml_step_limit_issue(_attacker_bytes(count)) is None


@pytest.mark.parametrize("count", [MAX_STEPS + 1, 24_000])
def test_official_emitter_over_limit_yaml(count: int) -> None:
    raw = _official_emit(_official_tree(count))
    assert raw.startswith(b"format: protobench.experiment\n")
    _assert_over_limit(raw, count)


@pytest.mark.parametrize("count", [10, MAX_STEPS])
def test_official_emitter_under_limit_yaml(count: int) -> None:
    assert yaml_step_limit_issue(_official_emit(_official_tree(count))) is None


def test_official_codec_roundtrip_and_emitter_over_limit() -> None:
    codec = ExperimentCodec(importlib.import_module)
    tree = _official_tree(4)
    tree["program"] = [
        {
            "id": "lp",
            "kind": "loop",
            "count": 3,
            "steps": [
                {"id": "a", "kind": "log", "message": "a"},
                {
                    "id": "if1",
                    "kind": "if",
                    "when": "1",
                    "then": [{"id": "b", "kind": "log", "message": "b"}],
                    "else": [{"id": "c", "kind": "log", "message": "c"}],
                },
            ],
        },
        {
            "id": "par",
            "kind": "parallel",
            "timeout_ms": 1000,
            "branches": [
                {"id": "r1", "steps": [{"id": "p1", "kind": "log", "message": "p1"}]},
                {"id": "r2", "steps": [{"id": "p2", "kind": "log", "message": "p2"}]},
            ],
        },
    ]
    tree["roles"][0]["cleanup"] = {
        "deadline_ms": 1000,
        "steps": [{"id": "cl", "kind": "log", "message": "cl"}],
    }
    doc = codec.decode(json.dumps(tree).encode("utf-8"), "json")
    encoded = codec.encode(doc, "yaml")
    assert yaml_step_limit_issue(encoded) is None
    back = codec.decode(encoded, "yaml")
    assert yaml_step_limit_issue(codec.encode(back, "yaml")) is None


def test_indented_program_items_ignore_deeper_items() -> None:
    small = _attacker_bytes(50, "  ")
    assert yaml_step_limit_issue(small) is None
    # 50 direct items each with nested steps whose dashes sit at deeper indent.
    parts = ["program:\n"]
    for i in range(50):
        parts.append(f"  - id: l{i}\n    kind: loop\n    count: 1\n    steps:\n")
        for j in range(300):
            parts.append(f"    - id: s{i}_{j}\n      kind: log\n      message: m\n")
    nested = "".join(parts).encode("utf-8")
    assert len(nested) > 700_000
    t0 = time.perf_counter()
    assert yaml_step_limit_issue(nested) is None
    assert (time.perf_counter() - t0) * 1000.0 < 100.0

    _assert_over_limit(_attacker_bytes(MAX_STEPS + 1, "  "), MAX_STEPS + 1)


def test_roles_series_cleanup_and_cleanup_steps_not_miscounted() -> None:
    many_roles = "roles:\n" + "".join(
        f"- id: r{i}\n  protocol:\n    id: p\n" for i in range(15_000)
    )
    many_series = "series:\n" + "".join(f"- id: se{i}\n" for i in range(15_000))
    cleanup = "cleanup:\n  steps:\n" + "".join(
        f"  - id: c{i}\n    kind: log\n" for i in range(15_000)
    )
    roles_cleanup = "roles:\n- id: r\n  cleanup:\n  steps:\n" + "".join(
        f"  - id: rc{i}\n    kind: log\n" for i in range(15_000)
    )
    program_five = "program:\n" + "".join(
        f"- id: w{i}\n  kind: wait\n  duration_ms: 1\n" for i in range(5)
    )
    raw = (many_roles + program_five + many_series + cleanup + roles_cleanup).encode("utf-8")
    assert yaml_step_limit_issue(raw) is None

    body_len = len(_ATTACK_HEADER.encode()) - len(b"program:\n")
    over = many_roles + _attacker_bytes(MAX_STEPS + 7)[body_len:].decode()
    over_raw = (over + many_series + cleanup).encode("utf-8")
    _assert_over_limit(over_raw, MAX_STEPS + 7)


def test_program_followed_by_root_keys_stops_counting() -> None:
    items = "".join(f"- id: s{i}\n  kind: log\n  message: m\n" for i in range(120))
    text = f"program:\n{items}series:\n" + "".join(f"- id: x{i}\n" for i in range(200))
    text += "next_key:\n  program:\n" + "".join(f"  - id: n{i}\n" for i in range(200))
    assert yaml_step_limit_issue(text.encode()) is None

    over_items = "".join(f"- id: s{i}\n  kind: log\n  message: m\n" for i in range(MAX_STEPS + 3))
    over_text = f"program:\n{over_items}series:\n- id: a\n- id: b\ncleanup:\n  steps:\n  - id: c\n"
    _assert_over_limit(over_text.encode(), MAX_STEPS + 3)


def test_nested_only_over_limit_falls_through() -> None:
    # One direct top-level loop item with > MAX_STEPS nested steps: N_items == 1.
    children = "".join(
        f"  - id: n{i}\n    kind: log\n    message: m\n" for i in range(MAX_STEPS + 500)
    )
    raw = f"program:\n- id: loop0\n  kind: loop\n  count: 1\n  steps:\n{children}".encode()
    assert yaml_step_limit_issue(raw) is None


def test_flow_program_values_fall_back() -> None:
    flow_items = ",".join(f"{{id: s{i}, kind: log}}" for i in range(20_000))
    assert yaml_step_limit_issue(f"program: [{flow_items}]\n".encode()) is None
    assert yaml_step_limit_issue(b"program: []\n") is None
    assert yaml_step_limit_issue(b"program: [\n  {id: s1}, {id: s2}\n]\n") is None


def test_comments_blank_lines_crlf_and_bare_dash() -> None:
    body = []
    for i in range(MAX_STEPS + 11):
        if i % 500 == 0:
            body.append("# root-level comment inside sequence\n\n")
        body.append(f"- id: w{i} # trailing\n  kind: wait\n  duration_ms: 1\n\n")
    raw = ("program: # header comment\n" + "".join(body)).encode()
    _assert_over_limit(raw, MAX_STEPS + 11)

    crlf = (
        (_ATTACK_HEADER + "".join(f"- id: c{i}\n  kind: wait\n" for i in range(MAX_STEPS + 5)))
        .replace("\n", "\r\n")
        .encode()
    )
    _assert_over_limit(crlf, MAX_STEPS + 5)

    bare = (
        "program:\n" + "".join(f"-\n  id: b{i}\n  kind: wait\n" for i in range(MAX_STEPS + 2))
    ).encode()
    _assert_over_limit(bare, MAX_STEPS + 2)


@pytest.mark.parametrize(
    "prefix",
    [
        "- scalar_value\n",
        "- {id: x}\n",
        "- &anchor id: x\n",
        "- *alias\n",
        "- !tag id: x\n",
        "- [1, 2]\n",
    ],
)
def test_non_mapping_or_tagged_item_start_falls_back(prefix: str) -> None:
    body = prefix * (MAX_STEPS + 50)
    assert yaml_step_limit_issue(f"program:\n{body}".encode()) is None


def test_indented_root_or_nested_program_key_not_matched() -> None:
    nested = "outer:\n  program:\n" + "".join(f"  - id: x{i}\n" for i in range(MAX_STEPS + 100))
    assert yaml_step_limit_issue(nested.encode()) is None
    indented_root = "  program:\n" + "".join(f"  - id: x{i}\n" for i in range(MAX_STEPS + 100))
    assert yaml_step_limit_issue(indented_root.encode()) is None
    similar = "other_program:\n" + "".join(f"- id: x{i}\n" for i in range(MAX_STEPS + 100))
    assert yaml_step_limit_issue(similar.encode()) is None


def test_non_utf8_binary_garbage_and_oversized_never_raise() -> None:
    rng = random.Random(20261226)
    samples = [
        b"",
        b"\xff\xfe\xfd",
        b"\xef\xbb\xbfprogram:\n",
        b"program:\n- id: \xff\xfe\n" * 20_000,
        b"program:\n" + b"\x00\xff\x80-" * 100_000,
        b"\x00" * 100_000,
        b"\r\n\t-\r\n: -\t\n\xff",
        *(rng.randbytes(rng.randint(0, 32_768)) for _ in range(200)),
    ]
    for raw in samples:
        found = yaml_step_limit_issue(raw)
        assert found is None or found.code == "experiment.limit"
    oversized = b"x" * (MAX_JSON_BYTES + 1)
    assert yaml_step_limit_issue(oversized) is None


def test_early_step_limit_issue_handles_yaml_yml_and_json(
    tmp_path: Path,
) -> None:
    for suffix in (".yaml", ".yml", ".YAML"):
        path = tmp_path / f"over{suffix}"
        path.write_bytes(_attacker_bytes(MAX_STEPS + 1))
        found = _early_step_limit_issue(path)
        assert found is not None and found.code == "experiment.limit"

    small = tmp_path / "small.yaml"
    small.write_bytes(_attacker_bytes(10))
    assert _early_step_limit_issue(small) is None

    directory = tmp_path / "dir.yaml"
    directory.mkdir()
    assert _early_step_limit_issue(directory) is None
    assert _early_step_limit_issue(tmp_path / "missing.yaml") is None

    oversized = tmp_path / "oversized.yaml"
    with oversized.open("wb") as handle:
        handle.truncate(MAX_JSON_BYTES + 1)
    assert _early_step_limit_issue(oversized) is None

    wrong_ext = tmp_path / "over.txt"
    wrong_ext.write_bytes(_attacker_bytes(MAX_STEPS + 5))
    assert _early_step_limit_issue(wrong_ext) is None

    jtree = _official_tree(MAX_STEPS + 2)
    jpath = tmp_path / "over.json"
    jpath.write_text(json.dumps(jtree), encoding="utf-8")
    jfound = _early_step_limit_issue(jpath)
    assert jfound is not None and jfound.code == "experiment.limit"
    assert jfound == json_step_limit_issue(jpath.read_bytes())


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_early_step_limit_issue_does_not_block_on_fifo(tmp_path: Path) -> None:
    fifo = tmp_path / "pipe.yaml"
    mkfifo = getattr(os, "mkfifo", None)
    assert mkfifo is not None
    mkfifo(fifo)
    t0 = time.perf_counter()
    assert _early_step_limit_issue(fifo) is None
    assert (time.perf_counter() - t0) * 1000.0 < 200.0


def test_regular_file_without_nonblock_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "windows.yaml"
    path.write_bytes(_attacker_bytes(MAX_STEPS + 1))
    monkeypatch.delattr(os, "O_NONBLOCK", raising=False)
    found = _early_step_limit_issue(path)
    assert found is not None and found.code == "experiment.limit"


def test_unusual_indentation_falls_back_to_full_parser() -> None:
    raw = b"program:\n" + (b" " * 128 + b"- id: w\n") * (MAX_STEPS + 1)
    assert yaml_step_limit_issue(raw) is None


@pytest.mark.parametrize(
    "real_program",
    [
        "program:\n- id: real0\n  kind: log\n  message: m\n",
        "program: [{id: real0, kind: log, message: m}]\n",
        '"program":\n- id: real0\n  kind: log\n  message: m\n',
    ],
)
def test_quoted_multiline_fake_program_not_false_refused(real_program: str) -> None:
    fake = "".join(f"- id: fake{i}\n  kind: log\n" for i in range(MAX_STEPS + 1))
    text = (
        "format: protobench.experiment\nformat_version: 1\napp: {version: 0.1.0.0}\n"
        'id: q\nname: q\ndescription: "start\nprogram:\n' + fake + '\n"\n'
        "roles:\n- id: r1\n  protocol: {id: p1}\n" + real_program
    )
    raw = text.encode("utf-8")
    codec = ExperimentCodec(importlib.import_module)
    doc = codec.decode(raw, "yaml")
    assert len(doc.experiment.program) == 1
    assert yaml_step_limit_issue(raw) is None


@pytest.mark.parametrize("quote", ["'", '"'])
def test_multiline_message_containing_item_markers_is_one_step(quote: str) -> None:
    fake = "- id: fake\n" * MAX_STEPS
    body = f"- id: real\n  kind: log\n  message: {quote}start\n{fake}end{quote}\n"
    raw = (_ATTACK_HEADER + body).encode()
    doc = ExperimentCodec(importlib.import_module).decode(raw, "yaml")
    assert len(doc.experiment.program) == 1
    assert yaml_step_limit_issue(raw) is None


def test_experiment_open_index_has_no_ui_yaml_or_infra_imports() -> None:
    module_file = experiment_open_index.__file__
    assert module_file is not None
    tree = ast.parse(Path(module_file).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            assert not name.startswith(("PySide", "PyQt", "yaml"))
            assert not name.startswith(
                ("protobench.infrastructure", "protobench_ui.infrastructure")
            )
            assert not name.startswith(("protobench.presentation", "protobench_ui.presentation"))
