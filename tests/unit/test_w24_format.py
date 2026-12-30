"""W24 format kind, round-trip, static preflight, compatibility and limit tests."""

from __future__ import annotations

import copy
import importlib
import json
import tomllib
from dataclasses import replace
from typing import Any

import pytest
from hypothesis import given, strategies as st
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from protobench_ui.resource_files import resources_dir
from protobench.domain.formats.document import FormatError
from protobench.domain.model import protocol as pm
from protobench.domain.model.experiment import (
    Branch,
    ExperimentDocument,
    IfStep,
    LoopStep,
    PromptMode,
    OverrunPolicy,
    OnError,
    LogStep,
    ParallelStep,
    PromptStep,
    ProtocolRef,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    SetStep,
    Step,
    SettleMode,
    SettleStep,
    Variable,
    VariableType,
    WaitFrameStep,
    WaitStep,
)
from protobench.domain.model.experiment_preflight import (
    DAY_LIMIT,
    MAX_DEPTH,
    MAX_STEPS,
    BoundProtocol,
    check_compatibility,
    path_escapes,
    preflight,
    step_depth,
    validate_static,
)
from protobench.domain.model.layout import Field
from protobench.domain.validation import Issue, Level
from protobench.infrastructure.formats import Codec, ExperimentCodec, schema_text


def _load(name: str) -> Any:
    return importlib.import_module(name)


def base_tree() -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "a_of_t",
        "name": "A(T) optical density against temperature",
        "description": "Worked example",
        "roles": [
            {
                "id": "thermostat",
                "title": "Thermostat",
                "protocol": {
                    "id": "thermostat-demo",
                    "version": "1.0",
                    "file": "protocols/thermostat-demo.json",
                    "digest": "ab" * 32,
                },
                "response_timeout_ms": 2000,
                "sample_time": "rx",
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 10000,
                    "steps": [
                        {
                            "id": "safe_t",
                            "kind": "send",
                            "send": {
                                "role": "thermostat",
                                "command": "set_temperature",
                                "params": {"T": 25.0},
                            },
                        },
                        {"id": "c_wait", "kind": "wait", "duration_ms": 100},
                        {"id": "c_log", "kind": "log", "message": "safe"},
                    ],
                },
            },
            {
                "id": "photometer",
                "protocol": {"id": "photometer-demo", "version": "1.0"},
                "response_timeout_ms": 3000,
                "cleanup": {
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "lamp_off",
                            "kind": "send",
                            "send": {"role": "photometer", "command": "lamp_off"},
                        }
                    ],
                },
            },
        ],
        "variables": [
            {"id": "t_set", "type": "float", "unit": "degC", "initial": 25.0},
            {"id": "i", "type": "int", "initial": 0},
            {"id": "flag", "type": "bool", "initial": True},
            {"id": "note", "type": "string", "initial": "ok"},
        ],
        "series": [
            {
                "id": "t_bath",
                "title": "T",
                "unit": "degC",
                "source": {"role": "thermostat", "command": "read_temperature", "field": "T"},
            },
            {
                "id": "a",
                "title": "A",
                "unit": "AU",
                "source": {"role": "photometer", "command": "measure", "field": "A"},
            },
            {
                "id": "t_point",
                "title": "Tp",
                "unit": "degC",
                "expression": "thermostat.read_temperature.T",
            },
        ],
        "monitors": [
            {
                "id": "m_t",
                "period_ms": 1000,
                "during_pause": True,
                "max_misses": 5,
                "send": {"role": "thermostat", "command": "read_temperature"},
            }
        ],
        "guards": [
            {"id": "g_hot", "when": "t_bath > 95.0", "action": "emergency_stop", "message": "hot"}
        ],
        "program": [
            {
                "id": "prep",
                "kind": "parallel",
                "join": "all",
                "timeout_ms": 60000,
                "branches": [
                    {
                        "id": "b_t",
                        "steps": [
                            {
                                "id": "remote_on",
                                "kind": "send",
                                "send": {"role": "thermostat", "command": "remote_on"},
                            }
                        ],
                    },
                    {
                        "id": "b_p",
                        "steps": [
                            {
                                "id": "lamp_on",
                                "kind": "send",
                                "send": {"role": "photometer", "command": "lamp_on"},
                            },
                            {"id": "warm_up", "kind": "wait", "duration_ms": 100},
                        ],
                    },
                ],
            },
            {
                "id": "ramp",
                "kind": "loop",
                "count": 5,
                "index": "idx",
                "period_ms": 1000,
                "on_overrun": "skip",
                "steps": [
                    {
                        "id": "next_t",
                        "kind": "set",
                        "variable": "t_set",
                        "value": "25.0 + 5.0 * idx",
                    },
                    {
                        "id": "set_t",
                        "kind": "send",
                        "on_error": "retry",
                        "send": {
                            "role": "thermostat",
                            "command": "set_temperature",
                            "params_expr": {"T": "t_set + idx"},
                            "retries": 1,
                        },
                    },
                    {
                        "id": "cond",
                        "kind": "if",
                        "when": "idx < 3",
                        "then": [{"id": "point", "kind": "record", "series": ["t_point", "a"]}],
                        "else": [{"id": "skip_log", "kind": "log", "message": "not yet"}],
                    },
                ],
            },
            {"id": "wait_cond", "kind": "wait", "until": "t_bath > 20.0", "timeout_ms": 5000},
            {
                "id": "settle_t",
                "kind": "settle",
                "value": "t_bath",
                "mode": "within",
                "target": "t_set",
                "tolerance": 0.1,
                "hold_ms": 1000,
                "timeout_ms": 90000,
                "min_samples": 5,
                "max_gap_ms": 1000,
            },
            {
                "id": "settle_s",
                "kind": "settle",
                "value": "t_bath",
                "mode": "stable",
                "tolerance": 0.2,
                "hold_ms": 1000,
                "timeout_ms": 90000,
                "sample": {"role": "thermostat", "command": "read_temperature"},
                "period_ms": 200,
            },
            {
                "id": "listen",
                "kind": "wait_frame",
                "role": "photometer",
                "command": "push",
                "timeout_ms": 4000,
            },
            {
                "id": "cuvette",
                "kind": "prompt",
                "mode": "confirm",
                "message": "Insert cuvette",
                "timeout_ms": 60000,
                "on_timeout": "stop",
            },
        ],
        "fault_policy": {
            "on_step_error": "hold",
            "on_disconnect": "hold",
            "reconnect_wait_ms": 30000,
            "hold_timeout_ms": 600000,
            "on_hold_timeout": "stop",
        },
        "alignment": {"method": "linear", "max_gap_ms": 3000},
        "plots": [
            {
                "id": "p_a_of_t",
                "x": {"series": "t_point"},
                "y": [{"id": "c1", "series": "a"}],
                "title": "A(T)",
            },
            {
                "id": "p_t",
                "x": {"time": "run"},
                "y": [{"id": "c2", "series": "t_bath", "axis": "right"}],
                "style": {"color": "blue"},
            },
        ],
    }


