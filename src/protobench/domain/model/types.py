"""Strict field codecs shared by the builder and the typed hex editor."""

from __future__ import annotations

import math
import re
import struct
from dataclasses import replace
from typing import Never

from protobench.domain.expr import Value
from protobench.domain.expr.functions import ENCODINGS
from protobench.domain.model.layout import MAX_FRAME, Field, Order, TextFormat
from protobench.domain.validation import Issue, issue

_INTEGERS = {f"{s}{n * 8}": n for n in range(1, 9) for s in "ui"}
_FLOATS = {"f32": "f", "f64": "d"}
_REVERSED = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


class Invalid(Exception):
    """Aborts a single build or edit without publishing partial bytes."""

    def __init__(self, problem: Issue):
        super().__init__(problem)
        self.problem = problem


def reject(path: str) -> Never:
    raise Invalid(issue("frame.error.value", path))


def bounded(size: int, path: str, minimum: int = 0, maximum: int = MAX_FRAME) -> int:
    if type(size) is not int or not minimum <= size <= maximum:
        raise Invalid(issue("frame.error.size", path))
    return size


def represent(data: bytes, form: str, path: str) -> bytes:
    if form == "binary":
        bounded(len(data), path)
        return data
    if form not in ("hex_upper", "hex_lower"):
        reject(path)
    bounded(2 * len(data), path)
    digits = data.hex()
    return (digits.upper() if form == "hex_upper" else digits).encode("ascii")


def _integer(f: Field, value: Value) -> bytes:
    n = _INTEGERS[f.type]
    if type(value) is not int:
        reject(f.id)
    signed = f.type.startswith("i")
    if f.sign_magnitude:
        sign = 1 << (8 * n - 1)
        if not signed or abs(value) >= sign:
            reject(f.id)
        value = abs(value) | (sign if value < 0 else 0)
        signed = False
    return value.to_bytes(n, f.byte_order or "big", signed=signed)


def _float_code(f: Field) -> str:
    return ("<" if f.byte_order == "little" else ">") + _FLOATS[f.type]


def _formatted(f: Field, value: Value, fmt: TextFormat) -> bytes:
    width = 0 if fmt.width is None else bounded(fmt.width, f.id, 1)
    precision = fmt.precision
    if precision is not None:
        bounded(precision, f.id)
    if fmt.style == "fixed" and isinstance(value, float):
        p = 6 if precision is None else precision
        if p + (2 if p else 1) > MAX_FRAME:
            reject(f.id)
        text = f"{value:.{p}f}"
    elif fmt.style in ("decimal", "hex_upper", "hex_lower") and type(value) is int:
        code = {"decimal": "d", "hex_upper": "X", "hex_lower": "x"}[fmt.style]
        text = format(value, code).zfill((precision or 1) + int(value < 0))
    else:
        reject(f.id)
    bounded(len(text), f.id, maximum=width or MAX_FRAME)
    return text.zfill(width).encode("ascii")


def _bcd(f: Field, value: Value) -> bytes:
    if type(value) is not int or not 0 <= value < 2**64:
        reject(f.id)
    digits = str(value)
    n = f.size if isinstance(f.size, int) else (len(digits) + 1) // 2
    bounded(n, f.id, 1)
    if len(digits) > 2 * n:
        reject(f.id)
    raw = bytes.fromhex(digits.zfill(n * 2))
    return raw[::-1] if f.byte_order == "little" else raw


def _codec(f: Field, encoding: str) -> str:
    name = "ascii" if f.type == "ascii" else (encoding if f.encoding is None else f.encoding)
    if name not in ENCODINGS:
        reject(f.id)
    return ENCODINGS[name]


def _text(f: Field, value: Value, encoding: str) -> bytes:
    if not isinstance(value, str):
        reject(f.id)
    bounded(len(value), f.id)
    codec = _codec(f, encoding)
    if codec.startswith("utf"):
        bounded(sum(len(c.encode(codec)) for c in value), f.id)
    return value.encode(codec)


