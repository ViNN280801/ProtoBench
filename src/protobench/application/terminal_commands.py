"""Preview a protocol request from an ID and an optional JSON object."""

from dataclasses import dataclass
import json
import math
from typing import cast

from protobench.application.frame_engine import build_frame
from protobench.domain.devices import ChannelKind
from protobench.domain.expr import StepCounter, Value
from protobench.domain.frame.values import Context
from protobench.domain.model.protocol import Protocol
from protobench.domain.model.types import Invalid
from protobench.domain.receive import ResponsePlan
from protobench.domain.receive.settings import Compiler
from protobench.domain.resolve.layout import valid_id
from protobench.domain.resolve.resolver import resolve
from protobench.domain.validation import issue


@dataclass(frozen=True, slots=True)
class PreparedCommand:
    command_id: str
    params: dict[str, Value]
    size: int


def _unique_parameters(pairs: list[tuple[str, object]]) -> dict[str, Value]:
    params: dict[str, Value] = {}
    for name, value in pairs:
        if name in params or not isinstance(value, (int, float, str)):
            raise ValueError
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError
        params[name] = value
    return params


def _parse_line(text: str) -> tuple[str, dict[str, Value]]:
    if len(text) > 32767:
        raise ValueError
    parts = text.split(maxsplit=1)
    if not parts or not valid_id(parts[0]):
        raise ValueError
    if len(parts) == 1:
        return parts[0], {}
    obj: object = json.loads(parts[1], object_pairs_hook=_unique_parameters)
    if not isinstance(obj, dict):
        raise ValueError
    return parts[0], cast("dict[str, Value]", obj)


def prepare_command(
    protocol: Protocol, channel: ChannelKind, text: str, *, compiler: Compiler | None = None
) -> PreparedCommand:
    """Check parameters, framing and reply matching without advancing the session counter."""
    try:
        command_id, params = _parse_line(text)
    except (ValueError, RecursionError) as exc:
        raise Invalid(issue("terminal.command_syntax")) from exc
    resolved = resolve(protocol, command_id, channel=channel)
    if resolved.issues:
        raise Invalid(resolved.issues[0])
    if not resolved.command.opens_request:
        raise Invalid(issue("terminal.command_request"))
    try:
        for param in resolved.command.params:
            value = params.get(param.id)
            if param.type in ("bytes", "hex_text") and isinstance(value, str):
                params[param.id] = bytes.fromhex(value)
    except ValueError as exc:
        raise Invalid(issue("frame.error.parameter")) from exc
    built = build_frame(resolved, params, Context(counter=StepCounter(0)))
    if built.issues:
        raise Invalid(built.issues[0])
    if not built.wire:
        raise Invalid(issue("terminal.command_request"))
    ResponsePlan.for_command(resolved, params=params, compiler=compiler)
    return PreparedCommand(command_id, params, len(built.wire))