def es_10_3_tree() -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "a_of_t",
        "name": "A(T): optical density against temperature",
        "roles": [
            {
                "id": "thermostat",
                "title": "Thermostat",
                "protocol": {
                    "id": "thermostat-demo",
                    "version": "1.0",
                    "file": "protocols/thermostat-demo.json",
                },
                "profile": "profiles/thermostat-tcp.json",
                "response_timeout_ms": 2000,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "safe_t",
                            "kind": "send",
                            "send": {
                                "role": "thermostat",
                                "command": "set_temperature",
                                "params": {"T": 25.0},
                            },
                        },
                        {
                            "id": "remote_off",
                            "kind": "send",
                            "send": {"role": "thermostat", "command": "remote_off"},
                        },
                    ],
                },
            },
            {
                "id": "photometer",
                "title": "Photometer",
                "protocol": {
                    "id": "photometer-demo",
                    "version": "1.0",
                    "file": "protocols/photometer-demo.json",
                },
                "profile": "profiles/photometer-serial.json",
                "response_timeout_ms": 3000,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "lamp_off",
                            "kind": "send",
                            "send": {"role": "photometer", "command": "lamp_off"},
                        }
                    ],
                },
            },
        ],
        "variables": [
            {"id": "t_set", "type": "float", "unit": "degC", "initial": 25.0},
            {"id": "i", "type": "int", "initial": 0},
        ],
        "series": [
            {
                "id": "t_bath",
                "title": "T",
                "unit": "degC",
                "source": {"role": "thermostat", "command": "read_temperature", "field": "T"},
            },
            {
                "id": "a",
                "title": "A",
                "unit": "AU",
                "source": {"role": "photometer", "command": "measure", "field": "A"},
            },
            {
                "id": "t_point",
                "title": "T at the point",
                "unit": "degC",
                "expression": "thermostat.read_temperature.T",
            },
            {
                "id": "a_point",
                "title": "A at the point",
                "unit": "AU",
                "expression": "photometer.measure.A",
            },
        ],
        "monitors": [
            {
                "id": "m_t",
                "period_ms": 1000,
                "during_pause": True,
                "max_misses": 5,
                "send": {"role": "thermostat", "command": "read_temperature"},
            }
        ],
        "guards": [
            {
                "id": "g_hot",
                "when": "t_bath > 95.0",
                "action": "emergency_stop",
                "message": "Bath above 95 degC",
            }
        ],
        "program": [
            {
                "id": "prepare",
                "kind": "parallel",
                "join": "all",
                "timeout_ms": 60000,
                "branches": [
                    {
                        "id": "b_thermo",
                        "steps": [
                            {
                                "id": "remote_on",
                                "kind": "send",
                                "send": {"role": "thermostat", "command": "remote_on"},
                            }
                        ],
                    },
                    {
                        "id": "b_photo",
                        "steps": [
                            {
                                "id": "lamp_on",
                                "kind": "send",
                                "send": {"role": "photometer", "command": "lamp_on"},
                            },
                            {"id": "warm_up", "kind": "wait", "duration_ms": 30000},
                            {
                                "id": "set_wl",
                                "kind": "send",
                                "send": {
                                    "role": "photometer",
                                    "command": "set_wavelength",
                                    "params": {"wl": 540.0},
                                },
                            },
                        ],
                    },
                ],
            },
            {
                "id": "cuvette",
                "kind": "prompt",
                "mode": "confirm",
                "message": "Insert the cuvette and confirm",
                "timeout_ms": 600000,
                "on_timeout": "stop",
            },
            {
                "id": "ramp",
                "kind": "loop",
                "count": 5,
                "index": "i",
                "steps": [
                    {"id": "next_t", "kind": "set", "variable": "t_set", "value": "25.0 + 5.0 * i"},
                    {
                        "id": "set_t",
                        "kind": "send",
                        "send": {
                            "role": "thermostat",
                            "command": "set_temperature",
                            "params_expr": {"T": "t_set"},
                        },
                    },
                    {
                        "id": "settle_t",
                        "kind": "settle",
                        "value": "t_bath",
                        "mode": "within",
                        "target": "t_set",
                        "tolerance": 0.1,
                        "hold_ms": 60000,
                        "min_samples": 30,
                        "max_gap_ms": 3000,
                        "timeout_ms": 900000,
                    },
                    {
                        "id": "measure",
                        "kind": "parallel",
                        "join": "all",
                        "timeout_ms": 10000,
                        "max_skew_ms": 500,
                        "branches": [
                            {
                                "id": "b_t",
                                "steps": [
                                    {
                                        "id": "read_t",
                                        "kind": "send",
                                        "send": {
                                            "role": "thermostat",
                                            "command": "read_temperature",
                                        },
                                    }
                                ],
                            },
                            {
                                "id": "b_a",
                                "steps": [
                                    {
                                        "id": "read_a",
                                        "kind": "send",
                                        "send": {"role": "photometer", "command": "measure"},
                                    }
                                ],
                            },
                        ],
                    },
                    {"id": "point", "kind": "record", "series": ["t_point", "a_point"]},
                ],
            },
        ],
        "fault_policy": {
            "on_step_error": "hold",
            "on_disconnect": "hold",
            "reconnect_wait_ms": 30000,
            "hold_timeout_ms": 600000,
            "on_hold_timeout": "stop",
        },
        "alignment": {"method": "linear", "max_gap_ms": 3000, "max_row_skew_ms": 500},
        "plots": [
            {
                "id": "p_a_of_t",
                "title": "A(T)",
                "x": {"series": "t_point"},
                "y": [{"id": "c1", "series": "a_point"}],
                "alignment": {"method": "rows"},
                "template": "templates/a-of-t.json",
            },
            {
                "id": "p_t_of_time",
                "title": "T(t)",
                "x": {"time": "run"},
                "y": [{"id": "c1", "series": "t_bath"}],
            },
        ],
    }


