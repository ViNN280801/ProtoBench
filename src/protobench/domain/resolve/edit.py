"""Immutable block edits. Retaining the previous draft gives one-step undo."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

from protobench.domain.devices import ChannelKind
from protobench.domain.expr import Value
from protobench.domain.frame.builder import DEFAULT_CONTEXT, BuiltFrame, Context, build
from protobench.domain.frame.values import Values
from protobench.domain.model.layout import (
    Address,
    Block,
    Const,
    Field,
    Insert,
    Operation,
    Payload,
    Raw,
    Remove,
    Set,
    Size,
)
from protobench.domain.model.protocol import Command, Overrides, Protocol
from protobench.domain.model.types import Invalid, bounded, decode, reject
from protobench.domain.resolve.layout import Layout
from protobench.domain.resolve.rename import rename
from protobench.domain.resolve.resolver import resolve


def _reset(op: Operation, block: str, key: str) -> tuple[Operation, ...]:
    if not isinstance(op, Set) or op.block != block:
        return (op,)
    kept = tuple(pair for pair in op.props if pair[0] != key)
    return (replace(op, props=kept),) if kept else ()


@dataclass(frozen=True, slots=True)
class Draft:
    """The selected scope defines both the visible layout and the destination of edits."""

    protocol: Protocol
    command_id: str
    scope: str = "command"
    send: Overrides = Overrides()
    channel: ChannelKind | None = None

    def _command(self) -> Command:
        for c in self.protocol.commands:
            if c.id == self.command_id:
                return c
        reject(self.command_id)

    def _scopes(self) -> dict[str, Overrides]:
        command = self._command()
        scopes = {"protocol": Overrides()}
        for v in self.protocol.variants or ():
            if self.channel in v.kinds:
                scopes["variant"] = v.overrides
        for group in self.protocol.groups:
            if group.id == command.group:
                scopes["group"] = group.overrides
        scopes.update(command=command.overrides, send=self.send)
        if self.scope not in scopes:
            reject(self.scope)
        return scopes

    def _patch(self) -> Overrides:
        return self._scopes()[self.scope]

    def _save(self, patch: Overrides) -> Draft:
        p = self.protocol
        if self.scope == "send":
            return replace(self, send=patch)
        if self.scope == "command":
            commands = tuple(
                replace(c, overrides=patch) if c.id == self.command_id else c for c in p.commands
            )
            return replace(self, protocol=replace(p, commands=commands))
        if self.scope == "group":
            groups = tuple(
                replace(g, overrides=patch) if g.id == self._command().group else g
                for g in p.groups
            )
            return replace(self, protocol=replace(p, groups=groups))
        if self.scope == "variant":
            variants = tuple(
                replace(v, overrides=patch) if self.channel in v.kinds else v
                for v in p.variants or ()
            )
            return replace(self, protocol=replace(p, variants=variants))
        reject(self.scope)

    def frame(self) -> BuiltFrame:
        return build(resolve(self.protocol, self.command_id, self.send, channel=self.channel))

    def _layout(self) -> Layout:
        draft = Layout(self.protocol.blocks, "protocol", "layout")
        for scope, patch in self._scopes().items():
            if patch.detached_layout is not None:
                draft = Layout(patch.detached_layout, scope, "layout")
            draft.apply(patch.layout, scope)
            if draft.issues:
                raise Invalid(draft.issues[0])
            if scope == self.scope:
                break
        return draft

    def layout(self, *, expand_payload: bool = True) -> tuple[Block, ...]:
        """Show command-owned children. Layout operations still address the slot."""
        blocks = tuple(self._layout().blocks)
        if expand_payload and self.scope == "command":
            payload = self._command().payload
            if payload:
                return tuple(
                    child
                    for block in blocks
                    for child in (
                        payload if isinstance(block, Payload) and block.enabled else (block,)
                    )
                )
        return blocks

    def _payload_slot(self, key: str) -> Payload | None:
        if self.scope != "command" or not any(b.id == key for b in self._command().payload):
            return None
        blocks = self.layout(expand_payload=False)
        slots = [b for b in blocks if isinstance(b, Payload) and b.enabled]
        if not slots:
            return None
        if len(slots) != 1 or any(b.id == key for b in blocks):
            reject(key)
        return slots[0]

    def _container(self, key: str) -> tuple[Block, ...]:
        if self._payload_slot(key):
            return self._command().payload
        return self.layout(expand_payload=False)

    def _block(self, key: str) -> Block:
        for block in self._container(key):
            if block.id == key:
                return block
        reject(key)

    def edit_payload(self, *operations: Operation) -> Draft:
        """Commit a single edit to the command's own list, including its first insertion."""
        if self.scope != "command":
            reject(self.scope)
        command = self._command()
        payload = Layout(command.payload, "command", "payload")
        payload.apply(operations, self.scope)
        if payload.issues:
            raise Invalid(payload.issues[0])
        updated = replace(command, payload=tuple(payload.blocks))
        commands = tuple(updated if c.id == command.id else c for c in self.protocol.commands)
        return replace(self, protocol=replace(self.protocol, commands=commands))

    def edit(self, *operations: Operation) -> Draft:
        for op in operations:
            target = op.after if isinstance(op, Insert) else op.block
            if target is not None and self._payload_slot(target):
                return self.edit_payload(*operations)
        patch = self._patch()
        if self.scope != "protocol":
            return self._save(replace(patch, layout=patch.layout + operations))
        layout = Layout(self.protocol.blocks, "protocol", "layout")
        layout.apply(operations, self.scope)
        if layout.issues:
            raise Invalid(layout.issues[0])
        return replace(self, protocol=replace(self.protocol, blocks=tuple(layout.blocks)))

    def _id(self, n: int = 0) -> str:
        used = {op.id for op in self._patch().layout}
        k = 0
        while True:
            k += 1
            if f"edit{k}" not in used:
                if not n:
                    return f"edit{k}"
                n -= 1

    def reset(self, key: str, prop: str) -> Draft:
        patch = self._patch()
        kept = tuple(op for item in patch.layout for op in _reset(item, key, prop))
        return self._save(replace(patch, layout=kept))

    def detach(self) -> Draft:
        return self._save(
            replace(self._patch(), detached_layout=self.layout(expand_payload=False), layout=())
        )

    def split(self, key: str, offset: int, new: str) -> Draft:
        block = self._block(key)
        if not isinstance(block, Const):
            reject(key)
        bounded(offset, key, 1, len(block.data) - 1)
        right = replace(block, id=new, data=block.data[offset:])
        return self.edit(
            Set(self._id(), key, (("data", block.data[:offset]),)), Insert(self._id(1), right, key)
        )

    def merge(self, key: str, right: str) -> Draft:
        a, b = self._block(key), self._block(right)
        layout = self._container(key)
        if (
            b not in layout
            or not isinstance(a, Const)
            or not isinstance(b, Const)
            or layout.index(a) + 1 != layout.index(b)
            or a.representation != b.representation
            or a.enabled != b.enabled
        ):
            reject(key)
        bounded(len(a.data) + len(b.data), key)
        return self.edit(
            Set(self._id(), key, (("data", a.data + b.data),)), Remove(self._id(1), right)
        )

    def resize(self, key: str, size: int, fill: int = 0) -> Draft:
        block = self._block(key)
        if not isinstance(block, Const):
            reject(key)
        bounded(size, key)
        bounded(fill, key, 0, 255)
        data = block.data[:size].ljust(size, bytes([fill]))
        return self.edit(Set(self._id(), key, (("data", data),)))

    def to_raw(self, key: str, data: bytes) -> Draft:
        """Keep the chosen displayed bytes while replacing the child's own codec."""
        bounded(len(data), key)
        slot = self._payload_slot(key)
        if slot and slot.representation != "binary":
            # The parent will still render the new raw block on every build.
            value = decode(Field(key, "bytes", representation=slot.representation), data)
            if not isinstance(value, bytes):
                reject(key)
            data = value
        blocks = self._container(key)
        i = blocks.index(self._block(key))
        after = blocks[i - 1].id if i else None
        raw = Raw(key, data, enabled=blocks[i].enabled)
        return self.edit(Remove(self._id(), key), Insert(self._id(1), raw, after))

    def hex_edit(
        self,
        key: str,
        data: bytes,
        *,
        values: Mapping[str, Value] = MappingProxyType({}),
        ctx: Context = DEFAULT_CONTEXT,
    ) -> Draft:
        block = self._block(key)
        if not isinstance(block, Field):
            reject(key)
        slot = self._payload_slot(key)
        if slot and slot.representation != "binary":
            if block.representation != "binary":
                reject(key)
            block = replace(block, representation=slot.representation)
        settings = self.protocol.settings
        order, encoding = settings.byte_order, settings.encoding
        for scope, patch in self._scopes().items():
            order = patch.settings.byte_order or order
            encoding = patch.settings.encoding or encoding
            if self.scope == scope:
                break
        if isinstance(block.size, Size):
            resolved = resolve(self.protocol, self.command_id, self.send, channel=self.channel)
            settings = replace(
                resolved.settings, byte_order=order or "big", encoding=encoding or "ascii"
            )
            bindings = Values(replace(resolved, settings=settings), values, ctx)
            block = replace(block, size=bindings.size(block.size, key))
        value = decode(block, data, order or "big", encoding or "ascii")
        props = (("value", value), ("param", None), ("expr", None))
        if isinstance(block, Address):
            return self.edit(Set(self._id(), key, (*props, ("source", None))))
        return self.edit(Set(self._id(), key, props))

    def rename(self, old: str, new: str) -> Draft:
        """Renaming a shared block is a document operation across all referencing scopes."""
        owner = "payload" if self._payload_slot(old) else self._layout().provenance.get(old)
        if owner is None:
            reject(old)
        protocol, send = rename(
            self.protocol, self.send, old, new, owner, self._command(), self.channel
        )
        return replace(self, protocol=protocol, send=send)
