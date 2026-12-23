"""One resolve-and-build engine shared by preview and real session sends."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from protobench.domain.devices import ChannelKind
from protobench.domain.expr import Value
from protobench.domain.frame.builder import DEFAULT_CONTEXT, Context, BuiltFrame, build
from protobench.domain.model.protocol import Overrides, Protocol
from protobench.domain.resolve.resolver import NO_OVERRIDES, ResolvedCommand, resolve


def build_frame(
    resolved: ResolvedCommand,
    values: Mapping[str, Value] = MappingProxyType({}),
    ctx: Context = DEFAULT_CONTEXT,
    *,
    trace: bool = False,
) -> BuiltFrame:
    return build(resolved, values, ctx, trace=trace)


def resolve_and_build(
    protocol: Protocol,
    command_id: str,
    values: Mapping[str, Value] = MappingProxyType({}),
    ctx: Context = DEFAULT_CONTEXT,
    *,
    send: Overrides = NO_OVERRIDES,
    channel: ChannelKind | None = None,
    variant: str | None = None,
    trace: bool = False,
) -> BuiltFrame:
    resolved = resolve(protocol, command_id, send, channel=channel, variant=variant)
    return build_frame(resolved, values, ctx, trace=trace)
