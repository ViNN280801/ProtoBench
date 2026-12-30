"""Declarative wire protocols and optical model for the shared simulator world (W30)."""

from __future__ import annotations

from typing import Any

from protobench_storage.formats.project import Projection
from protobench_frames.model.protocol import Protocol

TH_PROTOCOL_ID = "w30_thermostat"
PH_PROTOCOL_ID = "w30_photometer"
SPECTRO_PROTOCOL_ID = "spectro_demo"

THERMOSTAT_CODES: dict[int, str] = {
    0x10: "set_t",
    0x11: "runaway",
    0x20: "read_t",
    0x30: "lamp_off",
}
THERMOSTAT_REQ_LEN: dict[int, int] = {0x10: 3, 0x11: 1, 0x20: 1, 0x30: 1}

PHOTOMETER_CODES: dict[int, str] = {
    0x10: "start",
    0x13: "lamp_off",
    0x20: "measure",
    0x21: "read_a",
}
PHOTOMETER_REQ_LEN: dict[int, int] = {0x10: 1, 0x13: 1, 0x20: 1, 0x21: 1}

SPECTRO_CODES: dict[int, str] = {
    0x10: "power",
    0x11: "set_wl",
    0x12: "start",
    0x13: "lamp_off",
    0x20: "read",
}
SPECTRO_REQ_LEN: dict[int, int] = {0x10: 2, 0x11: 3, 0x12: 1, 0x13: 1, 0x20: 1}


def model_absorbance(temp_c: float) -> float:
    """Reference bath absorbance curve A(T) (ES 11.1, 0.18 + 0.012*T + 0.0001*(T-40)^2)."""
    return 0.18 + 0.012 * temp_c + 0.0001 * (temp_c - 40.0) * (temp_c - 40.0)


def _float_response(field_name: str) -> dict[str, Any]:
    return {
        "match": {"mode": "echo"},
        "layout": {
            "blocks": [
                {"id": "rc", "kind": "code"},
                {"id": field_name, "kind": "field", "type": "f32"},
                {"id": "status", "kind": "field", "type": "u8"},
            ]
        },
    }


def _int_response(field_name: str) -> dict[str, Any]:
    return {
        "match": {"mode": "echo"},
        "layout": {
            "blocks": [
                {"id": "rc", "kind": "code"},
                {"id": field_name, "kind": "field", "type": "u16"},
                {"id": "status", "kind": "field", "type": "u8"},
            ]
        },
    }


def _base_tree(
    protocol_id: str, name: str, receive_size: int, timeout_ms: int, commands: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "protocol": {"id": protocol_id, "name": name},
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "cmd", "kind": "code"},
                    {"id": "body", "kind": "payload"},
                ]
            },
            "receive": {"mode": "fixed", "size": receive_size},
            "timing": {"response_timeout_ms": timeout_ms, "retries": 0},
            "byte_order": "big",
        },
        "commands": commands,
    }


def thermostat_protocol_tree(protocol_id: str = TH_PROTOCOL_ID) -> dict[str, Any]:
    return _base_tree(
        protocol_id,
        "W30 world thermostat",
        6,
        500,
        [
            {
                "id": "set_t",
                "name": "Set bath temperature",
                "code": "10",
                "params": [{"id": "target", "type": "u16", "default": 25}],
                "payload": [{"id": "t_b", "kind": "field", "param": "target", "type": "u16"}],
                "response": _float_response("T"),
            },
            {
                "id": "read_t",
                "name": "Read bath temperature",
                "code": "20",
                "response": _float_response("T"),
            },
            {
                "id": "lamp_off",
                "name": "Thermostat safe off",
                "code": "30",
                "response": _float_response("T"),
            },
            {
                "id": "runaway",
                "name": "Start runaway ramp",
                "code": "11",
                "response": _float_response("T"),
            },
        ],
    )


def photometer_protocol_tree(
    protocol_id: str = PH_PROTOCOL_ID, *, compatible: bool = True
) -> dict[str, Any]:
    commands: list[dict[str, Any]] = [
        {
            "id": "start",
            "name": "Start measurement",
            "code": "10",
            "response": _float_response("A"),
        },
        {
            "id": "lamp_off",
            "name": "Photometer lamp off",
            "code": "13",
            "response": _float_response("A"),
        },
    ]
    if compatible:
        commands.append(
            {
                "id": "measure",
                "name": "Measure absorbance",
                "code": "20",
                "response": _float_response("A"),
            }
        )
        commands.append(
            {
                "id": "read_a",
                "name": "Read absorbance",
                "code": "21",
                "response": _float_response("A"),
            }
        )
    else:
        commands.append(
            {
                "id": "probe_only",
                "name": "Foreign probe",
                "code": "22",
                "response": _float_response("A"),
            }
        )
    return _base_tree(protocol_id, "W30 world photometer", 6, 500, commands)


def spectro_protocol_tree(protocol_id: str = SPECTRO_PROTOCOL_ID) -> dict[str, Any]:
    return _base_tree(
        protocol_id,
        "Spectrophotometer demo",
        4,
        2000,
        [
            {
                "id": "power",
                "name": "Power lamp",
                "code": "10",
                "params": [{"id": "on", "type": "u8", "default": 1}],
                "payload": [{"id": "on_b", "kind": "field", "param": "on", "type": "u8"}],
                "response": _int_response("reading"),
            },
            {
                "id": "set_wl",
                "name": "Set wavelength",
                "code": "11",
                "params": [{"id": "wl", "type": "u16", "default": 540}],
                "payload": [{"id": "wl_b", "kind": "field", "param": "wl", "type": "u16"}],
                "response": _int_response("reading"),
            },
            {
                "id": "start",
                "name": "Start measurement",
                "code": "12",
                "response": _int_response("reading"),
            },
            {
                "id": "read",
                "name": "Read intensity",
                "code": "20",
                "response": _int_response("reading"),
            },
            {
                "id": "lamp_off",
                "name": "Lamp off",
                "code": "13",
                "response": _int_response("reading"),
            },
        ],
    )


def _load(tree: dict[str, Any]) -> Protocol:
    return Projection().project(tree)


def thermostat_protocol(protocol_id: str = TH_PROTOCOL_ID) -> Protocol:
    return _load(thermostat_protocol_tree(protocol_id))


def photometer_protocol(protocol_id: str = PH_PROTOCOL_ID, *, compatible: bool = True) -> Protocol:
    return _load(photometer_protocol_tree(protocol_id, compatible=compatible))


def spectro_protocol(protocol_id: str = SPECTRO_PROTOCOL_ID) -> Protocol:
    return _load(spectro_protocol_tree(protocol_id))
