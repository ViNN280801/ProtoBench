"""Format v1 round-trip, schema and hostile-import refusals for W23 response features."""

from collections.abc import Callable
from functools import partial
import json
from typing import Any, cast

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
import pytest

from protobench import lazy
from protobench.domain.model.layout import Field
from protobench.domain.model.protocol import Command, Match, Protocol, Receive, Settings
from protobench.domain.model.types import Invalid
from protobench.domain.receive import ResponsePlan
from protobench.domain.resolve.resolver import resolve
from protobench.infrastructure.formats import Codec, FormatError, schema_text
from protobench.infrastructure.receive_regex import compile_pattern
from lumex_samples import rid_protocol_tree, sfd_protocol_tree

yaml = lazy.load("yaml")

pytestmark = pytest.mark.unit

codec = Codec(lazy.load)
comp = partial(compile_pattern, load=lazy.load)


def rich_tree() -> dict[str, Any]:
    tree = sfd_protocol_tree()
    tree["protocol"]["x-note"] = {"origin": "w23"}
    tree["commands"].append(
        {
            "id": "complex",
            "name": "Complex",
            "code": "21",
            "params": [{"id": "ch", "type": "u8", "default": 3}],
            "example": {"ch": 3},
            "payload": [],
            "response": {
                "match": {"mode": "param", "offset": 1, "param": "ch", "x-m": True},
                "separator": ";",
                "layout": {
                    "blocks": [
                        {"id": "p", "kind": "field", "type": "u8"},
                        {
                            "id": "tag",
                            "kind": "field",
                            "type": "u8",
                            "after_marker": "AA",
                            "x-extra": [1, "a"],
                        },
                        {"id": "n", "kind": "field", "type": "u8", "offset": 0},
                        {
                            "id": "items",
                            "kind": "repeat",
                            "count_expr": "n",
                            "blocks": [
                                {
                                    "id": "v",
                                    "kind": "field",
                                    "type": "u8",
                                    "scale": 0.5,
                                    "unit": "x",
                                }
                            ],
                            "x-rep": "keep",
                        },
                    ]
                },
            },
        }
    )
    tree["commands"].append(
        {
            "id": "variant_cmd",
            "name": "Variants",
            "code": "22",
            "response": {
                "match": {"mode": "regex", "pattern": "A[0-9]+", "timeout_ms": 25},
                "variants": [
                    {
                        "id": "short",
                        "when": "len(frame) <= 6",
                        "layout": {
                            "blocks": [
                                {"id": "s", "kind": "field", "type": "ascii", "size": "rest"}
                            ]
                        },
                    },
                    {
                        "id": "long",
                        "when": "len(frame) > 6",
                        "layout": {
                            "blocks": [
                                {"id": "l", "kind": "field", "type": "bytes", "size": "rest"}
                            ]
                        },
                    },
                ],
            },
        }
    )
    tree["commands"].append(
        {
            "id": "fire",
            "name": "No reply",
            "code": "23",
            "await": "none",
            "response": {"match": {"mode": "next"}, "layout": {"blocks": []}},
        }
    )
    return tree


def complex_layout_tree() -> dict[str, Any]:
    tree = rich_tree()
    tree["commands"][0]["response"] = {
        "match": {"mode": "next"},
        "layout": {"blocks": [{"id": "bf", "kind": "field", "type": "ascii", "size": 2}]},
    }
    return tree


def test_rich_w23_round_trips_losslessly_across_json_yaml_ini_and_schema() -> None:
    tree = rich_tree()
    doc = codec.validate(tree)
    assert doc.protocol is not None
    Draft202012Validator(json.loads(schema_text())).validate(tree)
    for sequence in (
        ("json", "yaml", "ini", "json"),
        ("yaml", "ini", "json", "yaml"),
        ("ini", "json", "yaml", "ini"),
    ):
        cur = doc
        for fmt in sequence:
            cur = codec.decode(codec.encode(cur, fmt), fmt)
            assert cur.root.tree() == tree
            assert cur.digest == doc.digest
        assert cur.protocol == doc.protocol

    res = resolve(doc.protocol, "complex")
    plan = ResponsePlan.for_command(res, params={"ch": 3}, compiler=comp, message=True)
    data = bytes([3, 5, 6, 0xAA, 9, 0])
    decoded = plan.decode(data)
    paths = {v.path: v.value for v in decoded.values if v.field}
    assert paths["p"] == 3 and paths["tag"] == 9 and paths["n"] == 3
    assert paths["items[0].v"] == 2.5 and paths["items[1].v"] == 3.0


