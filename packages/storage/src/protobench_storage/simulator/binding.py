"""Build a bounded set of request and response samples at explicit bind time."""

from collections.abc import Callable
from dataclasses import replace
from typing import Literal, cast

from protobench_frames import expr
from protobench_core import ChannelKind
from protobench_frames.expr import Value
from protobench_storage.formats.descriptors import Tree
from protobench_storage.formats.document import FormatError, fail
from protobench_storage.formats.project import literal
from protobench_frames.frame.builder import Context, build
from protobench_frames.frame.values import Values
from protobench_frames.model.layout import (
    Address,
    BitField,
    Bits,
    Block,
    Checksum,
    Const,
    Field,
    Length,
    Repeat,
    SpanRange,
)
from protobench_frames.model.protocol import Protocol
from protobench_frames.model.rules import SetByte
from protobench_frames.model.types import Invalid
from protobench_frames.receive import Deframer, Received, ReceivePlan, ResponsePlan
from protobench_frames.receive.fields import (
    MAX_REPEAT_COUNT,
    MAX_REPEAT_DEPTH,
    cached_expression,
)
from protobench_frames.receive.settings import Compiler
from protobench_frames.resolve.resolver import ResolvedCommand, resolve
from protobench_transports.simulator.device import MAX_IO, Faults
from protobench_storage.simulator.protocol import ProtocolDevice, Reply, Responses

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


class _Assigner:
    def __init__(self, rule: Tree, path: str) -> None:
        self.rule = rule
        self.path = path
        self.values = rule.get("values", {})
        self.expressions = rule.get("values_expr", {})
        self.remaining = set(self.values) | set(self.expressions)

    def assign[T: (Field, BitField)](self, field: T) -> T:
        key = field.id
        if key not in self.values and key not in self.expressions:
            return field
        if key not in self.remaining or not _unbound(field):
            fail(_assignment(self.path, self.rule, key), "formats.duplicate")
        self.remaining.remove(key)
        if key in self.expressions:
            return replace(field, expr=self.expressions[key])
        kind = field.type if isinstance(field, Field) else "int"
        return replace(field, value=literal(self.values[key], kind, self.path + ".values." + key))

    def walk(self, items: tuple[Block, ...]) -> list[Block]:
        out: list[Block] = []
        for item in items:
            if isinstance(item, Field):
                out.append(self.assign(item))
            elif isinstance(item, Bits):
                out.append(replace(item, fields=tuple(self.assign(f) for f in item.fields)))
            elif isinstance(item, Repeat):
                out.append(replace(item, blocks=tuple(self.walk(item.blocks))))
            else:
                out.append(item)
        return out


def _check_repeat_shape(items: tuple[Block, ...], path: str) -> None:
    stack: list[tuple[tuple[Block, ...], int, bool]] = [(items, 0, False)]
    active: set[int] = set()
    while stack:
        blocks, depth, leaving = stack.pop()
        ident = id(blocks)
        if leaving:
            active.discard(ident)
            continue
        if depth > MAX_REPEAT_DEPTH:
            fail(path, "receive.error.repeat")
        if ident in active:
            fail(path, "frame.error.value")
        active.add(ident)
        stack.append((blocks, depth, True))
        stack.extend(
            (b.blocks, depth + 1, False) for b in reversed(blocks) if isinstance(b, Repeat)
        )


def _response_blocks(blocks: tuple[Block, ...], rule: Tree, path: str) -> tuple[Block, ...]:
    _check_repeat_shape(blocks, path)
    assigner = _Assigner(rule, path)
    result = assigner.walk(blocks)
    if assigner.remaining:
        fail(
            _assignment(path, rule, min(assigner.remaining)),
            "frame.error.reference",
        )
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


def _check_response(plan: ResponsePlan, wire: bytes, path: str) -> Received:
    parser = plan.create_framer(datagram=True)
    frames: list[Received] = []
    for i in range(0, len(wire), 128):
        end = i + 128
        frames.extend(parser.feed(wire[i:end], 0, complete=end >= len(wire)))
        if frames and end < len(wire):
            fail(path, "frame.error.value")
    if parser.due_ns is not None:
        frames.extend(parser.poll(parser.due_ns))
    if len(frames) != 1 or not frames[0].matches or frames[0].wire != wire or frames[0].problem:
        fail(path, "frame.error.value")
    return frames[0]


def _has_repeat_deep(blocks: tuple[Block, ...]) -> bool:
    return any(isinstance(b, Repeat) for b in blocks)


def _needs_response_plan(resolved: ResolvedCommand, match: str) -> bool:
    layouts = (resolved.response or (), *resolved.alternatives)
    return (
        match not in ("echo", "next")
        or (resolved.response is None and bool(resolved.alternatives))
        or any(_has_repeat_deep(lay) for lay in layouts)
    )


def _repeat_count(source: str, scope: dict[str, Value], path: str) -> int:
    try:
        value = expr.evaluate(
            cached_expression(source),
            scope,
            expr.Environment(mode=expr.Mode.PREVIEW),
            expr.Budget(expr.DEFAULT_LIMITS.max_steps),
        )
    except expr.ExprError:
        fail(path, "frame.error.value")
    if type(value) is not int or not 0 <= value <= MAX_REPEAT_COUNT:
        fail(path, "frame.error.value")
    return value


