"""Build a bounded set of request and response samples at explicit bind time."""

from collections.abc import Callable
from dataclasses import replace
from typing import Literal

from protobench.domain.devices import ChannelKind
from protobench.domain.expr import Value
from protobench.domain.formats.descriptors import Tree
from protobench.domain.formats.document import FormatError, fail
from protobench.domain.formats.project import literal
from protobench.domain.frame.builder import Context, build
from protobench.domain.frame.values import Values
from protobench.domain.model.layout import Address, BitField, Bits, Block, Checksum, Const, Field
from protobench.domain.model.protocol import Protocol
from protobench.domain.model.rules import SetByte
from protobench.domain.model.types import Invalid
from protobench.domain.receive import Deframer, Received, ReceivePlan
from protobench.domain.receive.settings import Compiler
from protobench.domain.resolve.resolver import ResolvedCommand, resolve
from protobench.domain.simulator.device import MAX_IO, Faults
from protobench.domain.simulator.protocol import ProtocolDevice, Reply, Responses

_MS = 1_000_000


def link_faults(link: Tree) -> Faults:
    return Faults(
        link.get("stall_until_ms", 0) * _MS,
        link.get("late_ms", 0) * _MS,
        link.get("chunk_size", MAX_IO),
        link.get("gap_ms", 0) * _MS,
        link.get("up_ms", 0) * _MS,
        link.get("down_ms", 0) * _MS,
    )


def _unbound(field: Field | BitField) -> bool:
    if isinstance(field, Address) and field.source:
        return False
    return field.expr is None and field.param is None and field.value is None


def _omittable(block: Block) -> bool:
    if not block.optional:
        return False
    if isinstance(block, Field):
        return _unbound(block)
    return isinstance(block, Bits) and all(_unbound(f) for f in block.fields)


def _assignment(path: str, rule: Tree, key: str) -> str:
    for source in ("values_expr", "values"):
        if key in rule.get(source, {}):
            return f"{path}.{source}.{key}"
    return path


def _response_blocks(blocks: tuple[Block, ...], rule: Tree, path: str) -> tuple[Block, ...]:
    values = rule.get("values", {})
    expressions = rule.get("values_expr", {})
    remaining = set(values) | set(expressions)

    def assign[T: (Field, BitField)](field: T) -> T:
        key = field.id
        if key not in values and key not in expressions:
            return field
        if key not in remaining or not _unbound(field):
            fail(_assignment(path, rule, key), "formats.duplicate")
        remaining.remove(key)
        if key in expressions:
            return replace(field, expr=expressions[key])
        kind = field.type if isinstance(field, Field) else "int"
        return replace(field, value=literal(values[key], kind, path + ".values." + key))

    result: list[Block] = []
    for b in blocks:
        if isinstance(b, Field):
            b = assign(b)
        elif isinstance(b, Bits):
            b = replace(b, fields=tuple(assign(f) for f in b.fields))
        result.append(b)
    if remaining:
        fail(_assignment(path, rule, min(remaining)), "frame.error.reference")
    # Preserve range endpoints and escape boundaries as zero-width spans in
    # the builder. Only a contiguous unassigned suffix may disappear. The
    # original receive plan still checks required references and wire sizes.
    for i in reversed(range(len(result))):
        if not _omittable(result[i]):
            break
        result[i] = Const(result[i].id, b"")
    return tuple(result)


def _check(plan: ReceivePlan, wire: bytes, path: str) -> Received:
    parser = Deframer(plan)
    frames: list[Received] = []
    # A misplaced one-byte delimiter can split a sample into thousands of
    # expensive decodes. Stop at the first premature boundary.
    for i in range(0, len(wire), 128):
        end = i + 128
        frames.extend(parser.feed(wire[i:end], 0, complete=end >= len(wire)))
        if frames and end < len(wire):
            fail(path, "frame.error.value")
    if parser.due_ns is not None:
        frames.extend(parser.poll(parser.due_ns))
    if len(frames) != 1 or not frames[0].matches or frames[0].wire != wire:
        fail(path, "frame.error.value")
    return frames[0]


def _corruption(frame: Received, blocks: tuple[Block, ...], path: str) -> SetByte:
    offset = 0
    for b, item in zip(blocks, frame.blocks, strict=False):
        if isinstance(b, Checksum):
            value = item.raw[0] ^ 1
            if b.form != "binary":
                value = ord("0") if item.raw[0] != ord("0") else ord("1")
            return SetByte("corrupt", offset, value, stage="framed")
        offset += len(item.raw)
    fail(path + ".fault", "frame.error.reference")


