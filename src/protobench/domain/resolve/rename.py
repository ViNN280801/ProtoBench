"""Atomic reference rewrites for transmit layout IDs. Response IDs have their own scope."""

from __future__ import annotations

from dataclasses import dataclass, replace

from protobench.domain import expr
from protobench.domain.devices import ChannelKind
from protobench.domain.frame.values import names
from protobench.domain.model.layout import (
    BitField,
    Bits,
    Block,
    Checksum,
    Field,
    Insert,
    Length,
    Move,
    Operation,
    Payload,
    Property,
    Remove,
    Set,
    SpanRange,
    default_escape_bounds,
)
from protobench.domain.model.protocol import Command, Group, Overrides, Protocol, Settings, Variant
from protobench.domain.model.types import Invalid, reject
from protobench.domain.resolve.layout import Layout, valid_id
from protobench.domain.resolve.resolver import ResolvedCommand, resolve


@dataclass(frozen=True, slots=True)
class _Scope:
    """Original effective layout and whether it still contains the selected definition."""

    blocks: tuple[Block, ...]
    escape: SpanRange | None
    active: bool


@dataclass(frozen=True, slots=True)
class _Rename:
    old: str
    new: str

    def key(self, key: str) -> str:
        if self.new == key:
            reject(key)
        return self.new if key == self.old else key

    def span(self, r: SpanRange) -> SpanRange:
        return SpanRange(self.key(r.start), self.key(r.end))

    def formula(self, source: str | None) -> str | None:
        if source is None or "blk." not in source:
            return source
        try:
            refs = sorted(names(expr.parse(source)), key=lambda n: n.start, reverse=True)
            for ref in refs:
                if ref.name == "blk." + self.old:
                    target = "blk." + self.new
                    parsed = expr.parse(target)
                    if not any(n.name == target for n in names(parsed)):
                        reject(self.new)
                    source = source[: ref.start] + target + source[ref.end :]
            expr.parse(source)
            return source
        except expr.ExprError as exc:
            raise Invalid(exc.to_issue(self.old)) from exc

    def bits(self, fields: tuple[BitField, ...]) -> tuple[BitField, ...]:
        return tuple(replace(f, expr=self.formula(f.expr)) for f in fields)

    def block(self, b: Block) -> Block:
        return self.references(replace(b, id=self.key(b.id)))

    def references(self, b: Block) -> Block:
        if isinstance(b, (Checksum, Length)):
            return replace(b, range=self.span(b.range))
        if isinstance(b, Field):
            return replace(b, expr=self.formula(b.expr))
        if isinstance(b, Bits):
            return replace(b, fields=self.bits(b.fields))
        return b

    def setting(self, s: Settings) -> Settings:
        r = s.escaping.range
        return replace(s, escaping=replace(s.escaping, range=self.span(r))) if r else s

    def prop(self, k: str, v: Property) -> Property:
        if isinstance(v, SpanRange):
            return self.span(v)
        if isinstance(v, tuple):
            return self.bits(v)
        if k == "expr" and isinstance(v, str):
            return self.formula(v)
        return v

    def operation(self, op: Operation, active: bool, defines: bool, refs: bool) -> Operation:
        # Targets and anchors bind at the operation. Range and expression references
        # bind to the resulting layout, even when they point to a later insertion.
        if isinstance(op, (Insert, Move)) and active and op.after is not None:
            op = replace(op, after=self.key(op.after))
        if isinstance(op, Insert):
            block = replace(op.block, id=self.new) if defines else op.block
            return replace(op, block=self.references(block) if refs else block)
        if active:
            op = replace(op, block=self.key(op.block))
        if isinstance(op, Set) and refs:
            return replace(op, props=tuple((k, self.prop(k, v)) for k, v in op.props))
        return op

    def patch(self, parent: _Scope, p: Overrides, defines: bool) -> tuple[_Scope, Overrides]:
        detached = p.detached_layout
        if detached is None and not p.layout:
            if p.settings.escaping.range is None:
                return parent, p
            settings = self.setting(p.settings) if parent.active else p.settings
            return replace(parent, escape=p.settings.escaping.range), replace(p, settings=settings)
        start = parent.blocks if detached is None else detached
        original = Layout(start, "base", "layout")
        original.apply(p.layout, "local")
        # Only the last introduction of this ID can own it at the selected scope.
        insertion = next(
            (
                op
                for op in reversed(p.layout)
                if defines and isinstance(op, Insert) and op.block.id == self.old
            ),
            None,
        )
        active = parent.active if detached is None else defines and insertion is None
        final = (
            defines
            or active
            and not any(isinstance(op, Remove) and op.block == self.old for op in p.layout)
        )
        scope = _Scope(tuple(original.blocks), p.settings.escaping.range or parent.escape, final)
        if not parent.active and not defines:
            return scope, p

        base = tuple(map(self.block, start)) if active else start
        ops: list[Operation] = []
        for op in p.layout:
            ops.append(self.operation(op, active, op is insertion, final))
            if isinstance(op, Remove) and op.block == self.old:
                active = False
            elif op is insertion:
                active = True

        # Check intermediate collisions as well as inherited references that would
        # silently bind to a replacement with the same spelling.
        updated = Layout(base, "base", "layout")
        updated.apply(tuple(ops), "local")
        expected = tuple(map(self.block, scope.blocks)) if final else scope.blocks
        if updated.issues or tuple(updated.blocks) != expected:
            reject(self.new)
        settings = self.setting(p.settings) if final else p.settings
        if parent.active != final and not settings.escaping.range and parent.escape:
            # Settings outlive a detached layout. Pin the local range only when
            # the inherited range would now name a different block.
            r = self.span(parent.escape)
            if r != parent.escape:
                local = r if final else parent.escape
                settings = replace(settings, escaping=replace(settings.escaping, range=local))
        return scope, replace(
            p,
            settings=settings,
            detached_layout=None if detached is None else base,
            layout=tuple(ops),
        )

    def payload(self, scope: _Scope, command: Command) -> tuple[Block, ...] | None:
        if not command.payload or not any(
            isinstance(b, Payload) and b.enabled for b in scope.blocks
        ):
            return None
        if not scope.active:
            return command.payload
        if any(b.id in (self.old, self.new) for b in command.payload):
            reject(self.new)
        return tuple(map(self.references, command.payload))

    def _local_references(self, patch: Overrides, scope: _Scope) -> Overrides:
        """Patch targets are pre-expansion IDs. Only values can refer to payload children."""
        if not any(isinstance(b, Payload) and b.enabled for b in scope.blocks):
            return patch
        if any(b.id in (self.old, self.new) for b in scope.blocks):
            reject(self.new)
        detached = patch.detached_layout
        return replace(
            patch,
            settings=self.setting(patch.settings),
            detached_layout=None if detached is None else tuple(map(self.references, detached)),
            layout=tuple(self.operation(op, False, False, True) for op in patch.layout),
        )

    def _payload_references(self, parent: _Scope, scope: _Scope, patch: Overrides) -> Overrides:
        """Shadow inherited references locally so sibling commands keep their payload IDs."""
        if not any(isinstance(b, Payload) and b.enabled for b in scope.blocks):
            return patch
        local = self._local_references(patch, scope)
        rewritten, _ = self.patch(parent, local, False)
        changes: list[Operation] = []
        used = {op.id for op in local.layout}
        n = 0
        for before, after in zip(scope.blocks, rewritten.blocks, strict=True):
            expected = self.references(before)
            if expected == after:
                continue
            prop: tuple[str, Property]
            if isinstance(expected, (Length, Checksum)):
                prop = ("range", expected.range)
            elif isinstance(expected, Bits):
                prop = ("fields", expected.fields)
            elif isinstance(expected, Field):
                prop = ("expr", expected.expr)
            else:
                reject(before.id)
            while f"rename{n}" in used:
                n += 1
            changes.append(Set(f"rename{n}", before.id, (prop,)))
            n += 1
        settings = local.settings
        if scope.escape and self.span(scope.escape) != rewritten.escape:
            settings = replace(
                settings, escaping=replace(settings.escaping, range=self.span(scope.escape))
            )
        return replace(local, layout=local.layout + tuple(changes), settings=settings)

    def descendants(
        self,
        protocol: Protocol,
        base: _Scope,
        owner: str,
        selected: Command,
        send: Overrides | None,
    ) -> tuple[tuple[Group, ...], tuple[Command, ...], Overrides | None]:
        scopes: dict[str, _Scope] = {}
        groups: list[Group] = []
        commands: list[Command] = []
        for group in protocol.groups:
            scope, patch = self.patch(
                base, group.overrides, owner == "group" and group.id == selected.group
            )
            scopes[group.id] = scope
            groups.append(replace(group, overrides=patch))
        for command in protocol.commands:
            parent = base if command.group is None else scopes.get(command.group, base)
            scope, patch = self.patch(
                parent, command.overrides, owner == "command" and command.id == selected.id
            )
            if owner == "payload" and command.id == selected.id:
                patch = self._payload_references(parent, scope, patch)
                children = tuple(map(self.block, command.payload))
                if send is not None:
                    sent, _ = self.patch(scope, send, False)
                    send = self._local_references(send, sent)
                    if not any(isinstance(b, Payload) and b.enabled for b in sent.blocks):
                        # A send may drop the slot or detach. Its independent IDs
                        # must not inherit the command's renamed references.
                        updated, _ = self.patch(parent, patch, False)
                        checked, _ = self.patch(updated, send, False)
                        if checked.blocks != sent.blocks:
                            reject(self.old)
                        if checked.escape != sent.escape:
                            escaping = replace(send.settings.escaping, range=sent.escape)
                            send = replace(send, settings=replace(send.settings, escaping=escaping))
                commands.append(replace(command, overrides=patch, payload=children))
                continue
            payload = self.payload(scope, command)
            if command.id == selected.id and send is not None:
                sent, send = self.patch(scope, send, owner == "send")
                if sent.active != scope.active or sent.blocks is not scope.blocks:
                    sent_payload = self.payload(sent, command)
                    if payload is not None and sent_payload is not None and sent_payload != payload:
                        reject(self.old)
                    payload = payload or sent_payload
            commands.append(replace(command, overrides=patch, payload=payload or command.payload))
        return tuple(groups), tuple(commands), send