def _sample_field_value(b: Field) -> Value:
    if b.type in ("f32", "f64"):
        return 0.0
    if b.type in ("bytes", "hex_text"):
        size = b.size if type(b.size) is int else 0
        return b"\x00" * size
    if b.type in ("text", "ascii"):
        if type(b.size) is int:
            factor = 2 if b.encoding and b.encoding.startswith("utf-16") else 1
            return "\x00" * max(0, b.size // factor)
        return ""
    return 0


class _RepeatExpander:
    def __init__(self, params: dict[str, Value], path: str) -> None:
        self.path = path
        self.flat: list[Block] = []
        self.spans: dict[str, tuple[int, int]] = {}
        self.used: set[str] = set()
        self.scope: dict[str, Value] = dict(params)
        self.counter = 0

    def unique_key(self, base: str) -> str:
        candidate = base
        while candidate in self.used:
            self.counter += 1
            candidate = f"{base}_{self.counter}"
        self.used.add(candidate)
        return candidate

    def level(self, items: tuple[Block, ...], top: bool) -> dict[str, str]:
        id_map: dict[str, str] = {}
        deferred: list[tuple[int, Length | Checksum]] = []
        for b in items:
            if isinstance(b, Repeat):
                self.repeat_item(b, id_map)
                continue
            self.plain_item(b, top, id_map, deferred)
        for pos, old in deferred:
            cur = self.flat[pos]
            if old.range.start not in id_map or old.range.end not in id_map:
                fail(self.path, "frame.error.range")
            if isinstance(cur, (Length, Checksum)):
                rng = SpanRange(id_map[old.range.start], id_map[old.range.end])
                self.flat[pos] = replace(cur, range=rng)
        return id_map

    def repeat_item(self, b: Repeat, id_map: dict[str, str]) -> None:
        span_key = self.unique_key(f"__repeat_{b.id}")
        id_map[b.id] = span_key
        start_idx = len(self.flat)
        count = _repeat_count(b.count_expr, self.scope, self.path)
        for _ in range(count):
            self.level(b.blocks, False)
        self.spans[span_key] = (start_idx, len(self.flat))

    def plain_item(
        self,
        b: Block,
        top: bool,
        id_map: dict[str, str],
        deferred: list[tuple[int, Length | Checksum]],
    ) -> None:
        key = b.id if top else self.unique_key(b.id)
        self.used.add(key)
        if len(self.flat) >= MAX_REPEAT_COUNT:
            fail(self.path, "frame.error.size")
        new_b = self._with_sample(b, key)
        pos = len(self.flat)
        self.flat.append(new_b)
        self.spans[key] = (pos, pos + 1)
        id_map[b.id] = key
        if isinstance(b, (Length, Checksum)):
            deferred.append((pos, b))
        if isinstance(new_b, Field):
            val: Value | None = new_b.value
            if val is None and new_b.param is not None:
                val = self.scope.get(new_b.param)
            if val is not None:
                self.scope[b.id] = val

    @staticmethod
    def _with_sample(b: Block, key: str) -> Block:
        if isinstance(b, Field) and _unbound(b):
            return replace(b, id=key, value=_sample_field_value(b))
        return b if key == b.id else replace(b, id=key)


def _expand_repeats(
    blocks: tuple[Block, ...], params: dict[str, Value], path: str
) -> tuple[tuple[Block, ...], dict[str, tuple[int, int]]]:
    _check_repeat_shape(blocks, path)
    expander = _RepeatExpander(params, path)
    expander.level(blocks, True)
    return tuple(expander.flat), expander.spans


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

    def _planned_response(self, match: str, compiler: Compiler) -> bytes:
        candidates: tuple[tuple[Block, ...], ...] = (
            self.resolved.alternatives
            if self.resolved.response is None and self.resolved.alternatives
            else (self.resolved.response or (),)
        )
        ctx = replace(self.context, now_ms=self.rule.get("after_ms", 0))
        first_error: FormatError | None = None
        for candidate in candidates:
            try:
                blocks = _response_blocks(candidate, self.rule, self.path)
                eff_params: dict[str, Value] = {
                    p.id: p.default for p in self.resolved.command.params if p.default is not None
                }
                eff_params.update(self.params)
                plan = ResponsePlan.for_command(
                    self.resolved
                    if len(candidates) > 1
                    else replace(self.resolved, response=blocks, alternatives=()),
                    params=self.params,
                    match=match if len(candidates) == 1 else None,
                    message=True,
                    compiler=compiler,
                )
                expanded, exp_spans = _expand_repeats(blocks, eff_params, self.path)
                response = replace(
                    self.resolved,
                    blocks=expanded,
                    spans=exp_spans,
                    rules=(),
                    provenance={},
                )
                wire = self._wire(response, ctx, reply=True)
                checked = _check_response(plan, wire, self.path)
            except (FormatError, Invalid) as exc:
                first_error = exc if isinstance(exc, FormatError) else FormatError(exc.problem)
                continue
            fault = self.rule.get("fault")
            if fault == "wrong_checksum":
                edit = _corruption(checked, blocks, self.path)
                response = replace(response, rules=(edit,))
                wire = self._wire(response, ctx, reply=True)
            return wire
        if first_error is not None:
            raise first_error
        fail(self.path, "frame.error.value")

    def response(self, match: str, compiler: Compiler) -> bytes:
        fault = self.rule.get("fault")
        if fault == "silence":
            return b""
        if fault == "garbage":
            return bytes.fromhex(self.rule["garbage"])
        if _needs_response_plan(self.resolved, match):
            return self._planned_response(match, compiler)
        try:
            plan = ReceivePlan.for_command(
                self.resolved,
                match=cast(Literal["echo", "next"], match),
                message=True,
                compiler=compiler,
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
