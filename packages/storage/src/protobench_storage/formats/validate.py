"""Static references and constraints checked before publishing an engine snapshot."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter
from typing import Any

from protobench_frames import expr
from protobench_storage.formats.descriptors import Tree
from protobench_storage.formats.document import FormatError, fail
from protobench_storage.formats.project import literal, literal_count
from protobench_frames.expr.functions import ENCODINGS
from protobench_frames.frame.builder import checksum_bytes
from protobench_frames.frame.values import names
from protobench_frames.model.layout import (
    MAX_FRAME,
    Address,
    BitField,
    Bits,
    Block,
    Checksum,
    Code,
    Const,
    Field,
    Length,
    Payload,
    Repeat,
    Size,
)
from protobench_frames.model.protocol import Command, Parameter, Protocol, Settings
from protobench_frames.model.rules import InsertBytes, RemoveBytes
from protobench_frames.model.types import Invalid, encode
from protobench_frames.receive import ResponsePlan, validate_receive
from protobench_frames.receive.settings import Compiler, width
from protobench_frames.resolve.resolver import ResolvedCommand, resolve

type Tables = dict[str, set[int | str]]


def _parameter(p: Parameter, value: Any, settings: Settings, tables: Tables, path: str) -> None:
    if p.table is not None and p.table not in tables:
        fail(path, "frame.error.table")
    if p.min is not None and p.max is not None and p.min > p.max:
        fail(path)
    for item in (p.min, p.max, value):
        if item is None:
            continue
        try:
            encode(Field(p.id, p.type), item, encoding=settings.encoding or "ascii")
        except Invalid:
            fail(path)
    if value is not None and (
        p.table is not None
        and value not in tables[p.table]
        or p.min is not None
        and value < p.min
        or p.max is not None
        and value > p.max
    ):
        fail(path)


def _arguments(
    cmd: Command,
    obj: Tree,
    settings: Settings,
    tables: Tables,
    path: str,
    *,
    complete: bool = False,
) -> None:
    params = {p.id: p for p in cmd.params}
    args = obj.get("params", {})
    expressions = obj.get("params_expr", {})
    if args.keys() & expressions.keys() or (args.keys() | expressions.keys()) - params.keys():
        fail(path, "frame.error.parameter")
    for key, p in params.items():
        here = f"{path}[{key}]"
        _parameter(p, p.default, settings, tables, here)
        if key in args:
            _parameter(p, literal(args[key], p.type, here), settings, tables, here)
        elif complete and p.default is None and key not in expressions:
            fail(here, "frame.error.parameter")


def _source(f: Field | BitField, params: set[str], tables: Tables, path: str, reply: bool) -> None:
    count = sum(v is not None for v in (f.value, f.param, f.expr))
    if isinstance(f, Address) and f.source:
        count += 1
    if count > 1 or (not reply and count != 1) or f.param is not None and f.param not in params:
        fail(path, "frame.error.reference")
    if f.table is not None and (
        f.table not in tables or f.value is not None and f.value not in tables[f.table]
    ):
        fail(path, "frame.error.table")


def _field(b: Field, settings: Settings, path: str) -> int | None:
    if (
        b.sign_magnitude
        and not b.type.startswith("i")
        or b.encoding is not None
        and (b.type != "text" or b.encoding not in ENCODINGS)
        or b.table is not None
        and b.type[0] not in "ui"
    ):
        fail(path)
    if b.value is not None:
        shape = replace(b, size=None) if isinstance(b.size, Size) else b
        try:
            return len(encode(shape, b.value, encoding=settings.encoding or "ascii"))
        except Invalid:
            fail(path)
    return None


def _bits(b: Bits, params: set[str], tables: Tables, path: str, reply: bool) -> None:
    end = 0
    for f in sorted(b.fields, key=lambda f: f.offset):
        here = f"{path}.fields[{f.id}]"
        _source(f, params, tables, here, reply)
        if f.offset < end or isinstance(b.size, int) and f.offset + f.width > b.size * 8:
            fail(here, "frame.error.size")
        if f.value is not None and (type(f.value) is not int or not 0 <= f.value < 1 << f.width):
            fail(here)
        end = f.offset + f.width


def _block(
    b: Block,
    cmd: Command,
    settings: Settings,
    params: set[str],
    tables: Tables,
    path: str,
    reply: bool,
) -> int:
    """Validate a block and return a lower bound on its represented width."""
    if isinstance(b, (Const, Code)):
        data = b.data if isinstance(b, Const) else cmd.code
        if data is None:
            fail(path, "frame.error.reference")
        if len(data) * (2 if b.representation == "hex_upper" else 1) > MAX_FRAME:
            fail(path, "frame.error.size")
    if isinstance(b, Field):
        _source(b, params, tables, path, reply)
        encoded = _field(b, settings, path)
        if encoded is not None:
            return encoded
    if isinstance(b, Bits):
        _bits(b, params, tables, path, reply)
    if isinstance(b, Length) and (
        b.size not in (1, 2, 4)
        or b.encoding not in ("binary", "decimal", "hex_upper", "hex_lower")
        or b.encoding != "binary"
        and b.width is None
    ):
        fail(path)
    if isinstance(b, Checksum):
        try:
            return len(checksum_bytes(b, b"", "big"))
        except Invalid:
            fail(path, "frame.error.check")
    if isinstance(b, Payload) and reply:
        fail(path, "frame.error.payload")
    return width(b, cmd.code) or 0


def _request(res: ResolvedCommand, params: set[str], tables: Tables, path: str) -> None:
    # Unknown argument lengths can only increase this bound. The builder
    # checks the actual values and stuffing expansion at send time.
    minimum = 0
    for b in res.blocks:
        here = f"{path}.layout.blocks[{b.id}]"
        if isinstance(b, (Field, Bits)) and isinstance(b.size, Size):
            count = literal_count(b.size.expr, here + ".size.expr")
            if count == 0:
                fail(here, "frame.error.size")
            if count is not None:
                b = replace(b, size=count)
        size = _block(b, res.command, res.settings, params, tables, here, False)
        # Length and checksum placeholders inherit the payload slot's form
        # via provenance. Other children already carry the resolved form.
        if isinstance(b, (Length, Checksum)) and f"layout.{b.id}.representation" in res.provenance:
            size *= 2
        minimum += size
        if minimum > MAX_FRAME:
            fail(here, "frame.error.size")
    _rule_sizes(res, minimum, path)
    _dependencies(res.blocks, res.spans, params, path)


def _rule_sizes(res: ResolvedCommand, minimum: int, path: str) -> None:
    for stage in ("logical", "framed", "wire"):
        for rule in res.rules:
            if rule.stage != stage:
                continue
            if isinstance(rule, RemoveBytes):
                minimum = max(0, minimum - rule.count)
            elif isinstance(rule, InsertBytes):
                minimum += len(rule.data)
                if minimum > MAX_FRAME:
                    fail(f"{path}.rules[{rule.id}]", "frame.error.size")


def _dependencies(
    blocks: tuple[Block, ...],
    spans: Mapping[str, tuple[int, int]],
    params: set[str],
    path: str,
) -> None:
    _checksum_dependencies(blocks, spans, path)
    graph: TopologicalSorter[str] = TopologicalSorter()
    budget = 1_000_000
    for b in blocks:
        if not isinstance(b, (Field, Bits)):
            continue
        sources = (b,) if isinstance(b, Field) else b.fields
        if isinstance(b.size, Size):
            _names(b.size.expr, params, None, path)
        for source in sources:
            if source.expr is not None:
                for lo, hi in _names(source.expr, params, spans, path):
                    budget -= hi - lo
                    if budget < 0:
                        fail(path, "formats.limit")
                    for dep in blocks[lo:hi]:
                        if isinstance(dep, (Checksum, Length)):
                            fail(path, "frame.error.dependency")
                        graph.add(b.id, dep.id)
    try:
        graph.prepare()
    except CycleError:
        fail(path, "frame.error.dependency")


def _names(
    source: str, params: set[str], spans: Mapping[str, tuple[int, int]] | None, path: str
) -> list[tuple[int, int]]:
    refs: list[tuple[int, int]] = []
    for ref in names(expr.parse(source)):
        if spans is not None and ref.name.startswith("blk.") and ref.name[4:] in spans:
            refs.append(spans[ref.name[4:]])
        elif (
            ref.name not in params
            and ref.name not in expr.CONSTANTS
            and not (spans and ref.name == "frame")
        ):
            fail(path, "frame.error.reference")
    return refs


def _receive(
    settings: Settings,
    compile_pattern: Compiler,
    path: str,
) -> None:
    issues = validate_receive(settings)
    if issues:
        raise FormatError(replace(issues[0], path=f"{path}.{issues[0].path}"))
    r = settings.receive
    if r.mode == "regex":
        _pattern(compile_pattern, r.pattern or "", r.timeout_ms or 0, path + ".receive.pattern")


def _pattern(compile_pattern: Compiler, pattern: str, timeout: int, path: str) -> None:
    try:
        compile_pattern(pattern, timeout)
    except Invalid as exc:
        raise FormatError(replace(exc.problem, path=path)) from exc


def _response(
    obj: Tree,
    cmd: Command,
    params: set[str],
    tables: Tables,
    path: str,
    compile_pattern: Compiler,
) -> None:
    response = obj.get("response")
    if (
        obj.get("await") == "response"
        and not response
        or obj.get("direction") == "unsolicited"
        and (not response or obj.get("await") == "response")
    ):
        fail(path + ".await")
    if not response:
        return
    match = response["match"]
    separator = response.get("separator", ",")
    if (
        "error_codes" in response
        and response["error_codes"] not in tables
        or match["mode"] == "echo"
        and not cmd.code
        or match["mode"] == "param"
        and match["param"] not in params
        or obj.get("direction") == "unsolicited"
        and match["mode"] == "next"
        or type(separator) is not str
        or not 1 <= len(separator) <= 64
    ):
        fail(path + ".response", "frame.error.reference")
    if match["mode"] == "regex":
        _pattern(
            compile_pattern, match["pattern"], match["timeout_ms"], path + ".response.match.pattern"
        )


def _reply(
    blocks: tuple[Block, ...], res: ResolvedCommand, params: set[str], tables: Tables, path: str
) -> int:
    spans = {b.id: (i, i + 1) for i, b in enumerate(blocks)}
    total = len(blocks)
    for i, b in enumerate(blocks):
        here = f"{path}[{b.id}]"
        _block(b, res.command, res.settings, params, tables, here, True)
        if isinstance(b, (Length, Checksum)):
            lo = spans.get(b.range.start)
            hi = spans.get(b.range.end)
            if lo is None or hi is None or lo > hi:
                fail(here, "frame.error.range")
        if b.optional and i + 1 < len(blocks) and not blocks[i + 1].optional:
            fail(here, "frame.error.optional")
        if isinstance(b, Field) and b.size == "rest" and i + 1 < len(blocks):
            fail(here, "frame.error.size")
        if isinstance(b, Repeat):
            nested = tuple(x for x in b.blocks if x.enabled)
            count = literal_count(b.count_expr, here + ".count_expr")
            total += _reply(nested, res, params, tables, here + ".blocks") * (
                1 if count is None else count
            )
            if total > 1_000_000:
                fail(here, "formats.limit")
    _checksum_dependencies(blocks, spans, path)
    return total


def _effective(
    res: ResolvedCommand,
    obj: Tree,
    tables: Tables,
    path: str,
    compile_pattern: Compiler,
) -> None:
    if res.issues:
        problem = res.issues[0]
        raise FormatError(replace(problem, path=f"{path}.{problem.path}"))
    cmd = res.command
    params = {p.id for p in cmd.params}
    _arguments(cmd, {"params": obj.get("example", {})}, res.settings, tables, path + ".params")
    _response(obj, cmd, params, tables, path, compile_pattern)
    if obj.get("direction") != "unsolicited":
        _request(res, params, tables, path)
    replies = ((res.response,) if res.response is not None else ()) + res.alternatives
    _receive(res.settings, compile_pattern, path)
    for blocks in replies:
        if (
            obj["response"]["match"]["mode"] == "echo"
            and sum(isinstance(b, Code) for b in blocks) != 1
        ):
            fail(path + ".response.match", "frame.error.reference")
        _reply(blocks, res, params, tables, path + ".response.layout.blocks")
    if res.response is not None or res.alternatives or obj.get("await") == "none":
        try:
            ResponsePlan.for_command(
                res,
                params=_sample_params(cmd, obj),
                compiler=compile_pattern,
            )
        except Invalid as exc:
            raise FormatError(
                replace(exc.problem, path=_response_path(exc.problem.path, path))
            ) from exc


def _response_path(problem_path: str, path: str) -> str:
    if problem_path == "response.layout":
        return path + ".response.layout"
    if problem_path in ("direction", "await", "response"):
        return f"{path}.response"
    if problem_path.startswith("response."):
        return f"{path}.{problem_path}"
    return f"{path}.response.{problem_path}"


def _sample_params(cmd: Command, obj: Tree) -> dict[str, expr.Value]:
    example = obj.get("example", {})
    supplied: dict[str, expr.Value] = {}
    for p in cmd.params:
        if p.id in example:
            value = literal(example[p.id], p.type, "example." + p.id)
        elif p.default is not None:
            value = p.default
        else:
            value = _sample_value(p.type)
        supplied[p.id] = value
    return supplied


def _sample_value(kind: str) -> expr.Value:
    if kind in ("f32", "f64"):
        return 0.0
    if kind in ("bytes", "hex_text"):
        return b"\x00"
    if kind in ("ascii", "text"):
        return "0"
    return 0


def _charge(protocol: Protocol, cmd: Command) -> int:
    # Resolution copies layouts and applies ordered patches. Bound the work
    # from a short file that expands to a large command x patch product.
    patches = [
        cmd.overrides,
        *(v.overrides for v in protocol.variants or ()),
        *(g.overrides for g in protocol.groups),
    ]
    ops = sum(len(p.layout) + len(p.response_layout) for p in patches)
    size = (
        len(protocol.blocks)
        + len(cmd.payload)
        + len(cmd.response or ())
        + sum(map(len, cmd.alternatives))
    )
    size += sum(len(p.detached_layout or ()) + len(p.rules) for p in patches)
    return (1 + ops) * (1 + size + ops + len(protocol.rules))


def validate(
    doc: Tree,
    protocol: Protocol,
    compile_pattern: Compiler,
    check_time: Callable[[], None],
) -> None:
    tables = {t.id: set(t.values) for t in protocol.tables}
    groups = {g.id: g for g in protocol.groups}
    variants: list[str | None] = [v.id for v in protocol.variants or ()]
    kinds = [k for v in protocol.variants or () for k in v.kinds]
    if len(set(kinds)) != len(kinds):
        fail("variants", "frame.error.variant")
    incoming = {c["id"] for c in doc["commands"] if c.get("direction") == "unsolicited"}
    if "message" in doc.get("link", {}) and doc["link"]["message"] not in incoming:
        fail("link.message", "frame.error.reference")
    poll = doc.get("keepalive", {})
    if poll and poll["command"] not in {c.id for c in protocol.commands} - incoming:
        fail("keepalive.command", "frame.error.reference")
    budget = 1_000_000
    if not protocol.commands:
        # Merge sparse settings in each selectable variant even for an empty library.
        empty = replace(protocol, commands=(Command("template"),))
        for variant in variants or [None]:
            resolved = resolve(empty, "template", variant=variant)
            if resolved.issues:
                raise FormatError(resolved.issues[0])
            _receive(resolved.settings, compile_pattern, "defaults")
    for cmd, obj in zip(protocol.commands, doc["commands"], strict=True):
        path = f"commands[{cmd.id}]"
        # ID uniqueness was checked while decoding. Avoid repeatedly scanning
        # unrelated commands, groups and tables in the interactive resolver.
        group = groups.get(cmd.group or "")
        local = replace(protocol, commands=(cmd,), groups=(group,) if group else (), tables=())
        budget -= _charge(local, cmd) * max(1, len(variants))
        if budget < 0:
            fail(path, "formats.limit")
        for variant in variants or [None]:
            check_time()
            resolved = resolve(local, cmd.id, variant=variant)
            _effective(
                replace(resolved, protocol=protocol),
                obj,
                tables,
                path,
                compile_pattern,
            )
            if cmd.id == poll.get("command"):
                _arguments(cmd, poll, resolved.settings, tables, "keepalive.params", complete=True)


def _checksum_dependencies(
    blocks: tuple[Block, ...], spans: Mapping[str, tuple[int, int]], path: str
) -> None:
    sums = [i for i, b in enumerate(blocks) if isinstance(b, Checksum)]
    for i, b in enumerate(blocks):
        if isinstance(b, Checksum):
            first = bisect_left(sums, max(i, spans[b.range.start][0]))
            if first < len(sums) and sums[first] < spans[b.range.end][1]:
                fail(path, "frame.error.dependency")
