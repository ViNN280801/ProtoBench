"""Hypothesis fuzz tests for the pure early YAML step-limit pre-check."""

from __future__ import annotations

from typing import Any

from hypothesis import example, given, strategies as st

from protobench.application.experiment_open_index import yaml_step_limit_issue
from protobench.domain.model.experiment_preflight import MAX_STEPS
from protobench.domain.validation import Issue

_ATTACK_HEADER = (
    "format: protobench.experiment\n"
    "format_version: 1\n"
    "app:\n"
    "  version: 0.1.0.0\n"
    "id: a3_yaml_prog\n"
    "name: A3 YAML step limit probe\n"
    "roles:\n"
    "- id: r\n"
    "  protocol:\n"
    "    id: pr\n"
    "  response_timeout_ms: 500\n"
    "series: []\n"
    "variables: []\n"
    "program:\n"
)

_SMALL_BODY = (
    "- id: w0\n  kind: wait\n  duration_ms: 1\n"
    "- id: w1\n  kind: wait\n  duration_ms: 2\n"
    "- id: w2\n  kind: wait\n  duration_ms: 3\n"
)

_ATTACK_24K = (
    _ATTACK_HEADER + "".join(f"- id: w{i}\n  kind: wait\n  duration_ms: 1\n" for i in range(24_000))
).encode("utf-8")

NestedKind = str


@st.composite
def _block_program_cases(draw: st.DrawFn) -> tuple[bytes, int]:
    n_top = draw(
        st.one_of(
            st.integers(min_value=0, max_value=300),
            st.integers(min_value=MAX_STEPS - 2, max_value=MAX_STEPS + 30),
        )
    )
    item_pad = draw(st.sampled_from(["", "  "]))
    child_pad = item_pad + "  "
    nested_kind: NestedKind = draw(st.sampled_from(["none", "loop", "if", "parallel", "params"]))
    n_children = draw(st.integers(min_value=0, max_value=4))
    crlf = draw(st.booleans())
    inline_comments = draw(st.booleans())
    with_root_siblings = draw(st.booleans())

    parts: list[str] = ["program:\n"]
    for i in range(n_top):
        suffix = " # comment" if inline_comments else ""
        parts.append(
            f"{item_pad}- id: s{i}\n{item_pad}  kind: log\n{item_pad}  message: m{suffix}\n"
        )
        for j in range(n_children):
            cid = f"{i}_{j}"
            if nested_kind == "loop":
                parts.append(
                    f"{item_pad}  steps:\n{child_pad}- id: c{cid}\n{child_pad}  kind: log\n"
                )
            elif nested_kind == "if":
                parts.append(
                    f"{item_pad}  then:\n{child_pad}- id: t{cid}\n"
                    f"{item_pad}  else:\n{child_pad}- id: e{cid}\n"
                )
            elif nested_kind == "parallel":
                parts.append(
                    f"{item_pad}  branches:\n{child_pad}- id: b{cid}\n"
                    f"{child_pad}  steps:\n{item_pad}    - id: inner{cid}\n"
                )
            elif nested_kind == "params":
                parts.append(
                    f"{item_pad}  params:\n{child_pad}- id: p{cid}\n{child_pad}  value: 1\n"
                )
    if with_root_siblings:
        parts.append("series:\n- id: series_a\n- id: series_b\n")
        parts.append("cleanup:\n  steps:\n  - id: clean_a\n  - id: clean_b\n")
    text = "".join(parts)
    if crlf:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8"), n_top


@example(case=(_ATTACK_24K, 24_000))
@example(case=((_ATTACK_HEADER + _SMALL_BODY).encode("utf-8"), 3))
@given(case=_block_program_cases())
def test_generated_block_program_count_bound(case: tuple[bytes, int]) -> None:
    raw, n_items = case
    found = yaml_step_limit_issue(raw)
    if n_items <= MAX_STEPS:
        assert found is None
    else:
        assert isinstance(found, Issue)
        assert found.code == "experiment.limit"
        assert found.path == "program"
        assert found.arguments()["maximum"] == str(MAX_STEPS)
        assert found.arguments()["count"] == str(n_items)


@given(
    spec=st.tuples(
        st.integers(min_value=0, max_value=250),
        st.sampled_from(["program: []\n", "program: [", "other:\n  program:\n"]),
    )
)
@example(spec=(200, "program: ["))
def test_flow_or_non_root_program_never_false_refuses(spec: tuple[int, str]) -> None:
    count, opener = spec
    if opener.endswith("["):
        items = ",".join(f"{{id: s{i}}}" for i in range(count))
        raw = f"{opener}{items}]\n".encode()
    else:
        pad = "  " if opener == "other:\n  program:\n" else ""
        raw = (opener + "".join(f"{pad}- id: s{i}\n" for i in range(count))).encode()
    assert yaml_step_limit_issue(raw) is None


@given(raw=st.binary(max_size=32_768))
@example(raw=_ATTACK_24K)
@example(raw=(_ATTACK_HEADER + _SMALL_BODY).encode("utf-8"))
def test_arbitrary_and_pinned_yaml_bytes_never_raise(raw: bytes) -> None:
    found: Issue | None = yaml_step_limit_issue(raw)
    if found is not None:
        assert found.code == "experiment.limit"
        assert found.arguments()["maximum"] == str(MAX_STEPS)
    if raw == _ATTACK_24K:
        assert found is not None


@st.composite
def _mutated_attack_prefix(draw: st.DrawFn) -> bytes:
    prefix_len = draw(st.integers(min_value=0, max_value=len(_ATTACK_HEADER)))
    mutations: list[Any] = draw(
        st.lists(
            st.sampled_from(["\n", " ", "#", "-", ":", "'", '"', "[", "]", "\t", "program:"]),
            max_size=24,
        )
    )
    tail = "".join(mutations)
    return (_ATTACK_HEADER[:prefix_len] + tail + _SMALL_BODY).encode("utf-8")


@given(raw=_mutated_attack_prefix())
def test_mutated_program_headers_never_raise(raw: bytes) -> None:
    found = yaml_step_limit_issue(raw)
    if found is not None:
        assert found.code == "experiment.limit"
        assert found.arguments()["maximum"] == str(MAX_STEPS)