def rename(
    protocol: Protocol,
    send: Overrides,
    old: str,
    new: str,
    owner: str,
    command: Command,
    channel: ChannelKind | None,
) -> tuple[Protocol, Overrides]:
    if not valid_id(new) or not valid_id(old):
        reject(new)
    original_send = send
    r = _Rename(old, new)
    base = _Scope(protocol.blocks, protocol.settings.escaping.range, owner == "protocol")
    blocks = tuple(map(r.block, base.blocks)) if base.active else base.blocks
    settings = r.setting(protocol.settings) if base.active else protocol.settings
    variants = protocol.variants
    groups, commands = protocol.groups, protocol.commands
    if variants:
        changed: list[Variant] = []
        shared = None
        for variant in variants:
            selected = channel in variant.kinds
            scope, patch = r.patch(base, variant.overrides, owner == "variant" and selected)
            changed.append(replace(variant, overrides=patch))
            groups, commands, local = r.descendants(
                protocol, scope, owner, command, send if selected else None
            )
            if shared is not None and shared != (groups, commands):
                # A shared patch cannot have two spellings on different channels.
                reject(old)
            shared = groups, commands
            if local is not None:
                send = local
        variants = tuple(changed)
    else:
        groups, commands, local = r.descendants(protocol, base, owner, command, send)
        if local is not None:
            send = local
    result = replace(
        protocol,
        blocks=blocks,
        settings=settings,
        variants=variants,
        groups=groups,
        commands=commands,
    )
    if {old, new} & {"prefix", "suffix"}:
        # A role change under implicit escaping could alter the wire. Compare
        # resolved positions, including payload expansion and send-only moves.
        choices = tuple(v.id for v in variants) if variants else (None,)
        for choice in choices:
            for c in protocol.commands:
                before = resolve(protocol, c.id, variant=choice)
                after = resolve(result, c.id, variant=choice)
                _check_boundary(before, after, old)
        _check_boundary(
            resolve(protocol, command.id, original_send, channel=channel),
            resolve(result, command.id, send, channel=channel),
            old,
        )
    return result, send


def _check_boundary(before: ResolvedCommand, after: ResolvedCommand, old: str) -> None:
    options = before.settings.escaping
    if options.enabled and options.range is None:
        if default_escape_bounds(before.blocks) != default_escape_bounds(after.blocks):
            reject(old)
