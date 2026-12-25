"""Self-contained helpers for W30 acceptance tests on product world modules."""

from __future__ import annotations

import importlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from protobench.domain.model.experiment import ExperimentDocument
from protobench.domain.model.protocol import Protocol
from protobench.domain.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    TH_PROTOCOL_ID,
    photometer_protocol,
)
from protobench.infrastructure.formats import ExperimentCodec

NS = 1_000_000
MODEL_NOISE_BOUND = 0.002


def _import(name: str) -> Any:
    return importlib.import_module(name)


CODEC = ExperimentCodec(_import)


def load_doc(tree: dict[str, Any], tmp_path: Path | None = None) -> ExperimentDocument:
    """Validate through W24 ``ExperimentCodec`` (and ``Files`` round trip when given a path)."""
    doc = CODEC.validate(tree)
    if tmp_path is None:
        return doc.experiment
    from protobench.infrastructure.formats.files import Files

    files = Files(CODEC, "0.1.0.0")
    path = tmp_path / f"{tree['id']}.json"
    files.save(doc, path)
    return files.read(path).experiment


def base_tree(exp_id: str) -> dict[str, Any]:
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": exp_id,
        "name": exp_id,
        "fault_policy": {
            "on_step_error": "hold",
            "on_disconnect": "hold",
            "reconnect_wait_ms": 100,
            "hold_timeout_ms": 30_000,
            "on_hold_timeout": "stop",
        },
    }


def _cleanup_role(
    rid: str, pid: str, timeout_ms: int, deadline_ms: int, clean_timeout_ms: int
) -> dict[str, Any]:
    return {
        "id": rid,
        "protocol": {"id": pid},
        "response_timeout_ms": timeout_ms,
        "cleanup": {
            "stage": 1,
            "deadline_ms": deadline_ms,
            "steps": [
                {
                    "id": f"c_{rid}_off",
                    "kind": "send",
                    "send": {
                        "role": rid,
                        "command": "lamp_off",
                        "timeout_ms": clean_timeout_ms,
                    },
                }
            ],
        },
    }


def t2_tree(hold_timeout_ms: int = 10_000) -> dict[str, Any]:
    t = base_tree("w30_t2")
    t["roles"] = [_cleanup_role("th", TH_PROTOCOL_ID, 100, 500, 200)]
    t["series"] = [{"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "T"}}]
    t["monitors"] = [
        {
            "id": "m_t",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 80},
            "period_ms": 20,
            "during_pause": True,
            "max_misses": 20,
        }
    ]
    t["fault_policy"]["hold_timeout_ms"] = hold_timeout_ms
    t["program"] = [
        {
            "id": "settle1",
            "kind": "settle",
            "value": "t_series",
            "mode": "within",
            "target": "25.0",
            "tolerance": 0.1,
            "hold_ms": 40,
            "timeout_ms": 200,
            "min_samples": 2,
            "max_gap_ms": 80,
        }
    ]
    return t


def t3_tree(parallel_timeout_ms: int = 1500, measure_timeout_ms: int = 400) -> dict[str, Any]:
    t = base_tree("w30_t3")
    t["fault_policy"]["reconnect_wait_ms"] = 200
    t["roles"] = [
        _cleanup_role("th", TH_PROTOCOL_ID, 200, 1000, 300),
        _cleanup_role("ph", PH_PROTOCOL_ID, measure_timeout_ms, 1000, 300),
    ]
    t["series"] = [{"id": "a_series", "source": {"role": "ph", "command": "measure", "field": "A"}}]
    t["monitors"] = [
        {
            "id": "m_th",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 200},
            "period_ms": 50,
            "during_pause": True,
            "max_misses": 20,
        }
    ]
    t["program"] = [
        {
            "id": "warm",
            "kind": "send",
            "send": {"role": "ph", "command": "start", "timeout_ms": 300},
        },
        {
            "id": "par1",
            "kind": "parallel",
            "join": "all",
            "timeout_ms": parallel_timeout_ms,
            "branches": [
                {
                    "id": "b_ph",
                    "steps": [
                        {
                            "id": "meas",
                            "kind": "send",
                            "send": {
                                "role": "ph",
                                "command": "measure",
                                "timeout_ms": measure_timeout_ms,
                            },
                        },
                        {"id": "rec_row", "kind": "record", "series": ["a_series"]},
                    ],
                },
                {
                    "id": "b_th",
                    "steps": [
                        {
                            "id": "th_set",
                            "kind": "send",
                            "send": {
                                "role": "th",
                                "command": "set_t",
                                "params": {"target": 30},
                                "timeout_ms": 200,
                            },
                        }
                    ],
                },
            ],
        },
    ]
    return t