class _Sample:
    def __init__(self, resolved: ResolvedCommand, rule: Tree):
        self.path = f"rules[{rule['id']}]"
        self.resolved = resolved
        self.rule = rule
        types = {p.id: p.type for p in resolved.command.params}
        supplied = rule.get("params", {})
        if supplied.keys() - types.keys():
            fail(self.path + ".params", "frame.error.parameter")
        self.params: dict[str, Value] = {
            k: literal(v, types[k], self.path + ".params." + k) for k, v in supplied.items()
        }
        self.context = Context(address=self._address())

    def _address(self) -> Value | None:
        if "address" not in self.rule:
            return None
        blocks = self.resolved.blocks + (self.resolved.response or ())
        types = {b.type for b in blocks if isinstance(b, Address) and b.source == "session"}
        if not types or types & {"bytes", "hex_text"} and types - {"bytes", "hex_text"}:
            fail(self.path + ".address", "frame.error.reference")
        result: Value = literal(self.rule["address"], next(iter(types)), self.path + ".address")
        return result

    def _location(self, key: str, blocks: tuple[Block, ...], *, reply: bool) -> str:
        # Parameter and block IDs may coincide. On a failed request, check
        # whether the builder rejected the parameter before encoding any block.
        if not reply and any(p.id == key for p in self.resolved.command.params):
            try:
                Values(self.resolved, self.params, self.context)
            except Invalid:
                return f"{self.path}.params.{key}" if key in self.params else self.path
        # A bare issue ID does not distinguish a block from a bit component
        # or components in separate blocks. Only attribute a unique match.
        matches: list[Block | BitField] = []
        for block in blocks:
            if block.id == key:
                matches.append(block)
            if isinstance(block, Bits):
                matches.extend(field for field in block.fields if field.id == key)
        if len(matches) != 1:
            return self.path
        source = matches[0]
        if isinstance(source, Address) and source.source == "session":
            return self.path + ".address" if "address" in self.rule else self.path
        if isinstance(source, (Field, BitField)) and source.param in self.params:
            return f"{self.path}.params.{source.param}"
        return _assignment(self.path, self.rule, key) if reply else self.path

    def _wire(self, resolved: ResolvedCommand, ctx: Context, *, reply: bool) -> bytes:
        frame = build(resolved, self.params, ctx)
        if frame.issues:
            problem = frame.issues[0]
            path = self._location(problem.path, resolved.blocks, reply=reply)
            raise FormatError(replace(problem, path=path))
        if not frame.wire:
            fail(self.path, "frame.error.size")
        return frame.wire

    def request(self) -> bytes:
        return self._wire(self.resolved, self.context, reply=False)

    def response(self, match: Literal["echo", "next"], compiler: Compiler) -> bytes:
        fault = self.rule.get("fault")
        if fault == "silence":
            return b""
        if fault == "garbage":
            return bytes.fromhex(self.rule["garbage"])
        try:
            plan = ReceivePlan.for_command(
                self.resolved, match=match, message=True, compiler=compiler
            )
        except Invalid as exc:
            raise FormatError(exc.problem) from exc
        blocks = _response_blocks(self.resolved.response or (), self.rule, self.path)
        # These are already resolved response blocks. Applying request overrides
        # a second time would corrupt channel-specific representations.
        response = replace(
            self.resolved,
            blocks=blocks,
            spans={b.id: (i, i + 1) for i, b in enumerate(blocks)},
            rules=(),
            provenance={},
        )
        ctx = replace(self.context, now_ms=self.rule.get("after_ms", 0))
        wire = self._wire(response, ctx, reply=True)
        checked = _check(plan, wire, self.path)
        if fault == "wrong_checksum":
            edit = _corruption(checked, blocks, self.path)
            response = replace(response, rules=(edit,))
            wire = self._wire(response, ctx, reply=True)
        return wire


def compile_device(
    tree: Tree,
    protocol: Protocol,
    metadata: Tree,
    channel: ChannelKind,
    compiler: Compiler,
    check_time: Callable[[], None],
) -> ProtocolDevice:
    commands = {c["id"]: c for c in metadata["commands"] if c.get("direction") != "unsolicited"}
    responses: Responses = {}
    initial = tree.get("initial_state", "start")
    remaining = 4 * MAX_IO
    owners: dict[bytes, str] = {}
    for rule in tree["rules"]:
        check_time()
        path = f"rules[{rule['id']}]"
        command = rule["command"]
        if command not in commands:
            fail(path + ".command", "frame.error.reference")
        resolved = resolve(protocol, command, channel=channel)
        if resolved.issues:
            raise FormatError(resolved.issues[0])
        sample = _Sample(resolved, rule)
        request = sample.request()
        choices = responses.setdefault((request, rule.get("state", initial)), {})
        threshold = rule.get("after_ms", 0) * _MS
        if threshold in choices or owners.setdefault(request, command) != command:
            fail(path, "formats.duplicate")
        match = commands[command].get("response", {}).get("match", {}).get("mode", "next")
        answer = sample.response(match, compiler)
        count = rule.get("count", 1)
        remaining -= len(request) + len(answer)
        if remaining < 0 or len(answer) * count > MAX_IO:
            fail(path, "formats.limit")
        choices[threshold] = Reply(
            answer, rule.get("delay_ms", 0) * _MS, count, rule.get("next_state")
        )
    device = ProtocolDevice(responses, initial)
    if channel == ChannelKind.UDP:
        device.validate_datagram()
    check_time()
    return device