def thermostat_protocol() -> pm.Protocol:
    return pm.Protocol(
        blocks=(),
        commands=(
            pm.Command(id="remote_on"),
            pm.Command(id="remote_off"),
            pm.Command(
                id="set_temperature",
                params=(
                    pm.Parameter("T", "f64", default=25.0, min=0.0, max=200.0),
                    pm.Parameter("unit", "u8", default=1),
                ),
                response=(Field(id="T", type="f64"),),
            ),
            pm.Command(id="read_temperature", response=(Field(id="T", type="f64"),)),
        ),
        settings=pm.Settings(timing=pm.Timing(response_timeout_ms=1500)),
    )


def photometer_protocol() -> pm.Protocol:
    return pm.Protocol(
        blocks=(),
        commands=(
            pm.Command(id="lamp_on"),
            pm.Command(id="lamp_off"),
            pm.Command(id="measure", response=(Field(id="A", type="f64"),)),
            pm.Command(id="push", response=(Field(id="A", type="f64"),)),
            pm.Command(id="set_wavelength", params=(pm.Parameter("wl", "f64"),)),
        ),
        settings=pm.Settings(timing=pm.Timing(response_timeout_ms=1500)),
    )


def bound_protocols() -> dict[str, BoundProtocol]:
    return {
        "thermostat": BoundProtocol(thermostat_protocol()),
        "photometer": BoundProtocol(photometer_protocol()),
    }


def codes(items: list[Issue] | tuple[Issue, ...]) -> set[str]:
    return {i.code for i in items}


def flat_catalogue(name: str) -> dict[str, str]:
    raw = tomllib.loads(
        (resources_dir() / f"locales/{name}.toml").read_text(encoding="utf-8")
    )
    out: dict[str, str] = {}

    def walk(prefix: str, node: object) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(f"{prefix}.{k}" if prefix else str(k), v)
        else:
            out[prefix] = str(node)

    walk("", raw)
    return out


