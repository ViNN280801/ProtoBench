"""Compiled W23 response plan: fields, variants, matchers, budgets and inbound rules."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from protobench.domain import expr
from protobench.domain.expr.functions import ENCODINGS
from protobench.domain.expr.nodes import Call, Literal, Name, Node, Unary, children
from protobench.domain.frame.builder import checksum_bytes
from protobench.domain.model.layout import (
    MAX_FRAME,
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
from protobench.domain.model.protocol import Match, Parameter, Settings, Table
from protobench.domain.model.types import Invalid, encode, reject
from protobench.domain.receive.fields import (
    MAX_REPEAT_COUNT,
    MAX_REPEAT_DEPTH,
    MAX_SEPARATOR,
    MAX_UNIT,
    DecodeResult,
    DecodeShared,
    LayoutDecoder,
    finite_number,
    cached_expression,
    has_free_position,
)
from protobench.domain.receive.matcher import ResponseMatcher
from protobench.domain.receive.settings import (
    MAX_PATTERN,
    MAX_TIMEOUT_MS,
    Compiler,
    width,
)
from protobench.domain.resolve.layout import valid_id
from protobench.domain.resolve.resolver import ResolvedCommand
from protobench.domain.validation import Issue, issue

if TYPE_CHECKING:
    from protobench.domain.receive.framer import ResponseFramer

_KNOWN_TYPES = frozenset(
    [
        *(f"{s}{n}" for s in "ui" for n in range(8, 65, 8)),
        "f32",
        "f64",
        "bcd",
        "ascii",
        "text",
        "bytes",
        "hex_text",
    ]
)
_MODES = ("echo", "fixed", "param", "regex", "next")
_MAX_VARIANTS = 256


def _int_in(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _check_expr(source: str, allowed: set[str], path: str) -> expr.Expression:
    try:
        parsed = cached_expression(source)
    except expr.ExprError as exc:
        raise Invalid(exc.to_issue(path)) from exc
    unknown: set[str] = set()
    stack = [parsed.root]
    while stack:
        node = stack.pop()
        if isinstance(node, Name):
            unknown.add(node.name)
        stack.extend(children(node))
    if unknown - allowed:
        raise Invalid(issue("frame.error.reference", path))
    return parsed


def _field_names(blocks: Sequence[Block]) -> set[str]:
    names = {b.id for b in blocks if isinstance(b, Field)}
    for b in blocks:
        if isinstance(b, Bits):
            names.update(f.id for f in b.fields)
    return names


def _check_layout_shape(blocks: Sequence[Block]) -> None:
    stack: list[tuple[Sequence[Block], int, bool]] = [(blocks, 0, False)]
    active: set[int] = set()
    while stack:
        items, depth, leaving = stack.pop()
        ident = id(items)
        if leaving:
            active.discard(ident)
            continue
        if depth > MAX_REPEAT_DEPTH:
            raise Invalid(issue("receive.error.repeat", "response.layout"))
        if ident in active:
            raise Invalid(issue("frame.error.value", "response.layout"))
        active.add(ident)
        stack.append((items, depth, True))
        stack.extend((b.blocks, depth + 1, False) for b in reversed(items) if isinstance(b, Repeat))


def _expr_names(root: Node) -> set[str]:
    names: set[str] = set()
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, Name):
            names.add(node.name)
        stack.extend(children(node))
    return names


def _expr_has_call(root: Node) -> bool:
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        if isinstance(node, Call):
            return True
        stack.extend(children(node))
    return False


def _is_free_field(b: Block) -> bool:
    return isinstance(b, Field) and (
        b.offset is not None or b.after_marker is not None or b.token is not None
    )


def _validate_positioning(b: Field, static_width: int | None) -> None:
    if b.offset is not None and (not _int_in(b.offset, 0, MAX_FRAME) or b.after_marker is not None):
        reject(b.id)
    if b.after_marker is not None and (
        type(b.after_marker) is not bytes or not 1 <= len(b.after_marker) <= MAX_FRAME
    ):
        reject(b.id)
    if b.offset is not None or b.after_marker is not None:
        if static_width is None and b.size != "rest":
            reject(b.id)


def _validate_scale(b: Field) -> None:
    has_scale = b.scale is not None or b.offset_value is not None
    if not has_scale:
        return
    numeric_raw = (
        b.text_parse is not None or b.type[0] in ("u", "i") or b.type in ("f32", "f64", "bcd")
    )
    if not numeric_raw:
        reject(b.id)
    for value in (b.scale, b.offset_value):
        if value is not None and not finite_number(value):
            reject(b.id)


def _validate_field(
    b: Field, code: bytes | None, params_names: set[str], local_names: set[str]
) -> None:
    if b.type not in _KNOWN_TYPES or b.representation not in ("binary", "hex_upper"):
        reject(b.id)
    if b.byte_order not in (None, "big", "little"):
        reject(b.id)
    if b.encoding is not None and b.encoding not in ENCODINGS:
        reject(b.id)
    _validate_positioning(b, width(b, code))
    if b.token is not None:
        if (
            not _int_in(b.token, 0, MAX_FRAME)
            or b.type not in ("text", "ascii", "bytes")
            or b.size is not None
            or b.offset is not None
            or b.after_marker is not None
        ):
            reject(b.id)
    if b.text_parse is not None and (
        b.text_parse not in ("int", "float") or b.type not in ("text", "ascii", "bytes")
    ):
        reject(b.id)
    _validate_scale(b)
    if b.unit is not None and (type(b.unit) is not str or not len(b.unit) <= MAX_UNIT):
        reject(b.id)
    if isinstance(b.size, Size):
        allowed = params_names | local_names | {"frame"} | set(expr.CONSTANTS)
        _check_expr(b.size.expr, allowed, b.id)
    elif b.size is not None and b.size != "rest" and not _int_in(b.size, 1, MAX_FRAME):
        reject(b.id)
    width(b, code)


def _validate_bits(b: Bits, code: bytes | None) -> None:
    if b.byte_order not in (None, "big", "little"):
        reject(b.id)
    if b.representation != "binary" and type(b.size) is not int:
        reject(b.id)
    if type(b.size) is not int or not 1 <= b.size <= MAX_FRAME:
        reject(b.id)
    used = 0
    for f in b.fields:
        if not _int_in(f.offset, 0, 8 * b.size - 1) or not _int_in(f.width, 1, 64):
            reject(b.id)
        if f.offset + f.width > 8 * b.size:
            reject(b.id)
        mask = ((1 << f.width) - 1) << f.offset
        if mask & used:
            reject(b.id)
        used |= mask
    width(b, code)


def _literal_count_bound(source: str, path: str) -> None:
    root = cached_expression(source).root
    sign = 1
    if isinstance(root, Unary) and root.op in ("+", "-") and isinstance(root.operand, Literal):
        sign = -1 if root.op == "-" else 1
        root = root.operand
    if isinstance(root, Literal) and type(root.value) is int:
        value = sign * root.value
        if not 0 <= value <= MAX_REPEAT_COUNT:
            raise Invalid(issue("receive.error.repeat", path))


def _validate_special(
    b: Block, code: bytes | None, params_names: set[str], local_names: set[str]
) -> None:
    if isinstance(b, (Const, Field, Bits, Code)) and b.representation not in (
        "binary",
        "hex_upper",
    ):
        reject(b.id)
    if isinstance(b, Const):
        w = width(b, code)
        if w is None or w > MAX_FRAME:
            reject(b.id)
    elif isinstance(b, Code):
        if code is None or width(b, code) is None:
            reject(b.id)
    elif isinstance(b, Bits):
        _validate_bits(b, code)
    elif isinstance(b, Length):
        _validate_length_block(b)
    elif isinstance(b, Checksum):
        _validate_checksum_block(b)
    elif isinstance(b, Payload):
        reject(b.id)
    elif isinstance(b, Repeat):
        _validate_repeat_spec(b, params_names, local_names)


def _validate_length_block(b: Length) -> None:
    if type(b.size) is not int or b.size not in (1, 2, 4):
        reject(b.id)
    if b.encoding not in ("binary", "decimal", "hex_upper", "hex_lower"):
        reject(b.id)
    if b.byte_order not in (None, "big", "little") or type(b.adjust) is not int:
        reject(b.id)
    width(b, None)


def _validate_checksum_block(b: Checksum) -> None:
    if b.form not in ("binary", "hex_upper", "hex_lower"):
        reject(b.id)
    if b.byte_order not in (None, "big", "little"):
        reject(b.id)
    checksum_bytes(b, b"", "big")


def _validate_repeat_spec(b: Repeat, params_names: set[str], local_names: set[str]) -> None:
    if not b.blocks:
        raise Invalid(issue("receive.error.repeat", b.id))
    allowed = params_names | local_names | {"frame"} | set(expr.CONSTANTS)
    _check_expr(b.count_expr, allowed, b.id)
    _literal_count_bound(b.count_expr, b.id)


def _check_ranges(blocks: tuple[Block, ...]) -> None:
    ids = [b.id for b in blocks]
    for b in blocks:
        if not isinstance(b, (Length, Checksum)):
            continue
        if b.range.start not in ids or b.range.end not in ids:
            raise Invalid(issue("frame.error.range", b.id))
        lo, hi = ids.index(b.range.start), ids.index(b.range.end)
        if lo > hi:
            raise Invalid(issue("frame.error.range", b.id))
        if isinstance(b, Checksum) and lo <= ids.index(b.id) <= hi:
            raise Invalid(issue("frame.error.range", b.id))


def _check_unbounded_order(blocks: tuple[Block, ...], code: bytes | None) -> None:
    positions = [
        i
        for i, b in enumerate(blocks)
        if isinstance(b, Field)
        and not _is_free_field(b)
        and (b.size is None or b.size == "rest")
        and (b.size == "rest" or width(b, code) is None)
    ]
    if len(positions) > 1:
        reject("response.layout")
    for pos in positions:
        for later in blocks[pos + 1 :]:
            if not _is_free_field(later):
                reject("response.layout")


def _validate_level(
    blocks: tuple[Block, ...],
    depth: int,
    code: bytes | None,
    params_names: set[str],
    outer_names: set[str],
) -> set[str]:
    if depth > MAX_REPEAT_DEPTH:
        raise Invalid(issue("receive.error.repeat", "response.layout"))
    ids = [b.id for b in blocks]
    if len(set(ids)) != len(ids) or not all(valid_id(i) for i in ids):
        raise Invalid(issue("frame.error.identity", "response.layout"))
    published = [b.id for b in blocks if isinstance(b, Field)] + [
        f.id for b in blocks if isinstance(b, Bits) for f in b.fields
    ]
    if len(set(published)) != len(published):
        raise Invalid(issue("frame.error.identity", "response.layout"))
    local_names = set(outer_names)
    for b in blocks:
        if isinstance(b, Repeat):
            _validate_special(b, code, params_names, local_names)
            _validate_level(b.blocks, depth + 1, code, params_names, local_names)
        else:
            _validate_special(b, code, params_names, local_names)
            if isinstance(b, Field):
                _validate_field(b, code, params_names, local_names)
        if isinstance(b, Field):
            local_names.add(b.id)
        elif isinstance(b, Bits):
            local_names.update(f.id for f in b.fields)
    _check_ranges(blocks)
    _check_unbounded_order(blocks, code)
    return local_names


def _empty_scope() -> dict[str, expr.Value]:
    return {}


@dataclass(frozen=True, slots=True)
class ResponsePlan:
    settings: Settings
    command_id: str | None = None
    command_code: bytes | None = None
    blocks: tuple[Block, ...] | None = None
    match: Match = Match()
    direction: str = "request"
    await_mode: str | None = None
    separator: str = ","
    error_codes: str | None = None
    alternatives: tuple[tuple[Block, ...], ...] = ()
    variant_when: tuple[str, ...] = ()
    variant_ids: tuple[str, ...] = ()
    tables: tuple[Table, ...] = ()
    parameters: tuple[Parameter, ...] = ()
    params: Mapping[str, expr.Value] = field(default_factory=_empty_scope, hash=False)
    message: bool = False
    padded: bool = False
    compiler: Compiler | None = field(default=None, compare=False, hash=False, repr=False)
    inbound: tuple["ResponsePlan", ...] = field(default=(), hash=False)
    ambient: bool = False
    _layouts: tuple[tuple[Block, ...], ...] = field(init=False, repr=False)
    _static_when: tuple[bool | None, ...] = field(init=False, repr=False)
    _when_deps: tuple[frozenset[str], ...] = field(init=False, repr=False)
    _members: Mapping[str, frozenset[int | str]] = field(init=False, repr=False)
    _params_values: Mapping[str, expr.Value] = field(init=False, repr=False)
    _matcher: ResponseMatcher = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._check_basic()
        members = {t.id: frozenset(t.values) for t in self.tables}
        if len(members) != len(self.tables):
            raise Invalid(issue("frame.error.identity", "tables"))
        object.__setattr__(self, "_members", MappingProxyType(members))
        values: dict[str, expr.Value] = {
            p.id: p.default for p in self.parameters if p.default is not None
        }
        values.update(self.params)
        object.__setattr__(self, "_params_values", MappingProxyType(values))
        layouts = self._select_layouts()
        object.__setattr__(self, "_layouts", layouts)
        params_names = set(self._params_values)
        for layout in layouts:
            _check_layout_shape(layout)
            _validate_level(layout, 0, self.command_code, params_names, params_names)
        self._check_variants(layouts, params_names, members)
        self._prepare_whens(layouts)
        object.__setattr__(self, "_matcher", self._build_matcher())

    def _check_basic(self) -> None:
        if self.settings.byte_order not in (None, "big", "little"):
            reject("byte_order")
        if self.direction not in ("request", "unsolicited") or self.await_mode not in (
            None,
            "response",
            "none",
        ):
            raise Invalid(issue("receive.error.setting", "direction"))
        if self.direction == "unsolicited" and self.match.mode == "next":
            raise Invalid(issue("receive.error.match", "next"))
        if type(self.separator) is not str or not 1 <= len(self.separator) <= MAX_SEPARATOR:
            raise Invalid(issue("receive.error.setting", "separator"))
        if self.settings.encoding is not None and self.settings.encoding not in ENCODINGS:
            raise Invalid(issue("frame.error.value", "encoding"))

    def _select_layouts(self) -> tuple[tuple[Block, ...], ...]:
        has_layouts = self.blocks is not None or bool(self.alternatives)
        if self.direction == "unsolicited" and (not has_layouts or self.await_mode == "response"):
            raise Invalid(issue("receive.error.setting", "await"))
        if self.await_mode == "response" and not has_layouts:
            raise Invalid(issue("receive.error.setting", "await"))
        if self.alternatives:
            if self.blocks is not None or not 1 <= len(self.alternatives) <= _MAX_VARIANTS:
                raise Invalid(issue("receive.error.variant", "response.variants"))
            if len(self.variant_when) != len(self.alternatives):
                raise Invalid(issue("receive.error.variant", "response.variants"))
            if self.variant_ids and len(self.variant_ids) != len(self.alternatives):
                raise Invalid(issue("receive.error.variant", "response.variants"))
            return self.alternatives
        if self.blocks is not None:
            return (self.blocks,)
        if self.ambient or self.await_mode == "none":
            return ()
        raise Invalid(issue("receive.error.setting", "response"))

    def _check_variants(
        self,
        layouts: tuple[tuple[Block, ...], ...],
        params_names: set[str],
        members: Mapping[str, frozenset[int | str]],
    ) -> None:
        if self.error_codes is not None and self.error_codes not in members:
            raise Invalid(issue("frame.error.table", "response.error_codes"))
        for layout, when in zip(layouts, self.variant_when, strict=False):
            allowed = params_names | _field_names(layout) | set(expr.CONSTANTS) | {"frame"}
            parsed = _check_expr(when, allowed, "response.variants.when")
            if isinstance(parsed.root, Literal) and type(parsed.root.value) is not bool:
                raise Invalid(issue("receive.error.expression", "response.variants.when"))
        if self.match.mode == "echo" and (
            not self.command_code
            or any(sum(isinstance(b, Code) for b in layout) != 1 for layout in layouts)
        ):
            raise Invalid(issue("receive.error.match", "echo"))

    def _prepare_whens(self, layouts: tuple[tuple[Block, ...], ...]) -> None:
        if not self.alternatives:
            object.__setattr__(self, "_static_when", ())
            object.__setattr__(self, "_when_deps", ())
            return
        constants = set(expr.CONSTANTS)
        param_values = dict(self._params_values)
        param_or_const = set(param_values) | constants
        statics: list[bool | None] = []
        deps: list[frozenset[str]] = []
        for layout, when in zip(layouts, self.variant_when, strict=True):
            parsed = cached_expression(when)
            refs = _expr_names(parsed.root)
            fields = _field_names(layout)
            if not _expr_has_call(parsed.root) and refs <= param_or_const and not refs & fields:
                budget = expr.Budget(expr.DEFAULT_LIMITS.max_steps)
                try:
                    value = expr.evaluate(
                        parsed,
                        param_values,
                        expr.Environment(mode=expr.Mode.PREVIEW),
                        budget,
                    )
                except expr.ExprError:
                    pass
                else:
                    if type(value) is bool:
                        statics.append(value)
                        deps.append(frozenset())
                        continue
            statics.append(None)
            deps.append(frozenset(refs - param_or_const - {"frame"}))
        object.__setattr__(self, "_static_when", tuple(statics))
        object.__setattr__(self, "_when_deps", tuple(deps))

    def _build_matcher(self) -> ResponseMatcher:
        spec = self.match
        if spec.mode not in _MODES or not _int_in(spec.offset, 0, MAX_FRAME):
            raise Invalid(issue("receive.error.match", "mode"))
        if spec.mode == "echo":
            return ResponseMatcher("echo", code=self.command_code)
        if spec.mode == "fixed":
            if spec.expected is None or type(spec.expected) is not bytes or not spec.expected:
                raise Invalid(issue("receive.error.match", "bytes"))
            expected = spec.expected
        elif spec.mode == "param":
            expected = self._param_bytes(spec.param)
        elif spec.mode == "regex":
            return self._regex_matcher(spec)
        else:
            return ResponseMatcher("next")
        if spec.offset + len(expected) > (self.settings.receive.max_frame or MAX_FRAME):
            raise Invalid(issue("receive.error.match", "offset"))
        return ResponseMatcher(spec.mode, spec.offset, expected)

    def _param_bytes(self, param_id: str | None) -> bytes:
        param = next((p for p in self.parameters if p.id == param_id), None)
        if param is None or param.id not in self._params_values:
            raise Invalid(issue("frame.error.reference", param_id or "param"))
        try:
            data = encode(
                Field(param.id, param.type, byte_order=self.settings.byte_order or "big"),
                self._params_values[param.id],
                self.settings.byte_order or "big",
                self.settings.encoding or "ascii",
            )
        except Invalid as exc:
            raise Invalid(issue("frame.error.value", param.id)) from exc
        if not data or self.match.offset + len(data) > (
            self.settings.receive.max_frame or MAX_FRAME
        ):
            raise Invalid(issue("receive.error.match", param.id))
        return data

    def _regex_matcher(self, spec: Match) -> ResponseMatcher:
        pattern, timeout = spec.pattern, spec.timeout_ms
        if not isinstance(pattern, str) or not 0 < len(pattern) <= MAX_PATTERN:
            raise Invalid(issue("receive.error.regex", "pattern"))
        if not _int_in(timeout, 1, MAX_TIMEOUT_MS) or self.compiler is None:
            raise Invalid(issue("receive.error.regex", "pattern"))
        assert timeout is not None
        search = self.compiler(pattern, timeout)
        budget_s = min(timeout, 100) / 1000
        return ResponseMatcher("regex", search=search, budget_s=budget_s)

    @property
    def can_open_request(self) -> bool:
        return self.direction == "request" and not self.ambient

    @property
    def await_response(self) -> bool:
        return (
            not self.ambient
            and self.can_open_request
            and (self.await_mode or ("response" if self._layouts else "none")) == "response"
            and bool(self._layouts)
        )

    @classmethod
    def for_command(
        cls,
        resolved: ResolvedCommand,
        *,
        params: Mapping[str, expr.Value] | None = None,
        match: str | Match | None = None,
        message: bool = False,
        padded: bool = False,
        compiler: Compiler | None = None,
        inbound: Sequence["ResponsePlan"] = (),
    ) -> "ResponsePlan":
        if resolved.issues:
            raise Invalid(resolved.issues[0])
        cmd = resolved.command
        effective_match = (
            match
            if isinstance(match, Match)
            else replace(cmd.match, mode=match)
            if isinstance(match, str)
            else cmd.match
        )
        rules = tuple(inbound)
        for rule in rules:
            if rule.direction != "unsolicited" or rule.match.mode == "next":
                raise Invalid(issue("receive.error.match", "inbound"))
        return cls(
            settings=resolved.settings,
            command_id=cmd.id,
            command_code=cmd.code,
            blocks=resolved.response,
            match=effective_match,
            direction=cmd.direction,
            await_mode=cmd.await_mode,
            separator=cmd.separator,
            error_codes=cmd.error_codes,
            alternatives=resolved.alternatives,
            variant_when=cmd.variant_when,
            variant_ids=cmd.variant_ids,
            tables=resolved.protocol.tables,
            parameters=cmd.params,
            params=params or {},
            message=message,
            padded=padded,
            compiler=compiler,
            inbound=rules,
        )

    @classmethod
    def for_ambient(
        cls,
        settings: Settings,
        inbound: Iterable["ResponsePlan"],
        *,
        blocks: tuple[Block, ...] | None = None,
        compiler: Compiler | None = None,
    ) -> "ResponsePlan":
        rules = tuple(inbound)
        for rule in rules:
            if rule.direction != "unsolicited" or rule.match.mode == "next":
                raise Invalid(issue("receive.error.match", "inbound"))
        return cls(
            settings=settings,
            blocks=blocks,
            match=Match(mode="next"),
            await_mode="none",
            tables=(),
            compiler=compiler,
            inbound=rules,
            ambient=True,
        )

    def decode(self, data: bytes) -> DecodeResult:
        try:
            return self._decode(data)
        except Invalid:
            raise
        except (ValueError, LookupError, ArithmeticError) as exc:
            raise Invalid(issue("receive.error.field", self.command_id or "response")) from exc

    def _decode(self, data: bytes) -> DecodeResult:
        if type(data) is not bytes or len(data) > MAX_FRAME or not self._layouts:
            raise Invalid(issue("receive.error.length"))
        shared = DecodeShared(data, expr.Budget(expr.DEFAULT_LIMITS.max_steps))
        if not self.alternatives:
            return self._decode_one(self._layouts[0], data, shared)
        matched: list[DecodeResult] = []
        for index, (layout, when) in enumerate(zip(self._layouts, self.variant_when, strict=True)):
            static = self._static_when[index]
            if static is False:
                continue
            if shared.nodes >= shared.max_nodes or shared.budget.used >= shared.budget.limit:
                raise Invalid(issue("receive.error.limit", self.command_id or "response.variants"))
            active_when = None if static is True else when
            try:
                result = self._decode_one(layout, data, shared, active_when, self._when_deps[index])
            except Invalid as exc:
                code = exc.problem.code
                if code in ("receive.error.limit", "receive.error.expression") or code.startswith(
                    "expr.error"
                ):
                    raise
                continue
            matched.append(result)
            if len(matched) > 1:
                break
        if len(matched) != 1:
            raise Invalid(issue("receive.error.variant", self.command_id or "response.variants"))
        return matched[0]

    def _decode_one(
        self,
        layout: tuple[Block, ...],
        data: bytes,
        shared: DecodeShared,
        when: str | None = None,
        deps: frozenset[str] = frozenset(),
    ) -> DecodeResult:
        guard = self._when_guard(when, deps, shared.budget) if when is not None else None
        decoder = LayoutDecoder(
            self.settings,
            self._members,
            self._params_values,
            self.separator,
            self.command_code,
            self.padded,
            shared,
            guard,
        )
        return decoder.decode(layout, not has_free_position(layout))

    def _when_guard(
        self, when: str, deps: frozenset[str], budget: expr.Budget
    ) -> Callable[[Mapping[str, expr.Value], bool], bool]:
        state = {"done": False, "ok": False}
        parsed = cached_expression(when)

        def check(scope: Mapping[str, expr.Value], final: bool) -> bool:
            if state["done"]:
                return state["ok"]
            if not deps <= scope.keys():
                return not final
            try:
                value = expr.evaluate(
                    parsed, scope, expr.Environment(mode=expr.Mode.PREVIEW), budget
                )
            except expr.ExprError as exc:
                if exc.code in (expr.Code.UNKNOWN_NAME, expr.Code.UNKNOWN_NAME_HINT):
                    return False
                if exc.code is expr.Code.BUDGET:
                    raise Invalid(issue("receive.error.limit", "response.variants.when")) from exc
                raise Invalid(exc.to_issue("response.variants.when")) from exc
            if type(value) is not bool:
                raise Invalid(issue("receive.error.expression", "response.variants.when"))
            state["done"] = True
            state["ok"] = value
            return value

        return check

    def match_eval(self, data: bytes, result: DecodeResult) -> tuple[bool, Issue | None]:
        return self._matcher.evaluate(data, result.code)

    def match_result(self, data: bytes, result: DecodeResult) -> bool:
        return self._matcher.matches(data, result.code)

    @property
    def match_mode(self) -> str:
        return self.match.mode

    def matches(self, data: bytes) -> bool:
        try:
            result = self.decode(data)
        except Invalid:
            return False
        return self.match_result(data, result)

    def create_framer(self, datagram: bool = False) -> "ResponseFramer":
        from protobench.domain.receive.framer import ResponseFramer

        return ResponseFramer(self, datagram)
