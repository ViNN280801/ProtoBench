"""Public Lumex protocol fixtures from published device notes and protocol specs.

Sources (document basenames only, no private pack files):
- Common_Lumex_Application_Layer.md: incoming [instrumentID][messageID] + LE payload.
- SpectrophotometricDetector_SFD.md: address 230 (0xE6), MEASUREMENT_RESULT = 8,
  SET_WORK_MODE [mode:u8], GET/SET_WORK_PARAMETER [unit][param][value], absorbance x0.001.
- Capel.md: ERROR = 17 layout and ERR_GROUP << 8 | code grouping, GET_WORK_PARAMETER param echo.
- RI-201 Communication Protocol (.示差通信协议.md): AZ, SV, PL, RP, TS, DF and ACK/terminators,
  DF,0000000200,000500.000,001600.000 example, scales per model, DF request DF,number<LF>.
- Design decisions: Lumex timeout 500 ms (answer 7), SFD absorbance x0.001 (answer 8).
"""

from functools import partial
import struct
from typing import Any

from protobench import lazy
from protobench.domain.receive.settings import Compiler
from protobench.infrastructure.receive_regex import compile_pattern

SFD_ADDR = 230  # 0xE6
RID_DF_EXAMPLE = b"DF,0000000200,000500.000,001600.000\r\n\x1a"
RID_ACK = b"\x06\r\n\x1a"
RID_AZ_EVENT = b"AZ, 0\r\n\x1a"


def compiler() -> Compiler:
    return partial(compile_pattern, load=lazy.load)


def header(protocol_id: str, name: str) -> dict[str, Any]:
    return {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": {"id": protocol_id, "name": name, "byte_order": "little"},
    }


def sfd_protocol_tree() -> dict[str, Any]:
    ack_header = [{"id": "head", "kind": "const", "bytes": "E6 04"}]
    param_blocks = [
        *ack_header,
        {"id": "unit", "kind": "field", "type": "u8"},
        {"id": "param", "kind": "field", "type": "u8"},
        {
            "id": "value",
            "kind": "field",
            "type": "i16",
            "byte_order": "little",
            "scale": 0.1,
            "unit": "mAU",
        },
    ]
    return {
        **header("lumex-sfd-test", "SFD photometer (public notes)"),
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "addr", "kind": "const", "bytes": "E6"},
                    {"id": "msg", "kind": "code"},
                    {"id": "args", "kind": "payload"},
                ]
            },
            "receive": {"mode": "none"},
            "timing": {"response_timeout_ms": 500, "retries": 0},
        },
        "tables": [
            {
                "id": "sfd_errors",
                "name": "Error codes",
                "entries": [
                    {"id": "ok", "name": "OK", "value": 0},
                    {"id": "bad_cmd", "name": "Invalid command", "value": 257},
                    {"id": "sensor", "name": "Sensor error", "value": 513},
                ],
            }
        ],
        "commands": [
            {
                "id": "silent_read",
                "name": "Silent work parameter read",
                "code": "05",
                "params": [
                    {"id": "unit", "type": "u8", "default": 2},
                    {"id": "param_id", "type": "u8", "default": 3},
                ],
                "payload": [
                    {"id": "unit_in", "kind": "field", "type": "u8", "param": "unit"},
                    {"id": "param_in", "kind": "field", "type": "u8", "param": "param_id"},
                ],
                "overrides": {"settings": {"timing": {"response_timeout_ms": 400, "retries": 0}}},
                "response": {
                    "match": {"mode": "param", "offset": 3, "param": "param_id"},
                    "layout": {
                        "blocks": [
                            {"id": "head", "kind": "const", "bytes": "E6 05"},
                            {"id": "unit", "kind": "field", "type": "u8"},
                            {"id": "param", "kind": "field", "type": "u8"},
                            {"id": "value", "kind": "field", "type": "i16", "byte_order": "little"},
                        ]
                    },
                },
            },
            {
                "id": "set_work_mode",
                "name": "Set work mode",
                "code": "02",
                "params": [{"id": "mode", "type": "u8", "default": 2}],
                "payload": [{"id": "mode", "kind": "field", "type": "u8", "param": "mode"}],
                "response": {
                    "match": {"mode": "fixed", "offset": 0, "bytes": "E6 02"},
                    "layout": {
                        "blocks": [
                            {"id": "head", "kind": "const", "bytes": "E6 02"},
                            {"id": "mode", "kind": "field", "type": "u8", "unit": "mode"},
                        ]
                    },
                },
            },
            {
                "id": "get_work_parameter",
                "name": "Get work parameter",
                "code": "04",
                "params": [
                    {"id": "unit", "type": "u8", "default": 2},
                    {"id": "param_id", "type": "u8", "default": 2},
                ],
                "payload": [
                    {"id": "unit_in", "kind": "field", "type": "u8", "param": "unit"},
                    {"id": "param_in", "kind": "field", "type": "u8", "param": "param_id"},
                ],
                "response": {
                    "match": {"mode": "param", "offset": 3, "param": "param_id"},
                    "layout": {"blocks": param_blocks},
                },
            },
            {
                "id": "measurement_result",
                "name": "Measurement result",
                "direction": "unsolicited",
                "response": {
                    "match": {"mode": "fixed", "offset": 0, "bytes": "E6 08"},
                    "layout": {
                        "blocks": [
                            {"id": "head", "kind": "const", "bytes": "E6 08"},
                            {
                                "id": "time",
                                "kind": "field",
                                "type": "u32",
                                "byte_order": "little",
                                "unit": "ms",
                            },
                            {
                                "id": "absorption",
                                "kind": "field",
                                "type": "i32",
                                "byte_order": "little",
                                "scale": 0.001,
                            },
                            {"id": "photo", "kind": "field", "type": "i32", "byte_order": "little"},
                            {"id": "ref", "kind": "field", "type": "i32", "byte_order": "little"},
                        ]
                    },
                },
            },
            {
                "id": "error_info",
                "name": "Error info",
                "direction": "unsolicited",
                "response": {
                    "match": {"mode": "fixed", "offset": 0, "bytes": "E6 11"},
                    "error_codes": "sfd_errors",
                    "layout": {
                        "blocks": [
                            {"id": "head", "kind": "const", "bytes": "E6 11"},
                            {
                                "id": "code",
                                "kind": "field",
                                "type": "u16",
                                "byte_order": "little",
                                "table": "sfd_errors",
                            },
                            {"id": "severity", "kind": "field", "type": "u8"},
                            {"id": "has_value", "kind": "field", "type": "u8"},
                            {"id": "value", "kind": "field", "type": "i32", "byte_order": "little"},
                        ]
                    },
                },
            },
        ],
    }