def test_schema_and_worked_examples() -> None:
    path = resources_dir() / "schemas/experiment-v1.json"
    assert schema_text("Experiment") == path.read_text(encoding="utf-8")
    schema = json.loads(schema_text("Experiment"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    codec = ExperimentCodec(_load)
    for tree in (base_tree(), es_10_3_tree()):
        assert not list(validator.iter_errors(tree))
        doc = codec.validate(tree)
        assert doc.experiment.id == "a_of_t"
        assert not [i for i in validate_static(doc.experiment) if i.level is Level.ERROR]
        assert not [
            i
            for i in preflight(doc.experiment, protocols=bound_protocols())
            if i.level is Level.ERROR
        ]
        model = ExperimentDocument.from_tree(doc.root.tree(known_only=True))
        assert codec.validate(model.to_tree()).experiment == model


def test_three_format_roundtrip_and_extras() -> None:
    codec = ExperimentCodec(_load)
    tree = base_tree()
    tree["x-extra_root"] = {"nested": [1, True, "text"], "flag": False}
    tree["roles"][0]["x-role"] = "keep"
    tree["program"][0]["x-step"] = 42
    tree["program"][0]["custom_extra"] = {"k": "v"}
    doc = codec.validate(tree)
    assert "formats.unknown" in {w.code for w in doc.issues}
    for chain in (
        ("json", "yaml", "ini", "json"),
        ("ini", "json", "yaml", "ini"),
        ("yaml", "ini", "json", "yaml"),
        ("ini", "yaml", "json", "ini"),
    ):
        cur = doc
        for fmt in chain:
            cur = codec.decode(codec.encode(cur, fmt), fmt)
        assert cur.root.tree() == doc.root.tree()
    # Protocol overrides inside send spec round-trip on AD machinery too
    o_tree = base_tree()
    o_tree["program"][0]["branches"][0]["steps"][0]["send"]["override"] = {
        "settings": {"timing": {"response_timeout_ms": 50}}
    }
    o_doc = codec.validate(o_tree)
    ini_back = codec.decode(codec.encode(o_doc, "ini"), "ini")
    assert ini_back.root.tree() == o_doc.root.tree()


def _rand_steps(prefix: str, count: int, depth: int = 0) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for i in range(count):
        sid = f"{prefix}{i}"
        choice = (i + depth) % 7
        if choice == 0:
            steps.append({"id": sid, "kind": "log", "message": f'm{i} % ; #  \nquote "'})
        elif choice == 1:
            steps.append({"id": sid, "kind": "wait", "duration_ms": 10 + i})
        elif choice == 2:
            steps.append({"id": sid, "kind": "set", "variable": "v", "value": f"{i} + 1"})
        elif choice == 3:
            steps.append(
                {
                    "id": sid,
                    "kind": "send",
                    "send": {
                        "role": "r",
                        "command": "c",
                        "params": {"b": bool(i % 2), "n": i * 1.5},
                    },
                }
            )
        elif choice == 4 and depth < 2:
            steps.append(
                {"id": sid, "kind": "loop", "count": 2, "steps": _rand_steps(sid, 2, depth + 1)}
            )
        elif choice == 5 and depth < 2:
            steps.append(
                {
                    "id": sid,
                    "kind": "if",
                    "when": "v > 0",
                    "then": _rand_steps(sid + "t", 1, depth + 1),
                    "else": _rand_steps(sid + "e", 1, depth + 1),
                }
            )
        else:
            steps.append({"id": sid, "kind": "wait", "until": "v > 0", "timeout_ms": 100 + i})
    return steps


@given(
    count=st.integers(min_value=1, max_value=6),
    role_timeout=st.integers(min_value=1, max_value=99999),
    tag=st.text(alphabet=st.characters(categories=["L", "N"]), min_size=1, max_size=12),
)
def test_hypothesis_json_yaml_ini_roundtrip(count: int, role_timeout: int, tag: str) -> None:
    codec = ExperimentCodec(_load)
    tree: dict[str, Any] = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "gen_exp",
        "name": "Generated " + tag,
        "roles": [
            {
                "id": "r",
                "protocol": {"id": "p-demo"},
                "response_timeout_ms": role_timeout,
                "x-r": tag,
            }
        ],
        "variables": [{"id": "v", "type": "int", "initial": 0}],
        "program": _rand_steps("s", count),
        "x-top": {"tag": tag, "ok": True},
    }
    base = codec.validate(tree)
    for chain in (("json", "yaml", "ini"), ("ini", "yaml", "json"), ("yaml", "ini", "json")):
        cur = base
        for fmt in chain:
            cur = codec.decode(codec.encode(cur, fmt), fmt)
        assert cur.root.tree() == base.root.tree()


def test_wrong_kind_refused_in_all_formats() -> None:
    exp_codec = ExperimentCodec(_load)
    prot_codec = Codec(_load)
    exp_doc = exp_codec.validate(base_tree())
    for fmt in ("json", "yaml", "ini"):
        raw = exp_codec.encode(exp_doc, fmt)
        with pytest.raises(FormatError):
            prot_codec.decode(raw, fmt)
    minimal_protocol = (
        b'{"format":"protobench.protocol","format_version":1,'
        b'"app":{"version":"0.1.0.0"},"protocol":{"id":"p","name":"p"},'
        b'"defaults":{"layout":{"blocks":[]}},"commands":[]}'
    )
    for fmt in ("json",):
        with pytest.raises(FormatError) as ei:
            exp_codec.decode(minimal_protocol, fmt)
        assert ei.value.problem.code == "experiment.wrong_kind"
        assert ei.value.problem.path == "format"
        assert (
            dict(ei.value.problem.arguments()) if hasattr(ei.value.problem, "arguments") else True
        )
        rendered = flat_catalogue("en")[ei.value.problem.code].format(
            **ei.value.problem.arguments()
        )
        assert "protobench.experiment" in rendered
    exp_model_doc = exp_codec.decode(exp_codec.encode(exp_doc, "json"), "json")
    with pytest.raises(FormatError):
        _ = exp_model_doc.protocol
    p_doc = prot_codec.validate(json.loads(minimal_protocol))
    with pytest.raises(FormatError):
        _ = p_doc.experiment


def _log_steps(n: int) -> list[dict[str, Any]]:
    return [{"id": f"s{i}", "kind": "log", "message": "x"} for i in range(n)]


def _limit_tree(field: str, count: int) -> dict[str, Any]:
    tree: dict[str, Any] = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "lim",
        "name": "limits",
        "roles": [{"id": "r", "protocol": {"id": "p"}, "response_timeout_ms": 100}],
        "program": [{"id": "one", "kind": "log", "message": "x"}],
    }
    if field == "roles":
        tree["roles"] = [
            {"id": f"r{i}", "protocol": {"id": "p"}, "response_timeout_ms": 100}
            for i in range(count)
        ]
    elif field == "variables":
        tree["variables"] = [{"id": f"v{i}", "type": "int", "initial": i} for i in range(count)]
    elif field == "series":
        tree["series"] = [{"id": f"s{i}", "expression": "1 + 1"} for i in range(count)]
    elif field == "monitors":
        tree["monitors"] = [
            {"id": f"m{i}", "period_ms": 10, "send": {"role": "r", "command": "c"}}
            for i in range(count)
        ]
    elif field == "guards":
        tree["guards"] = [{"id": f"g{i}", "when": "1 > 0", "action": "stop"} for i in range(count)]
    elif field == "plots":
        tree["series"] = [{"id": "s0", "expression": "1"}]
        tree["plots"] = [
            {"id": f"p{i}", "x": {"series": "s0"}, "y": [{"id": f"c{i}", "series": "s0"}]}
            for i in range(count)
        ]
    elif field == "program":
        tree["program"] = _log_steps(count)
    return tree