def _raw(f: Field, value: Value, encoding: str) -> bytes:
    if f.type in _INTEGERS:
        return _integer(f, value)
    if f.type in _FLOATS:
        if not isinstance(value, float) or not math.isfinite(value):
            reject(f.id)
        return struct.pack(_float_code(f), value)
    if f.type == "bcd":
        return _bcd(f, value)
    if f.type in ("text", "ascii"):
        return _text(f, value, encoding)
    if f.type in ("bytes", "hex_text") and isinstance(value, bytes):
        bounded(len(value), f.id)
        return value
    reject(f.id)


def _field(f: Field, order: Order) -> Field:
    if (
        f.byte_order is not None
        and f.byte_order not in ("big", "little")
        or f.representation not in ("binary", "hex_upper")
        or f.sign_magnitude
        and not f.type.startswith("i")
        or f.table is not None
        and f.type not in _INTEGERS
        or f.encoding is not None
        and f.type != "text"
    ):
        reject(f.id)
    if f.size is not None and f.size != "rest":
        if not isinstance(f.size, int):
            reject(f.id)
        bounded(f.size, f.id, 1)
    return replace(f, byte_order=f.byte_order or order)


def encode(field: Field, value: Value, order: Order = "big", encoding: str = "ascii") -> bytes:
    """Encode a typed value and apply the representation exactly once."""
    f = _field(field, order)
    try:
        raw = _raw(f, value, encoding)
        if f.text_format:
            raw = _formatted(f, value, f.text_format)
        if f.reverse_bits:
            raw = raw.translate(_REVERSED)
        if f.type == "hex_text":
            raw = represent(raw, "hex_upper", f.id)
        if isinstance(f.size, int) and len(raw) != f.size:
            reject(f.id)
        return represent(raw, f.representation, f.id)
    except (ArithmeticError, ValueError, struct.error):
        reject(f.id)


def _unformat(data: bytes, fmt: TextFormat) -> Value:
    if fmt.style == "fixed":
        return float(data)
    return int(data, 10 if fmt.style == "decimal" else 16)


def _read(f: Field, data: bytes, encoding: str) -> Value:
    order = f.byte_order or "big"
    if f.text_format:
        return _unformat(data, f.text_format)
    if f.type in _INTEGERS:
        if len(data) != _INTEGERS[f.type]:
            reject(f.id)
        if f.sign_magnitude:
            return _signed(data, order)
        return int.from_bytes(data, order, signed=f.type.startswith("i"))
    if f.type in _FLOATS:
        return float(struct.unpack(_float_code(f), data)[0])
    if f.type == "bcd":
        digits = (data[::-1] if order == "little" else data).hex().lstrip("0")
        if len(digits) > 20:
            reject(f.id)
        return int(digits or "0")
    if f.type in ("text", "ascii"):
        return data.decode(_codec(f, encoding))
    return data


def _signed(data: bytes, order: Order) -> int:
    sign = 1 << (8 * len(data) - 1)
    value = int.from_bytes(data, order)
    return sign - value if value & sign else value


def _unhex(data: bytes) -> bytes:
    if not re.fullmatch(rb"[0-9A-F]*", data):
        raise ValueError
    return bytes.fromhex(data.decode("ascii"))


def decode(field: Field, data: bytes, order: Order = "big", encoding: str = "ascii") -> Value:
    """An edit must re-encode exactly, including padding, sign and reversed bits."""
    bounded(len(data), field.id)
    f = _field(field, order)
    try:
        raw = _unhex(data) if f.representation == "hex_upper" else data
        if f.type == "hex_text":
            raw = _unhex(raw)
        value = _read(f, raw.translate(_REVERSED) if f.reverse_bits else raw, encoding)
        if encode(f, value, order, encoding) != data:
            reject(f.id)
        return value
    except (ValueError, ArithmeticError, struct.error):
        reject(f.id)