def test_lumex_sfd_and_rid_round_trip_with_all_fields() -> None:
    for tree in (sfd_protocol_tree(), rid_protocol_tree()):
        doc = codec.validate(tree)
        assert doc.protocol is not None
        for fmt in ("json", "yaml", "ini"):
            imported = codec.decode(codec.encode(doc, fmt), fmt)
            assert imported.root.tree() == tree and imported.digest == doc.digest
            assert imported.protocol == doc.protocol
        Draft202012Validator(json.loads(schema_text())).validate(tree)


def test_response_layout_patch_on_advanced_response_applies() -> None:
    tree = sfd_protocol_tree()
    cmd = next(c for c in tree["commands"] if c["id"] == "get_work_parameter")
    cmd["overrides"] = {
        "response_layout": [
            {"id": "order", "op": "set", "block": "value", "props": {"byte_order": "big"}}
        ]
    }
    doc = codec.validate(tree)
    resolved = resolve(doc.protocol, "get_work_parameter")
    assert resolved.response is not None
    value_block = next(b for b in resolved.response if b.id == "value")
    assert isinstance(value_block, Field) and value_block.byte_order == "big"

    plan = ResponsePlan.for_command(
        resolve(doc.protocol, "get_work_parameter"),
        params={"param_id": 2},
        compiler=comp,
    )
    frame = bytes.fromhex("E6 04 02 02 01 02")
    vals = {v.id: v.value for v in plan.decode(frame).values if v.field}
    assert vals["value"] == pytest.approx(25.8)
    assert plan.matches(frame)


def _complex_cmd(t: dict[str, Any]) -> dict[str, Any]:
    return cast("dict[str, Any]", t["commands"][-3])


def _complex_repeat(t: dict[str, Any]) -> dict[str, Any]:
    return cast("dict[str, Any]", _complex_cmd(t)["response"]["layout"]["blocks"][-1])


MUTATORS: tuple[Callable[[dict[str, Any]], None], ...] = (
    lambda t: t["commands"][0]["response"]["match"].update(
        {"mode": "param", "offset": 0, "param": "nope"}
    ),
    lambda t: t["commands"][0]["response"]["match"].update(
        {"mode": "fixed", "offset": 65535, "bytes": "AABB"}
    ),
    lambda t: t["commands"][0]["response"]["match"].update(
        {"mode": "regex", "pattern": "[unclosed", "timeout_ms": 10}
    ),
    lambda t: t["commands"][0]["response"].update({"error_codes": "missing_table"}),
    lambda t: t["commands"][0]["response"].update({"separator": ""}),
    lambda t: t["commands"][0]["response"].update({"separator": "x" * 65}),
    lambda t: t["commands"][0].update({"direction": "unsolicited", "await": "response"}),
    lambda t: t["commands"][0].update({"direction": "unsolicited"}),
    lambda t: t["commands"][0].update({"await": "response", "response": None}),
    lambda t: t["commands"][0].update(
        {
            "direction": "unsolicited",
            "response": {"match": {"mode": "next"}, "layout": {"blocks": []}},
        }
    ),
    lambda t: _bf(t).update({"offset": -1}),
    lambda t: _bf(t).update({"offset": 0, "after_marker": "AA"}),
    lambda t: _bf(t).update({"after_marker": ""}),
    lambda t: _bf(t).update({"token": 0, "size": 2}),
    lambda t: _bf(t).update({"token": -1}),
    lambda t: _bf(t).update({"text_parse": "decimal"}),
    lambda t: _bf(t).update({"scale": "2"}),
    lambda t: _bf(t).update({"scale": True}),
    lambda t: _bf(t).update({"unit": 5}),
    lambda t: _bf(t).update({"type": "unknown_type"}),
    lambda t: _bf(t).update({"scale": 2}),
    lambda t: _complex_repeat(t).update({"count_expr": "70000"}),
    lambda t: _complex_repeat(t).update({"count_expr": "unknown_name + 1"}),
    lambda t: _complex_repeat(t).update({"blocks": []}),
    lambda t: _add_two_unsized(t),
    lambda t: _variant_cmd(t)["response"].update({"variants": []}),
    lambda t: _variant_cmd(t)["response"]["variants"][0].update({"when": "unknown_var == 1"}),
    lambda t: _variant_cmd(t)["response"]["variants"][0].update({"when": "bad (syntax"}),
    lambda t: _variant_cmd(t)["response"]["variants"][0].update({"when": "5"}),
)