@pytest.mark.parametrize(
    ("field", "low", "high"),
    [
        ("roles", 32, 33),
        ("variables", 256, 257),
        ("series", 256, 257),
        ("monitors", 64, 65),
        ("guards", 64, 65),
        ("plots", 32, 33),
        ("program", MAX_STEPS, MAX_STEPS + 1),
    ],
)
def test_exact_count_limits_and_plus_one(field: str, low: int, high: int) -> None:
    codec = ExperimentCodec(_load)
    ok_doc = codec.validate(_limit_tree(field, low))
    assert not [i for i in preflight(ok_doc.experiment) if i.level is Level.ERROR]
    with pytest.raises(FormatError) as ei:
        codec.validate(_limit_tree(field, high))
    assert ei.value.problem.code == "experiment.limit"


def test_nesting_depth_branches_and_ms_limits() -> None:
    codec = ExperimentCodec(_load)
    skel = {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "nest",
        "name": "nest",
        "roles": [{"id": "r", "protocol": {"id": "p"}}],
        "program": [],
        "variables": [],
        "series": [],
        "monitors": [],
        "guards": [],
        "plots": [],
    }
    for depth, ok in ((MAX_DEPTH, True), (MAX_DEPTH + 1, False)):
        step: dict[str, Any] = {"id": "leaf", "kind": "log", "message": "end"}
        for i in range(depth - 1):
            step = {"id": f"l{i}", "kind": "loop", "count": 1, "steps": [step]}
        tree = {**skel, "program": [step]}
        if ok:
            assert codec.validate(tree)
        else:
            with pytest.raises(FormatError) as ei:
                codec.validate(tree)
            assert ei.value.problem.code == "experiment.depth_limit"

    def par(n: int) -> dict[str, Any]:
        return {
            "id": "par",
            "kind": "parallel",
            "timeout_ms": 100,
            "branches": [
                {"id": f"b{i}", "steps": [{"id": f"s{i}", "kind": "log", "message": "x"}]}
                for i in range(n)
            ],
        }

    assert codec.validate({**skel, "program": [par(32)]})
    for n in (1, 33):
        with pytest.raises(FormatError):
            codec.validate({**skel, "program": [par(n)]})

    for val, ok in ((1, True), (DAY_LIMIT, True), (0, False), (DAY_LIMIT + 1, False)):
        m_tree = {
            **skel,
            "monitors": [{"id": "m", "period_ms": val, "send": {"role": "r", "command": "c"}}],
        }
        if ok:
            assert codec.validate(m_tree)
        else:
            with pytest.raises(FormatError):
                codec.validate(m_tree)

    # exact expression maxLength 1000 vs 1001 vs 1 MiB
    expr_ok = '"' + "a" * 998 + '"'
    assert len(expr_ok) == 1000
    e_tree = {**skel, "variables": [{"id": "v", "type": "string", "initial": "x"}]}
    e_tree["program"] = [{"id": "s", "kind": "set", "variable": "v", "value": expr_ok}]
    assert codec.validate(e_tree)
    for bad_expr in ('"' + "a" * 999 + '"', "1" * (1024 * 1024)):
        e_tree["program"] = [{"id": "s", "kind": "set", "variable": "v", "value": bad_expr}]
        with pytest.raises(FormatError):
            codec.validate(e_tree)
    assert step_depth(()) == 0