def t4_tree(hold_timeout_ms: int = 400) -> dict[str, Any]:
    t = base_tree("w30_t4")
    t["fault_policy"]["reconnect_wait_ms"] = 100
    t["fault_policy"]["hold_timeout_ms"] = hold_timeout_ms
    t["roles"] = [
        _cleanup_role("th", TH_PROTOCOL_ID, 100, 300, 150),
        _cleanup_role("ph", PH_PROTOCOL_ID, 300, 200, 150),
    ]
    t["program"] = [
        {
            "id": "m_ph",
            "kind": "send",
            "send": {"role": "ph", "command": "measure", "timeout_ms": 300},
        }
    ]
    return t


def t5_tree(deadline_ms: int = 300) -> dict[str, Any]:
    t = base_tree("w30_t5")
    t["roles"] = [
        _cleanup_role("th", TH_PROTOCOL_ID, 100, deadline_ms, deadline_ms),
        _cleanup_role("ph", PH_PROTOCOL_ID, 100, deadline_ms, 200),
    ]
    t["program"] = [
        {
            "id": "th_heat",
            "kind": "send",
            "send": {"role": "th", "command": "set_t", "params": {"target": 30}, "timeout_ms": 100},
        },
        {
            "id": "ph_start",
            "kind": "send",
            "send": {"role": "ph", "command": "start", "timeout_ms": 100},
        },
    ]
    return t


