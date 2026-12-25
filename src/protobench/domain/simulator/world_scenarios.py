"""Canonical W30 world experiment trees (T1 A(T) and PS S5 one-role loop)."""

from __future__ import annotations

from collections.abc import Sequence

from protobench.domain.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    SPECTRO_PROTOCOL_ID,
    TH_PROTOCOL_ID,
)

DEFAULT_SETPOINTS: tuple[float, ...] = (25.0, 35.0, 45.0, 55.0, 65.0)


def t1_experiment_tree(
    setpoints: Sequence[float] = DEFAULT_SETPOINTS,
    *,
    hold_ms: int = 60_000,
    settle_timeout_ms: int = 240_000,
    exchange_timeout_ms: int = 15_000,
    fault_on_step_error: str = "stop",
) -> dict[str, object]:
    program: list[dict[str, object]] = []
    for i, sp in enumerate(setpoints, start=1):
        program.extend(
            [
                {
                    "id": f"s_set_{i}",
                    "kind": "send",
                    "send": {
                        "role": "thermostat",
                        "command": "set_t",
                        "params": {"target": int(round(sp))},
                        "timeout_ms": exchange_timeout_ms,
                    },
                },
                {
                    "id": f"s_settle_{i}",
                    "kind": "settle",
                    "value": "t_series",
                    "mode": "within",
                    "target": f"{sp:.1f}",
                    "tolerance": 0.1,
                    "hold_ms": hold_ms,
                    "timeout_ms": settle_timeout_ms,
                    "sample": {
                        "role": "thermostat",
                        "command": "read_t",
                        "timeout_ms": exchange_timeout_ms,
                    },
                    "period_ms": 1000,
                    "max_gap_ms": exchange_timeout_ms,
                    "min_samples": 3,
                },
                {
                    "id": f"s_read_{i}",
                    "kind": "send",
                    "send": {
                        "role": "thermostat",
                        "command": "read_t",
                        "timeout_ms": exchange_timeout_ms,
                    },
                },
                {
                    "id": f"s_meas_{i}",
                    "kind": "send",
                    "send": {
                        "role": "photometer",
                        "command": "measure",
                        "timeout_ms": exchange_timeout_ms,
                    },
                },
                {
                    "id": f"s_rec_{i}",
                    "kind": "record",
                    "series": ["t_series", "a_series"],
                },
            ]
        )
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "t1_at_curve",
        "name": "T1 absorbance versus temperature",
        "description": "5 temperature steps, settle within 0.1 C, measure, record",
        "roles": [
            {
                "id": "thermostat",
                "title": "Bath thermostat",
                "protocol": {"id": TH_PROTOCOL_ID},
                "response_timeout_ms": exchange_timeout_ms,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 60_000,
                    "steps": [
                        {
                            "id": "c_th_off",
                            "kind": "send",
                            "send": {
                                "role": "thermostat",
                                "command": "lamp_off",
                                "timeout_ms": exchange_timeout_ms,
                            },
                        }
                    ],
                },
            },
            {
                "id": "photometer",
                "title": "Bath photometer",
                "protocol": {"id": PH_PROTOCOL_ID},
                "response_timeout_ms": exchange_timeout_ms,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 60_000,
                    "steps": [
                        {
                            "id": "c_ph_lamp",
                            "kind": "send",
                            "send": {
                                "role": "photometer",
                                "command": "lamp_off",
                                "timeout_ms": exchange_timeout_ms,
                            },
                        }
                    ],
                },
            },
        ],
        "series": [
            {
                "id": "t_series",
                "title": "Bath temperature",
                "unit": "C",
                "source": {"role": "thermostat", "command": "read_t", "field": "T"},
            },
            {
                "id": "a_series",
                "title": "Absorbance",
                "unit": "AU",
                "source": {"role": "photometer", "command": "measure", "field": "A"},
            },
        ],
        "fault_policy": {
            "on_step_error": fault_on_step_error,
            "on_disconnect": "hold",
            "hold_timeout_ms": 30_000,
        },
        "program": program,
    }


def s5_experiment_tree(
    *,
    count: int = 600,
    period_ms: int | None = 1000,
    read_on_error: str = "skip",
    default_on_error: str = "hold",
    timeout_ms: int = 2000,
) -> dict[str, object]:
    loop: dict[str, object] = {
        "id": "s_loop",
        "kind": "loop",
        "count": count,
        "on_overrun": "shift",
        "steps": [
            {
                "id": "s_read",
                "kind": "send",
                "on_error": read_on_error,
                "send": {"role": "meter", "command": "read", "timeout_ms": timeout_ms},
            },
            {"id": "s_rec", "kind": "record", "series": ["i_series"]},
        ],
    }
    if period_ms is not None:
        loop["period_ms"] = period_ms
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "s5_program",
        "name": "S5 lamp and wavelength measurement",
        "description": "Power on, set wavelength, start, read for 10 min",
        "roles": [
            {
                "id": "meter",
                "protocol": {"id": SPECTRO_PROTOCOL_ID, "version": "1.0"},
                "response_timeout_ms": timeout_ms,
                "cleanup": {
                    "stage": 1,
                    "deadline_ms": 5000,
                    "steps": [
                        {
                            "id": "c_lamp_off",
                            "kind": "send",
                            "send": {"role": "meter", "command": "lamp_off"},
                        },
                        {"id": "c_wait", "kind": "wait", "duration_ms": 5},
                        {"id": "c_log", "kind": "log", "message": "lamp off cleanup"},
                    ],
                },
            }
        ],
        "variables": [{"id": "target_wl", "type": "float", "initial": 540.0, "unit": "nm"}],
        "series": [
            {
                "id": "i_series",
                "source": {"role": "meter", "command": "read", "field": "reading"},
            }
        ],
        "fault_policy": {
            "on_step_error": default_on_error,
            "hold_timeout_ms": 30000,
            "on_hold_timeout": "stop",
        },
        "program": [
            {
                "id": "s_power",
                "kind": "send",
                "send": {
                    "role": "meter",
                    "command": "power",
                    "params": {"on": 1},
                    "timeout_ms": timeout_ms,
                },
            },
            {
                "id": "s_set_wl",
                "kind": "send",
                "send": {
                    "role": "meter",
                    "command": "set_wl",
                    "params": {"wl": 540},
                    "timeout_ms": timeout_ms,
                },
            },
            {
                "id": "s_start",
                "kind": "send",
                "send": {
                    "role": "meter",
                    "command": "start",
                    "timeout_ms": timeout_ms,
                },
            },
            loop,
        ],
    }