def test_static_preflight_all_rules() -> None:
    base = ExperimentDocument.from_tree(base_tree())
    assert not [i for i in validate_static(base) if i.level is Level.ERROR]

    def doc_with(program: list[Step], **extra: Any) -> ExperimentDocument:
        return replace(base, program=tuple(program), **extra)

    bad = ExperimentDocument(
        id="x",
        name="x",
        roles=(
            Role("Bad Id", protocol=base.roles[0].protocol, response_timeout_ms=0, cleanup=None),
        ),
        variables=(
            Variable("v_int", VariableType.INT, "no"),
            Variable("v_float", VariableType.FLOAT, True),
            Variable("v_bool", VariableType.BOOL, 1),
            Variable("v_str", VariableType.STRING, 2),
            Variable("t_bath", VariableType.INT, 1),
            Variable("t_bath", VariableType.INT, 2),
        ),
        program=(
            SendStep(
                id="dup",
                send=SendSpec(
                    role="missing",
                    command="",
                    params=(("a", 1),),
                    params_expr=(("a", "1"),),
                    timeout_ms=-1,
                    retries=101,
                ),
            ),
            SendStep(id="dup", send=SendSpec(role="thermostat", command="c")),
            WaitStep(id="w_both", duration_ms=5, until="1", timeout_ms=5),
        ),
    )
    codes_bad = codes(validate_static(bad))
    assert {
        "experiment.bad_ident",
        "experiment.duplicate_id",
        "experiment.unknown_id",
        "experiment.value_range",
        "experiment.step_shape",
        "experiment.type_mismatch",
    } <= codes_bad
    ok_vars = ExperimentDocument(
        id="v",
        name="v",
        app_version="0.1.0.0",
        variables=(
            Variable("a", VariableType.FLOAT, 3),
            Variable("b", VariableType.BOOL, False),
            Variable("c", VariableType.STRING, "x"),
        ),
    )
    assert not validate_static(ok_vars)

    w_codes = codes(
        validate_static(doc_with([WaitStep(id="w1", until="1 > 0"), WaitStep(id="w2")]))
    )
    assert "experiment.timeout_missing" in w_codes and "experiment.step_shape" in w_codes

    # duplicate ids for all top-level collections + var/series collision
    dup_top = replace(
        base,
        guards=(*base.guards, base.guards[0]),
        monitors=(*base.monitors, base.monitors[0]),
        plots=(*base.plots, base.plots[0]),
    )
    assert codes(validate_static(dup_top)) >= {"experiment.duplicate_id"}

    toks = preflight(
        ExperimentDocument.from_tree(
            {
                "id": "p",
                "name": "p",
                "roles": [{"id": "r", "protocol": {"id": "p"}}],
                "program": [{"id": "s", "kind": "send", "send": {"role": "r", "command": "c"}}],
            }
        ),
        protocol_timeouts={"r": 500},
    )
    assert "experiment.timeout_missing" not in codes(toks)

    more_doc = ExperimentDocument(
        id="m",
        name="m",
        roles=base.roles,
        variables=base.variables,
        series=base.series,
        program=(
            LoopStep(id="l0"),
            LoopStep(id="l1", count=2, duration_ms=5, until="v > 0"),
            RecordStep(id="r0", series=()),
            RecordStep(id="r1", series=("t_bath", "t_bath")),
            RecordStep(id="r2", series=("nope",)),
            PromptStep(id="p0", variable="nope"),
            SettleStep(
                id="st0",
                value="nope",
                tolerance=0.0,
                min_samples=1,
                mode=SettleMode.WITHIN,
                sample=SendSpec(role="r", command="c"),
            ),
            ParallelStep(
                id="par0",
                timeout_ms=0,
                branches=(
                    Branch("b1", (SetStep(id="s1", variable="i", value="j_missing"),)),
                    Branch("b1", (SetStep(id="s2", variable="i", value="i"),)),
                ),
            ),
            ParallelStep(
                id="par1",
                timeout_ms=100,
                branches=(
                    Branch("c1", (SetStep(id="q1", variable="i", value="1"),)),
                    Branch("c2", (WaitStep(id="q2", until="i > 0", timeout_ms=50),)),
                ),
            ),
            IfStep(
                id="if0",
                when="missing_in_cond",
                then_steps=(LogStep(id="lg1"),),
            ),
        ),
    )
    m_codes = codes(validate_static(more_doc))
    assert {
        "experiment.step_shape",
        "experiment.unknown_id",
        "experiment.value_range",
        "experiment.duplicate_id",
        "experiment.parallel_write",
        "experiment.parallel_read_write",
    } <= m_codes

    # wait_frame missing target / send inside wait_frame and settle missing period
    wf_codes = codes(
        validate_static(
            doc_with(
                [
                    WaitFrameStep(id="wf_bad"),
                    SettleStep(
                        id="st_p",
                        value="t_bath",
                        mode=SettleMode.STABLE,
                        tolerance=0.5,
                        hold_ms=10,
                        timeout_ms=100,
                        sample=SendSpec(role="thermostat", command="read_temperature"),
                    ),
                ]
            )
        )
    )
    assert "experiment.step_shape" in wf_codes

    mon_tree = base_tree()
    mon_tree["monitors"][0]["send"] = {
        "role": "thermostat",
        "command": "read_temperature",
        "params_expr": {"x": "t_set"},
    }
    mon_tree["guards"][0]["when"] = "unknown_var > 1"
    mon_tree["program"].append(
        {"id": "bad_expr", "kind": "set", "variable": "t_set", "value": "1 +"}
    )
    m_issues = validate_static(ExperimentDocument.from_tree(mon_tree))
    m_codes2 = codes(m_issues)
    assert "experiment.monitor_variable" in m_codes2 and "experiment.unknown_id" in m_codes2
    assert any(not c.startswith("experiment.") for c in m_codes2)

    idx_tree = base_tree()
    idx_tree["program"] = [{"id": "u", "kind": "set", "variable": "t_set", "value": "idx + 1"}]
    assert "experiment.unknown_id" in codes(validate_static(ExperimentDocument.from_tree(idx_tree)))

    for bad_path in (
        "../../etc/passwd",
        "/dev/ttyUSB0",
        "/etc/passwd",
        "C:/secret",
        "sub/../out",
        "a\\b",
        "~/x",
        "~x",
        "x\x00y",
    ):
        assert path_escapes(bad_path), bad_path
    for ok_path in ("", "protocols/ok.json", "sub/dir/file.json"):
        assert not path_escapes(ok_path)
    p_tree = base_tree()
    p_tree["roles"][0]["profile"] = "../../other.json"
    p_tree["plots"][0]["template"] = "/abs/t.json"
    assert "experiment.path_escape" in codes(validate_static(ExperimentDocument.from_tree(p_tree)))

    pl_tree = base_tree()
    pl_tree["plots"] = [{"id": "bad_plot", "x": {}, "y": []}]
    pl_tree["program"] = [
        {
            "id": "par_e",
            "kind": "parallel",
            "timeout_ms": 100,
            "branches": [
                {"id": "be", "steps": []},
                {"id": "bf", "steps": [{"id": "l", "kind": "log", "message": "x"}]},
            ],
        }
    ]
    pl_tree["series"].append({"id": "sb", "expression": "1", "base": "missing_series"})
    pl_issues = validate_static(ExperimentDocument.from_tree(pl_tree))
    assert {"experiment.step_shape", "experiment.branch_empty", "experiment.unknown_id"} <= codes(
        pl_issues
    )
    warn = [i for i in pl_issues if i.code == "experiment.branch_empty"][0]
    assert warn.level is Level.WARNING and warn.arguments() == {"branch": "be"}

    c_tree = base_tree()
    c_tree["roles"][0]["cleanup"]["steps"] = [
        {"id": "cb1", "kind": "loop", "count": 2, "steps": []},
        {"id": "cb2", "kind": "wait", "until": "1", "timeout_ms": 10},
        {"id": "cb3", "kind": "send", "send": {"role": "photometer", "command": "lamp_off"}},
        {
            "id": "cb4",
            "kind": "send",
            "send": {
                "role": "thermostat",
                "command": "set_temperature",
                "params_expr": {"T": "t_set + photometer.measure.A"},
            },
        },
        {
            "id": "cb5",
            "kind": "send",
            "send": {
                "role": "thermostat",
                "command": "set_temperature",
                "timeout_ms": 4000,
                "retries": 3,
            },
        },
        {
            "id": "cb6",
            "kind": "send",
            "send": {
                "role": "thermostat",
                "command": "set_temperature",
                "params_expr": {"T": "uninit"},
            },
        },
    ]
    c_tree["variables"].append({"id": "uninit", "type": "int"})
    c_issues = validate_static(ExperimentDocument.from_tree(c_tree))
    assert {
        "experiment.cleanup_kind",
        "experiment.cleanup_role",
        "experiment.cleanup_variable",
        "experiment.cleanup_deadline",
    } <= codes(c_issues)
    e_tree = copy.deepcopy(c_tree)
    e_tree["roles"][0]["cleanup"]["steps"] = []
    assert "experiment.limit" in codes(validate_static(ExperimentDocument.from_tree(e_tree)))

    b_issues = preflight(base, bindings={})
    assert codes(b_issues) >= {"experiment.unbound_role"}
    b2 = preflight(base, bindings={"thermostat": "s1", "photometer": "s2"}, open_sessions={"s1"})
    assert codes(b2) == {"experiment.session_closed"}
    b3 = preflight(
        base, bindings={"thermostat": "s1", "photometer": "s2"}, open_sessions={"s1", "s2"}
    )
    assert not [i for i in b3 if i.level is Level.ERROR]
    assert "experiment.no_roles" in codes(
        preflight(ExperimentDocument(id="e", name="e"), bindings={})
    )