def _bf(t: dict[str, Any]) -> dict[str, Any]:
    return cast("dict[str, Any]", t["commands"][0]["response"]["layout"]["blocks"][0])


def _variant_cmd(t: dict[str, Any]) -> dict[str, Any]:
    return cast("dict[str, Any]", t["commands"][-2])


def _add_two_unsized(t: dict[str, Any]) -> None:
    t["commands"][0]["response"] = {
        "match": {"mode": "next"},
        "layout": {
            "blocks": [
                {"id": "a", "kind": "field", "type": "bytes"},
                {"id": "b", "kind": "field", "type": "bytes"},
            ]
        },
    }


@pytest.mark.parametrize("fmt", ["json", "yaml"])
@pytest.mark.parametrize("mutate", MUTATORS)
def test_hostile_w23_trees_rejected_with_translated_format_error(
    fmt: str, mutate: Callable[[dict[str, Any]], None], catalogues: dict[str, Any]
) -> None:
    tree = complex_layout_tree()
    mutate(tree)
    payload = (
        json.dumps(tree, allow_nan=False).encode()
        if fmt == "json"
        else yaml.safe_dump(tree).encode()
    )
    with pytest.raises(FormatError) as caught:
        codec.decode(payload, fmt)
    err = caught.value.problem
    assert err.code and err.path
    for lang in ("en", "ru"):
        assert err.code in catalogues[lang].messages


@pytest.mark.parametrize(
    "bad_leaf",
    ['scale = "bad"', "scale = true", "scale = .nan", "scale = []"],
)
def test_hostile_w23_ini_values_rejected_with_translated_error(
    bad_leaf: str, catalogues: dict[str, Any]
) -> None:
    tree = rich_tree()
    _complex_repeat(tree)["blocks"][0]["scale"] = 0.5
    doc = codec.validate(tree)
    ini_text = codec.encode(doc, "ini").decode()
    assert "scale = 0.5" in ini_text
    text = ini_text.replace("scale = 0.5", bad_leaf, 1)
    with pytest.raises(FormatError) as caught:
        codec.decode(text.encode(), "ini")
    code = caught.value.problem.code
    assert code in catalogues["en"].messages and code in catalogues["ru"].messages


def test_ini_rejects_bad_scale_type_via_replacement() -> None:
    tree = rich_tree()
    _complex_repeat(tree)["blocks"][0]["scale"] = 2
    doc = codec.validate(tree)
    text = codec.encode(doc, "ini").decode().replace("scale = 2", 'scale = "two"', 1)
    with pytest.raises(FormatError):
        codec.decode(text.encode(), "ini")


def test_direct_hostile_python_field_values_never_leak_builtin_errors() -> None:
    bad_fields: list[Field] = [
        Field("x", "u8", offset=1.5),  # type: ignore[arg-type]
        Field("x", "u8", token=-5),
        Field("x", "u8", after_marker=123),  # type: ignore[arg-type]
        Field("x", "u8", scale=10**400),
        Field("x", "u8", byte_order="middle"),  # type: ignore[arg-type]
    ]
    for f in bad_fields:
        p = Protocol((), (Command("c", b"\x01", response=(f,), match=Match("next")),))
        with pytest.raises(Invalid):
            ResponsePlan.for_command(resolve(p, "c"))

    doc = codec.validate(sfd_protocol_tree())
    for match in (
        Match(mode="bogus"),
        Match(mode="fixed", offset=0, expected="AA"),  # type: ignore[arg-type]
        Match(mode="regex", pattern="[unclosed", timeout_ms=10),
        Match(mode="regex", pattern="abc", timeout_ms=0),
    ):
        with pytest.raises(Invalid):
            ResponsePlan.for_command(
                resolve(doc.protocol, "get_work_parameter"),
                params={"param_id": 2},
                match=match,
                compiler=comp,
            )

    plan = ResponsePlan(
        settings=Settings(receive=Receive("bogus")),
        blocks=(Field("x", "u8"),),
        match=Match("next"),
        compiler=comp,
    )
    with pytest.raises(Invalid):
        plan.create_framer()
    with pytest.raises(Invalid):
        plan.decode(cast("bytes", "not bytes"))