def sfd_measure_bytes(abs_raw: int = 12500, t_ms: int = 1000) -> bytes:
    return bytes([SFD_ADDR, 8]) + struct.pack("<Iiii", t_ms, abs_raw, 12000, 11900)


def sfd_param_bytes(param_id: int, value: int, unit: int = 2) -> bytes:
    return bytes([SFD_ADDR, 4, unit, param_id]) + struct.pack("<h", value)


def sfd_mode_bytes(mode: int) -> bytes:
    return bytes([SFD_ADDR, 2, mode])


def sfd_error_bytes(code: int, severity: int = 0) -> bytes:
    return bytes([SFD_ADDR, 17]) + struct.pack("<HBBi", code, severity, 0, 0)


def sfd_device_tree() -> dict[str, Any]:
    return {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": "lumex-sfd-test",
        "rules": [
            {
                "id": "gp",
                "command": "get_work_parameter",
                "params": {"unit": 2, "param_id": 2},
                "values": {"unit": 2, "param": 2, "value": 1234},
                "delay_ms": 20,
            },
            {
                "id": "sm",
                "command": "set_work_mode",
                "params": {"mode": 2},
                "values": {"mode": 2},
                "delay_ms": 10,
            },
            {
                "id": "silent",
                "command": "silent_read",
                "params": {"unit": 2, "param_id": 3},
                "fault": "silence",
            },
        ],
    }


def _ack_response() -> dict[str, Any]:
    return {
        "match": {"mode": "fixed", "offset": 0, "bytes": "06"},
        "layout": {
            "blocks": [
                {"id": "ack", "kind": "const", "bytes": "06"},
                {"id": "tail", "kind": "const", "bytes": "0D 0A 1A"},
            ]
        },
    }