def test_compatibility_e4_and_digests() -> None:
    doc = ExperimentDocument.from_tree(base_tree())
    assert check_compatibility(doc, {}) == []
    assert codes(check_compatibility(doc, {"thermostat": None, "photometer": None})) == {
        "experiment.compat_missing_protocol"
    }

    weird = copy.deepcopy(base_tree())
    weird["program"][0]["branches"][0]["steps"][0]["send"]["command"] = "ghost_cmd"
    weird["program"].append(
        {
            "id": "badp",
            "kind": "send",
            "send": {
                "role": "thermostat",
                "command": "set_temperature",
                "params": {"T": "hot", "ghost": 1},
                "await": "response",
            },
        }
    )
    weird["program"].append(
        {
            "id": "badp2",
            "kind": "send",
            "send": {"role": "photometer", "command": "lamp_on", "await": "response"},
        }
    )
    weird["program"].append(
        {
            "id": "badp3",
            "kind": "send",
            "send": {
                "role": "photometer",
                "command": "set_wavelength",
                "params_expr": {"ghost_p": "1"},
            },
        }
    )
    weird["series"][0]["source"]["field"] = "missing_field"
    weird["series"].append(
        {
            "id": "ghost_series_cmd",
            "source": {"role": "photometer", "command": "ghost_cmd", "field": "X"},
        }
    )
    weird["guards"][0]["when"] = (
        "thermostat.measure.A > 1 or thermostat.read_temperature.missing_f > 0"
    )
    weird["program"].append(
        {
            "id": "wf1",
            "kind": "wait_frame",
            "send": {"role": "photometer", "command": "push", "timeout_ms": 100},
            "timeout_ms": 100,
        }
    )
    weird["program"].append(
        {
            "id": "st_s",
            "kind": "settle",
            "value": "t_bath",
            "mode": "stable",
            "tolerance": 0.1,
            "hold_ms": 100,
            "timeout_ms": 100,
            "sample": {"role": "thermostat", "command": "read_temperature"},
        }
    )
    w_doc = ExperimentDocument.from_tree(weird)
    c_issues = check_compatibility(
        w_doc, {**bound_protocols(), "photometer": photometer_protocol()}
    )
    c_codes = codes(c_issues)
    assert {
        "experiment.compat_command",
        "experiment.compat_param",
        "experiment.compat_param_type",
        "experiment.compat_response",
        "experiment.compat_field",
    } <= c_codes
    assert "expr" in {i.path for i in c_issues if i.code == "experiment.compat_field"}

    # test remaining param kinds via u8/string ranges and param bounds
    p_tree = base_tree()
    p_tree["program"] = [
        {
            "id": "s1",
            "kind": "send",
            "send": {
                "role": "thermostat",
                "command": "set_temperature",
                "params": {"T": 500.0, "unit": "bad"},
            },
        },
        {
            "id": "s2",
            "kind": "send",
            "send": {"role": "thermostat", "command": "set_temperature", "params": {"T": -5}},
        },
        {
            "id": "s3",
            "kind": "send",
            "send": {"role": "thermostat", "command": "set_temperature", "params": {"unit": 300}},
        },
    ]
    assert codes(check_compatibility(ExperimentDocument.from_tree(p_tree), bound_protocols())) == {
        "experiment.compat_param_type"
    }

    ref = doc.roles[0].protocol
    assert ref.id
    bp = BoundProtocol(thermostat_protocol(), ProtocolRef("other-id", "9.9", "cd" * 32))
    id_issues = check_compatibility(doc, {"thermostat": bp})
    assert {
        "experiment.compat_id",
        "experiment.compat_version",
        "experiment.compat_digest",
    } <= codes(id_issues)
    plain = check_compatibility(doc, {"thermostat": thermostat_protocol()})
    assert not [i for i in plain if i.code.startswith("experiment.compat_")]

    pf = preflight(
        doc,
        protocols=bound_protocols(),
        bindings={"thermostat": "s1", "photometer": "s2"},
        open_sessions={"s1", "s2"},
    )
    assert not [i for i in pf if i.level is Level.ERROR]

    # cover model helper enum branches and tree branches not in worked example
    extra_steps = [
        LogStep(
            id="lg",
            title="t",
            enabled=False,
            on_error=OnError.SKIP,
        ),
        SetStep(id="st_x", variable="i", value="1"),
        WaitFrameStep(
            id="wf2", send=SendSpec(role="thermostat", command="read_temperature"), timeout_ms=50
        ),
        IfStep(id="if2", when="1", then_steps=(), else_steps=()),
        LoopStep(
            id="lp2",
            duration_ms=10,
            until=None,
            on_overrun=OverrunPolicy.STOP,
            index="k",
        ),
    ]
    from protobench.domain.model.experiment import step_from_tree, step_to_tree

    for s in extra_steps:
        assert step_from_tree(step_to_tree(s)) == s