def t6_tree() -> dict[str, Any]:
    t = base_tree("w30_t6")
    t["roles"] = [
        _cleanup_role("th", TH_PROTOCOL_ID, 200, 1000, 300),
        _cleanup_role("ph", PH_PROTOCOL_ID, 200, 1000, 300),
    ]
    t["series"] = [{"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "T"}}]
    t["monitors"] = [
        {
            "id": "m_th",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 80},
            "period_ms": 30,
            "during_pause": True,
            "max_misses": 20,
        },
        {
            "id": "m_ph",
            "send": {"role": "ph", "command": "read_a", "timeout_ms": 80},
            "period_ms": 40,
            "during_pause": True,
            "max_misses": 20,
        },
    ]
    t["program"] = [
        {
            "id": "st6",
            "kind": "settle",
            "value": "t_series",
            "mode": "within",
            "target": "80.0",
            "tolerance": 0.05,
            "hold_ms": 1000,
            "timeout_ms": 60_000,
            "sample": {"role": "th", "command": "read_t", "timeout_ms": 80},
            "period_ms": 50,
            "min_samples": 3,
        }
    ]
    return t


def t7_tree(count: int = 300) -> dict[str, Any]:
    t = base_tree("w30_t7")
    t["roles"] = [
        {
            "id": "th",
            "protocol": {"id": TH_PROTOCOL_ID},
            "response_timeout_ms": 200,
        }
    ]
    t["series"] = [{"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "T"}}]
    t["monitors"] = [
        {
            "id": "m_t",
            "send": {"role": "th", "command": "read_t", "timeout_ms": 150},
            "period_ms": 250,
            "during_pause": True,
            "max_misses": 20,
        }
    ]
    t["program"] = [
        {
            "id": "loop1",
            "kind": "loop",
            "count": count,
            "period_ms": 1000,
            "on_overrun": "skip",
            "steps": [
                {
                    "id": "loop_set",
                    "kind": "send",
                    "send": {
                        "role": "th",
                        "command": "set_t",
                        "params": {"target": 26},
                        "timeout_ms": 200,
                    },
                },
                {"id": "loop_rec", "kind": "record", "series": ["t_series"]},
            ],
        }
    ]
    return t


def t8_tree(period_ms: int = 100, timeout_ms: int = 60) -> dict[str, Any]:
    t = base_tree("w30_t8")
    t["roles"] = [_cleanup_role("th", TH_PROTOCOL_ID, timeout_ms, 2000, 50)]
    t["series"] = [{"id": "t_series", "source": {"role": "th", "command": "read_t", "field": "T"}}]
    t["monitors"] = [
        {
            "id": "m1",
            "send": {"role": "th", "command": "read_t", "timeout_ms": timeout_ms},
            "period_ms": period_ms,
            "max_misses": 10,
        }
    ]
    t["guards"] = [{"id": "g96", "when": "th.read_t.T >= 96.0", "action": "emergency_stop"}]
    t["program"] = [
        {
            "id": "r_go",
            "kind": "send",
            "send": {"role": "th", "command": "runaway", "timeout_ms": 50},
        },
        {"id": "w_long", "kind": "wait", "duration_ms": 600_000},
    ]
    return t


def t9_tree(measure_timeout_ms: int = 500) -> dict[str, Any]:
    t = base_tree("w30_t9")
    t["roles"] = [_cleanup_role("ph", PH_PROTOCOL_ID, measure_timeout_ms, 1000, 400)]
    t["series"] = [{"id": "a_series", "source": {"role": "ph", "command": "measure", "field": "A"}}]
    t["program"] = [
        {
            "id": "s_start",
            "kind": "send",
            "send": {"role": "ph", "command": "start", "timeout_ms": 300},
        },
        {
            "id": "s_meas",
            "kind": "send",
            "send": {
                "role": "ph",
                "command": "measure",
                "timeout_ms": measure_timeout_ms,
            },
        },
        {"id": "s_rec", "kind": "record", "series": ["a_series"]},
    ]
    return t


def t10_tree() -> dict[str, Any]:
    t = base_tree("w30_t10")
    t["roles"] = [
        _cleanup_role("r1", TH_PROTOCOL_ID, 300, 3000, 200),
        _cleanup_role("r2", TH_PROTOCOL_ID, 300, 3000, 200),
        _cleanup_role("r3", TH_PROTOCOL_ID, 300, 3000, 200),
    ]
    t["program"] = [
        {
            "id": "par",
            "kind": "parallel",
            "join": "all",
            "timeout_ms": 8000,
            "branches": [
                {
                    "id": "b1",
                    "steps": [
                        {
                            "id": "lp1",
                            "kind": "loop",
                            "count": 8,
                            "period_ms": 30,
                            "steps": [
                                {
                                    "id": "s1",
                                    "kind": "send",
                                    "send": {
                                        "role": "r1",
                                        "command": "read_t",
                                        "timeout_ms": 500,
                                    },
                                }
                            ],
                        }
                    ],
                },
                {
                    "id": "b2",
                    "steps": [
                        {
                            "id": "lp2",
                            "kind": "loop",
                            "count": 8,
                            "period_ms": 30,
                            "steps": [
                                {
                                    "id": "s2",
                                    "kind": "send",
                                    "send": {
                                        "role": "r2",
                                        "command": "set_t",
                                        "params": {"target": 30},
                                        "timeout_ms": 500,
                                    },
                                }
                            ],
                        }
                    ],
                },
                {
                    "id": "b3",
                    "steps": [
                        {
                            "id": "lp3",
                            "kind": "loop",
                            "count": 8,
                            "period_ms": 30,
                            "steps": [
                                {
                                    "id": "s3",
                                    "kind": "send",
                                    "send": {
                                        "role": "r3",
                                        "command": "read_t",
                                        "timeout_ms": 500,
                                    },
                                }
                            ],
                        }
                    ],
                },
            ],
        }
    ]
    return t


class RefusedHandle:
    """Incompatible stub handle that must never receive a command on refused rebind."""

    def __init__(self, session_id: str, proto: Protocol) -> None:
        self.session_id = session_id
        self._proto = proto
        self.sent_calls = 0
        self.release_calls = 0

    def protocol(self) -> object:
        return self._proto

    def send(self, *args: Any, **kwargs: Any) -> Any:
        self.sent_calls += 1
        raise AssertionError("refused session must never receive program commands")

    def release(self) -> None:
        self.release_calls += 1


def refused_photometer_protocol() -> Protocol:
    return photometer_protocol("w30_photometer_incompatible", compatible=False)


def is_real_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def num(values: Mapping[str, object], key: str) -> float:
    v = values.get(key)
    assert isinstance(v, (int, float)) and not isinstance(v, bool), (
        f"missing numeric {key}: {values}"
    )
    return float(v)


def emit_evidence(tag: str, payload: Mapping[str, object]) -> None:
    print(f"W30_EVIDENCE {tag} {json.dumps(dict(payload), sort_keys=True)}")


def to_float(value: object) -> float:
    assert isinstance(value, (int, float)) and not isinstance(value, bool), value
    return float(value)
