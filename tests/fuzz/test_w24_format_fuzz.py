"""Hypothesis fuzzing for experiment format readers and preflight."""

from __future__ import annotations

import importlib
import json
from typing import Any

from hypothesis import example, given, strategies as st

from protobench.domain.formats.document import FormatError
from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.model.experiment_preflight import preflight, validate_static
from protobench.domain.validation import Issue
from protobench.infrastructure.formats import ExperimentCodec


def _codec() -> ExperimentCodec:
    return ExperimentCodec(lambda name: importlib.import_module(name))


def _small_tree() -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "fuzz_exp",
        "name": "Fuzz experiment",
        "roles": [{"id": "r1", "protocol": {"id": "p1"}, "response_timeout_ms": 500}],
        "variables": [{"id": "v1", "type": "float", "initial": 1.0}],
        "series": [{"id": "s1", "expression": "r1.c1.f1"}],
        "program": [
            {
                "id": "s1",
                "kind": "send",
                "send": {"role": "r1", "command": "c1", "params_expr": {"p": "v1"}},
            },
            {
                "id": "l1",
                "kind": "loop",
                "count": 2,
                "steps": [{"id": "w1", "kind": "wait", "duration_ms": 5}],
            },
        ],
    }


@st.composite
def _hostile_values(draw: Any) -> Any:
    return draw(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(min_value=-(10**30), max_value=10**30),
            st.floats(allow_nan=False, allow_infinity=False),
            st.text(max_size=40),
            st.lists(st.integers(-5, 5), max_size=4),
            st.dictionaries(st.text(alphabet="abx_-09", max_size=6), st.integers(0, 5), max_size=3),
        )
    )


@example(data=b"")
@example(data=b"\xff\xfe invalid utf8 \x80")
@given(data=st.binary(max_size=4096))
def test_fuzz_bytes_never_crash_outside_format_error(data: bytes) -> None:
    codec = _codec()
    for fmt in ("json", "yaml", "ini"):
        try:
            doc = codec.decode(data, fmt)
        except FormatError:
            continue
        assert isinstance(doc.experiment, ExperimentDocument)


@example(text="[" * 2000 + "]" * 2000)
@example(text='{"format":"protobench.experiment","format":1}')
@given(text=st.text(max_size=3000))
def test_fuzz_strings_never_crash(text: str) -> None:
    codec = _codec()
    raw = text.encode("utf-8", errors="replace")
    for fmt in ("json", "yaml", "ini"):
        try:
            codec.decode(raw, fmt)
        except FormatError:
            pass


@example(tree={"format": "protobench.experiment", "id": "a"}, mutations=[("roles", None)])
@example(
    tree={"format": "protobench.experiment", "id": "a", "name": "n", "roles": [], "program": []},
    mutations=[("format_version", -1)],
)
@given(
    tree=st.one_of(
        st.just(_small_tree()),
        st.dictionaries(
            st.text(alphabet="abcdefg_0123456789", max_size=8),
            _hostile_values(),
            min_size=1,
            max_size=8,
        ),
    ),
    mutations=st.lists(
        st.tuples(
            st.sampled_from(
                [
                    "roles",
                    "program",
                    "variables",
                    "series",
                    "monitors",
                    "guards",
                    "name",
                    "format",
                    "format_version",
                ]
            ),
            _hostile_values(),
        ),
        min_size=1,
        max_size=4,
    ),
)
def test_fuzz_mutated_trees_rejected_or_clean(
    tree: dict[str, Any], mutations: list[tuple[str, Any]]
) -> None:
    codec = _codec()
    mutated = dict(tree)
    for key, value in mutations:
        mutated[key] = value
    try:
        raw = json.dumps(mutated, allow_nan=False).encode()
    except (TypeError, ValueError):
        return
    try:
        doc = codec.decode(raw, "json")
    except FormatError:
        return
    issues = validate_static(doc.experiment)
    issues += preflight(doc.experiment, protocols={"r1": None}, bindings={"r1": None})
    for item in issues:
        assert isinstance(item, Issue)
        assert "." in item.code


@given(
    source=st.text(alphabet=st.characters(blacklist_categories=["Cs"]), min_size=1, max_size=200)
)
def test_fuzz_expressions_and_yaml_ini_strings(source: str) -> None:
    codec = _codec()
    tree = _small_tree()
    tree["program"][1]["steps"][0] = {
        "id": "w1",
        "kind": "wait",
        "until": source,
        "timeout_ms": 100,
    }
    tree["name"] = source
    for fmt in ("json", "yaml", "ini"):
        try:
            data = codec.encode(codec.validate(tree), fmt)
        except FormatError:
            continue
        try:
            back = codec.decode(data, fmt)
        except FormatError:
            continue
        assert isinstance(back.experiment, ExperimentDocument)