def rid_protocol_tree() -> dict[str, Any]:
    def cmd(
        cid: str,
        code: str,
        param: dict[str, Any] | None = None,
        field: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "id": cid,
            "name": cid.upper(),
            "code": code,
            "params": [param] if param else [],
            "payload": [field] if field else [],
            "response": _ack_response(),
        }

    ts = cmd(
        "ts",
        "54 53 2C",
        {"id": "temp", "type": "u8", "default": 40, "min": 0, "max": 50},
        {
            "id": "temp_f",
            "kind": "field",
            "type": "u8",
            "param": "temp",
            "text_format": {"style": "decimal", "width": 2},
        },
    )
    sv = cmd(
        "sv",
        "53 56 2C",
        {"id": "purge", "type": "u8", "default": 0, "min": 0, "max": 1},
        {
            "id": "purge_f",
            "kind": "field",
            "type": "u8",
            "param": "purge",
            "text_format": {"style": "decimal", "width": 1},
        },
    )
    pl = cmd(
        "pl",
        "50 4C 2C",
        {"id": "sign", "type": "bytes", "default": "2B"},
        {"id": "sign_f", "kind": "field", "type": "bytes", "param": "sign"},
    )
    az = cmd("az", "41 5A")
    rp = cmd(
        "rp",
        "52 50 2C",
        {"id": "rate", "type": "u8", "default": 4, "min": 1, "max": 8},
        {
            "id": "rate_f",
            "kind": "field",
            "type": "u8",
            "param": "rate",
            "text_format": {"style": "decimal", "width": 1},
        },
    )
    df = {
        "id": "df",
        "name": "Collective data",
        "code": "44 46 2C",
        "params": [{"id": "number", "type": "u8", "default": 2, "min": 1, "max": 20}],
        "payload": [
            {
                "id": "num_f",
                "kind": "field",
                "type": "u8",
                "param": "number",
                "text_format": {"style": "decimal", "width": 2},
            }
        ],
        "response": {
            "match": {"mode": "fixed", "offset": 0, "bytes": "44 46 2C"},
            "separator": ",",
            "layout": {
                "blocks": [
                    {"id": "tag", "kind": "field", "type": "ascii", "size": 3, "value": "DF,"},
                    {
                        "id": "count",
                        "kind": "field",
                        "type": "text",
                        "token": 1,
                        "text_parse": "int",
                    },
                    {
                        "id": "d1",
                        "kind": "field",
                        "type": "text",
                        "token": 2,
                        "text_parse": "float",
                        "scale": 2,
                        "unit": "nRIU",
                    },
                    {
                        "id": "d2",
                        "kind": "field",
                        "type": "text",
                        "token": 3,
                        "text_parse": "float",
                        "scale": 2,
                        "unit": "nRIU",
                    },
                ]
            },
        },
    }
    az_done = {
        "id": "az_done",
        "name": "Auto zero completed",
        "direction": "unsolicited",
        "response": {
            "match": {"mode": "fixed", "offset": 0, "bytes": "41 5A 2C 20"},
            "separator": ", ",
            "layout": {
                "blocks": [
                    {"id": "tag", "kind": "field", "type": "text", "token": 0, "value": "AZ"},
                    {
                        "id": "result",
                        "kind": "field",
                        "type": "text",
                        "token": 1,
                        "text_parse": "float",
                    },
                ]
            },
        },
    }
    return {
        **header("wufeng-ex1800-rid-test", "RID RI-201 (public spec)"),
        "protocol": {
            "id": "wufeng-ex1800-rid-test",
            "name": "RID RI-201 (public spec)",
            "byte_order": "big",
            "encoding": "ascii",
        },
        "defaults": {
            "layout": {
                "blocks": [
                    {"id": "code", "kind": "code"},
                    {"id": "args", "kind": "payload"},
                    {"id": "lf", "kind": "const", "bytes": "0A"},
                ]
            },
            "receive": {"mode": "terminator", "terminator": "0D 0A 1A"},
            "timing": {"response_timeout_ms": 500, "retries": 0},
        },
        "commands": [ts, sv, pl, az, rp, df, az_done],
    }


def rid_device_tree() -> dict[str, Any]:
    return {
        "format": "protobench.device",
        "format_version": 1,
        "app": {"version": "1.0.0.0"},
        "protocol": "wufeng-ex1800-rid-test",
        "rules": [
            {"id": "r_ts", "command": "ts", "params": {"temp": 40}, "values": {}, "delay_ms": 5},
            {"id": "r_sv", "command": "sv", "params": {"purge": 1}, "values": {}, "delay_ms": 5},
            {"id": "r_pl", "command": "pl", "params": {"sign": "2B"}, "values": {}, "delay_ms": 5},
            {"id": "r_az", "command": "az", "values": {}, "delay_ms": 5},
            {"id": "r_rp", "command": "rp", "params": {"rate": 4}, "values": {}, "delay_ms": 5},
            # Declarative raw response rule emits the published RI-201 DF wire vector
            # unchanged for the token-based receive layout.
            {
                "id": "r_df",
                "command": "df",
                "params": {"number": 2},
                "fault": "garbage",
                "garbage": RID_DF_EXAMPLE.hex(" ").upper(),
            },
        ],
    }
