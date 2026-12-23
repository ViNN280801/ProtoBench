"""Resolve both frame directions against the same channel, group, command and send."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from types import MappingProxyType
from typing import Protocol as Interface

from protobench.domain.devices import ChannelKind
from protobench.domain.model.layout import (
    MAX_FRAME,
    Block,
    Checksum,
    Code,
    Field,
    Length,
    Payload,
    Repeat,
    SpanRange,
)
from protobench.domain.model.protocol import (
    Command,
    Escaping,
    Overrides,
    Protocol,
    Receive,
    Settings,
    Timing,
    Variant,
)
from protobench.domain.model.rules import ByteRule
from protobench.domain.resolve.layout import Layout, valid_id
from protobench.domain.validation import Issue, issue


@dataclass(frozen=True, slots=True)
class ResolvedCommand:
    """Half-open spans index expanded blocks. Payload covers its children, even if empty."""

    protocol: Protocol
    command: Command
    settings: Settings
    blocks: tuple[Block, ...]
    spans: Mapping[str, tuple[int, int]]
    rules: tuple[ByteRule, ...]
    provenance: Mapping[str, str]
    response: tuple[Block, ...] | None
    alternatives: tuple[tuple[Block, ...], ...]
    issues: tuple[Issue, ...]


class _Named(Interface):
    @property
    def id(self) -> str: ...


def _ids(records: Sequence[_Named], path: str, errors: list[Issue]) -> None:
    ids = {r.id for r in records}
    if len(ids) != len(records) or not all(map(valid_id, ids)):
        errors.append(issue("frame.error.identity", path))


def _select(
    variants: tuple[Variant, ...] | None,
    channel: ChannelKind | None,
    variant: str | None,
    errors: list[Issue],
) -> Overrides:
    if variants is None and variant is None:
        return Overrides()
    _ids(variants or (), "variants", errors)
    kinds: set[ChannelKind] = set()
    selected: list[Overrides] = []
    for candidate in variants or ():
        choices = set(candidate.kinds)
        if (
            not choices
            or len(choices) != len(candidate.kinds)
            or kinds & choices
            or not choices <= set(ChannelKind)
        ):
            errors.append(issue("frame.error.variant", candidate.id))
        kinds.update(choices)
        if channel in choices if channel is not None else variant == candidate.id:
            selected.append(candidate.overrides)
    if len(selected) != 1 or (channel is not None and variant is not None):
        errors.append(issue("frame.error.variant", "variants"))
        return Overrides()
    return selected[0]


def _merge[T: (Timing, Receive, Escaping)](
    base: T, patch: T, path: str, scope: str, origins: dict[str, str]
) -> T:
    changes = {
        f.name: getattr(patch, f.name) for f in fields(patch) if getattr(patch, f.name) is not None
    }
    origins.update({f"{path}.{key}": scope for key in changes})
    return replace(base, **changes)


def _settings(base: Settings, patch: Settings, scope: str, origins: dict[str, str]) -> Settings:
    for key in ("encoding", "byte_order"):
        if getattr(patch, key) is not None:
            origins[key] = scope
    return Settings(
        base.byte_order if patch.byte_order is None else patch.byte_order,
        base.encoding if patch.encoding is None else patch.encoding,
        _merge(base.timing, patch.timing, "timing", scope, origins),
        _merge(base.receive, patch.receive, "receive", scope, origins),
        _merge(base.escaping, patch.escaping, "escaping", scope, origins),
    )


def _range(
    r: SpanRange, spans: Mapping[str, tuple[int, int]], path: str, errors: list[Issue]
) -> None:
    if (
        r.start not in spans
        or r.end not in spans
        or spans[r.start][0] > spans[r.end][1]
        or (r.start != r.end and spans[r.start][0] == spans[r.end][1])
    ):
        errors.append(issue("frame.error.range", path))


def _validate(
    blocks: Sequence[Block], spans: Mapping[str, tuple[int, int]], path: str, errors: list[Issue]
) -> None:
    for index, b in enumerate(blocks):
        here = f"{path}.{b.id}"
        if isinstance(b, (Checksum, Length)):
            _range(b.range, spans, here, errors)
        if isinstance(b, Field) and b.size == "rest" and index + 1 != len(blocks):
            errors.append(issue("frame.error.size", here))
        if b.optional and (
            path == "layout" or (index + 1 < len(blocks) and not blocks[index + 1].optional)
        ):
            errors.append(issue("frame.error.optional", here))


def _payload(
    slot: Payload, command: Command, origins: dict[str, str], errors: list[Issue]
) -> list[Block]:
    children = [c for c in command.payload if c.enabled]
    if slot.representation not in ("binary", "hex_upper"):
        errors.append(issue("frame.error.payload", slot.id))
    for i, child in enumerate(children):
        origins[child.id] = "command"
        if isinstance(child, Payload):
            errors.append(issue("frame.error.payload", child.id))
        if isinstance(child, Repeat):
            errors.append(issue("frame.error.payload", child.id))
            continue
        if slot.representation != "binary":
            if isinstance(child, (Checksum, Length)):
                if (child.form if isinstance(child, Checksum) else child.encoding) != "binary":
                    errors.append(issue("frame.error.payload", child.id))
                origins[f"{child.id}.representation"] = origins.get(
                    f"{slot.id}.representation", origins[slot.id]
                )
            elif child.representation != "binary":
                errors.append(issue("frame.error.payload", child.id))
            else:
                children[i] = replace(child, representation=slot.representation)
                origins[f"{child.id}.representation"] = origins.get(
                    f"{slot.id}.representation", origins[slot.id]
                )
    return children or [slot]


def _expand(
    layout: Layout, command: Command, errors: list[Issue]
) -> tuple[tuple[Block, ...], dict[str, tuple[int, int]]]:
    blocks: list[Block] = []
    spans: dict[str, tuple[int, int]] = {}
    active = [b for b in layout.blocks if b.enabled]
    slots = sum(isinstance(b, Payload) for b in active)
    if slots > 1:
        errors.append(issue("frame.error.payload", "layout"))
    if slots:
        _ids((*layout.blocks, *command.payload), "layout", errors)
    for b in active:
        start = len(blocks)
        if isinstance(b, Payload):
            if b.id not in spans and slots == 1:
                for child in _payload(b, command, layout.provenance, errors):
                    spans[child.id] = (len(blocks), len(blocks) + 1)
                    blocks.append(child)
        else:
            blocks.append(b)
        spans[b.id] = (start, len(blocks))
    if sum(isinstance(b, Code) for b in blocks) > 1:
        errors.append(issue("frame.error.payload", "layout"))
    _validate(active, spans, "layout", errors)
    _validate([c for c in command.payload if c.enabled] if slots else [], spans, "layout", errors)
    return tuple(blocks), spans


class _Resolution:
    def __init__(self, protocol: Protocol, command: Command, errors: list[Issue]):
        self.command = command
        self.errors = errors
        self.layout = Layout(protocol.blocks, "protocol", "layout")
        self.responses = [
            Layout(blocks, "command", "response_layout")
            for blocks in ((command.response,) if command.response is not None else ())
            + command.alternatives
        ]
        self.rules: list[ByteRule] = []
        self.origins: dict[str, str] = {}
        self.settings = Settings(
            "big", "ascii", Timing(500, 0, 0, 0, 0), Receive("none", MAX_FRAME), Escaping(False)
        )
        self.apply("protocol", Overrides(settings=protocol.settings, rules=protocol.rules))

    def apply(self, scope: str, patch: Overrides) -> None:
        self.settings = _settings(self.settings, patch.settings, scope, self.origins)
        if patch.detached_layout is not None:
            self.errors.extend(self.layout.issues)
            self.layout = Layout(patch.detached_layout, scope, "layout")
        self.layout.apply(patch.layout, scope)
        for response in self.responses:
            response.apply(patch.response_layout, scope)
        disabled = set(patch.disable_rules)
        if len(disabled) != len(patch.disable_rules) or disabled - {r.id for r in self.rules}:
            self.errors.append(issue("frame.error.rule", scope))
        self.rules = [r for r in self.rules if r.id not in disabled]
        self.rules.extend(patch.rules)
        _ids(self.rules, scope + ".rules", self.errors)
        self.origins.update({f"rules.{r.id}": scope for r in patch.rules})

    def _timing(self) -> None:
        for field in fields(self.settings.timing):
            value = getattr(self.settings.timing, field.name)
            low = 1 if field.name == "response_timeout_ms" else 0
            high = 100 if field.name == "retries" else 31622400000
            if type(value) is not int or not low <= value <= high:
                self.errors.append(issue("frame.error.value", "timing." + field.name))

    def finish(self, protocol: Protocol) -> ResolvedCommand:
        self._timing()
        self.errors.extend(self.layout.issues)
        blocks, spans = _expand(self.layout, self.command, self.errors)
        if self.settings.escaping.enabled and self.settings.escaping.range is not None:
            _range(self.settings.escaping.range, spans, "escaping.range", self.errors)
        self.origins.update({f"layout.{k}": v for k, v in self.layout.provenance.items()})
        replies: list[tuple[Block, ...]] = []
        for response in self.responses:
            self.errors.extend(response.issues)
            active = tuple(b for b in response.blocks if b.enabled)
            _validate(
                active, {b.id: (i, i + 1) for i, b in enumerate(active)}, "response", self.errors
            )
            replies.append(active)
        return ResolvedCommand(
            protocol,
            self.command,
            self.settings,
            blocks,
            MappingProxyType(spans),
            tuple(self.rules),
            MappingProxyType(self.origins),
            replies.pop(0) if self.command.response is not None else None,
            tuple(replies),
            tuple(self.errors),
        )


NO_OVERRIDES = Overrides()


def resolve(
    protocol: Protocol,
    command_id: str,
    send: Overrides = NO_OVERRIDES,
    *,
    channel: ChannelKind | None = None,
    variant: str | None = None,
) -> ResolvedCommand:
    """Resolve for a channel, or for an explicit offline variant. Keep invalid drafts visible."""
    errors: list[Issue] = []
    _ids(protocol.commands, "commands", errors)
    _ids(protocol.groups, "groups", errors)
    _ids(protocol.tables, "tables", errors)
    command = next((c for c in protocol.commands if c.id == command_id), None)
    if command is None:
        errors.append(issue("frame.error.reference", "commands." + command_id))
        command = Command(command_id)
    _ids(command.params, "params", errors)
    result = _Resolution(protocol, command, errors)
    result.apply("variant", _select(protocol.variants, channel, variant, errors))
    if command.group is not None:
        group = next((g for g in protocol.groups if g.id == command.group), None)
        if group is None:
            errors.append(issue("frame.error.reference", "groups." + command.group))
        else:
            result.apply("group", group.overrides)
    result.apply("command", command.overrides)
    result.apply("send", send)
    return result.finish(protocol)