def test_translated_messages_for_all_issues() -> None:
    ru = flat_catalogue("ru")
    en = flat_catalogue("en")
    found: set[str] = set()
    scenarios = [
        validate_static(
            ExperimentDocument(
                id="x", name="x", roles=(Role("r", cleanup=None),), program=(SendStep(id="a"),)
            )
        ),
        check_compatibility(ExperimentDocument.from_tree(base_tree()), {"thermostat": None}),
        preflight(ExperimentDocument(id="x", name="x"), bindings={}),
    ]
    for items in scenarios:
        for i in items:
            for cat in (ru, en):
                assert i.code in cat, i.code
                rendered = cat[i.code].format(**i.arguments())
                assert rendered and "{" not in rendered
            assert "\u0451" not in ru[i.code] and "\u0401" not in ru[i.code]
            found.add(i.code)
    assert all(k.startswith("experiment.") for k in found)


def test_extra_branches_for_model_and_preflight() -> None:
    from protobench.domain.model.experiment import (
        Alignment,
        AlignmentMethod,
        AwaitMode,
        FaultPolicy,
        FaultAction,
        Guard,
        GuardAction,
        Monitor,
        PlotAxis,
        PlotBinding,
        PlotCurve,
        Series,
        SampleTime,
        OnTimeout,
    )

    exp = ExperimentDocument(
        id="full",
        name="Full",
        app_version="1.2.3.4",
        roles=(
            Role(
                "r",
                protocol=ProtocolRef("p", "2.0", "ef" * 32, "p.json"),
                title="T",
                profile="prof.json",
                response_timeout_ms=100,
                sample_time=SampleTime.TX,
                cleanup=None,
            ),
        ),
        variables=(Variable("v", VariableType.FLOAT, None, "K"),),
        series=(Series("s", title="st", unit="u", expression="v * 2", base=""),),
        monitors=(
            Monitor(
                "m", SendSpec(role="r", command="c"), period_ms=50, during_pause=False, max_misses=7
            ),
        ),
        guards=(Guard("g", when="v > 1", action=GuardAction.PAUSE, message="gmsg"),),
        fault_policy=FaultPolicy(FaultAction.STOP, FaultAction.STOP, 5000, 7000, FaultAction.STOP),
        alignment=Alignment(AlignmentMethod.HOLD, max_gap_ms=20, max_row_skew_ms=10),
        plots=(
            PlotBinding(
                "pl",
                x=PlotAxis(time="absolute"),
                y=(PlotCurve("pc", "s", "right"),),
                title="pt",
                alignment=Alignment(AlignmentMethod.NEAREST),
                template="tpl.json",
                style=(("k", "v"),),
            ),
        ),
        program=(
            PromptStep(
                id="pr",
                message="m",
                mode=PromptMode.INPUT,
                variable="v",
                timeout_ms=200,
                on_timeout=OnTimeout.HOLD,
            ),
            SendStep(
                id="sn",
                send=SendSpec(
                    role="r",
                    command="c",
                    override=(("x", {"a": 1}),),
                    await_mode=AwaitMode.NONE,
                    timeout_ms=50,
                ),
            ),
        ),
    )
    # input variable prompt uses declared v; prompt on_timeout HOLD etc roundtrip
    tree = exp.to_tree()
    assert ExperimentDocument.from_tree(tree).to_tree() == tree
    assert exp.plots[0].style_tree() == {"k": "v"}
    # cleanup best case + non-none variable initial allowed
    ct = base_tree()
    ct["roles"][0]["cleanup"]["steps"] = [
        {
            "id": "cv",
            "kind": "send",
            "send": {
                "role": "thermostat",
                "command": "set_temperature",
                "params_expr": {"T": "t_set"},
            },
        }
    ]
    assert "experiment.cleanup_variable" not in codes(
        validate_static(ExperimentDocument.from_tree(ct))
    )
    # compat branches: u8 / bcd / ascii / hex_text / bytes param types and BoundProtocol timeout_ms
    bp = BoundProtocol(thermostat_protocol(), timeout_ms=777)
    assert bp.default_timeout() == 777 and bp.ref is None
    cmds_p = pm.Protocol(
        blocks=(),
        commands=(
            pm.Command(
                id="mix",
                params=(
                    pm.Parameter("a", "u8"),
                    pm.Parameter("b", "bcd"),
                    pm.Parameter("c", "ascii"),
                    pm.Parameter("d", "hex_text"),
                    pm.Parameter("e", "bytes"),
                ),
            ),
        ),
    )
    pt = {
        "id": "x",
        "name": "x",
        "roles": [{"id": "r", "protocol": {"id": "p"}}],
        "program": [
            {
                "id": "ok1",
                "kind": "send",
                "send": {
                    "role": "r",
                    "command": "mix",
                    "params": {"a": 1, "b": 2, "c": "s", "d": "AA", "e": "BB"},
                },
            },
            {
                "id": "bad1",
                "kind": "send",
                "send": {
                    "role": "r",
                    "command": "mix",
                    "params": {"a": -1, "b": "x", "c": 5, "d": 1, "e": True},
                },
            },
        ],
    }
    pi = check_compatibility(ExperimentDocument.from_tree(pt), {"r": BoundProtocol(cmds_p)})
    assert codes(pi) == {"experiment.compat_param_type"}
    assert len(pi) == 5  # each invalid param reported once per path (two paths -> dedupe per path)
