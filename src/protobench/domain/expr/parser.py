"""Pratt parser (top-down operator precedence) over the token tuple of the lexer.

Grammar (architecture section 4, Python precedence, weakest first)::

    expr    := or ("if" or "else" expr)?
    or      := and ("or" and)*            and := not ("and" not)*
    not     := "not" not | cmp            cmp := bitor (CMP bitor)?   (no chains)
    bitor   := bitxor ("|" bitxor)*       bitxor := bitand ("^" bitand)*
    bitand  := shift ("&" shift)*         shift  := sum (("<<"|">>") sum)*
    sum     := term (("+"|"-") term)*     term   := unary (("*"|"/"|"//"|"%") unary)*
    unary   := ("-"|"+"|"~") unary | power
    power   := postfix ("**" unary)?
    postfix := atom ("[" index "]")*      index := expr | expr? ":" expr?
    atom    := INT | FLOAT | STR | BYTES | True | False | NAME | NAME "(" args? ")" | "(" expr ")"

The binding powers below encode it in one loop (Clang ``ParseRHSOfBinaryExpression``).
Both the nesting of the parser's own recursion and the depth of the tree are limited by
``Limits.max_depth``, and the node count by ``Limits.max_nodes``."""

from __future__ import annotations

from dataclasses import dataclass

from protobench.domain.expr.errors import INTERNAL_FAILURES, Code, ExprError
from protobench.domain.expr.lexer import Tok, Token, tokenize
from protobench.domain.expr.limits import DEFAULT_LIMITS, Limits
from protobench.domain.expr.nodes import (
    Binary,
    Call,
    Conditional,
    Index,
    Literal,
    Logic,
    Name,
    Node,
    Slice,
    Unary,
    children,
)

# Left binding powers; the loop goes on while the next operator binds harder than min_bp.
BP_IF = 1
BP_OR = 2
BP_AND = 3
BP_NOT = 4
BP_CMP = 5
BP_UNARY = 12
BP_POWER = 13
BINARY_BP: dict[str, int] = {
    "|": 6,
    "^": 7,
    "&": 8,
    "<<": 9,
    ">>": 9,
    "+": 10,
    "-": 10,
    "*": 11,
    "/": 11,
    "//": 11,
    "%": 11,
    "**": BP_POWER,
}
COMPARISONS = frozenset({"==", "!=", "<", "<=", ">", ">="})
_CLOSERS = {Tok.RPAREN: ")", Tok.RBRACKET: "]"}


@dataclass(frozen=True, slots=True)
class Expression:
    """A parsed expression: the tree, its source and its size."""

    source: str
    root: Node
    node_count: int
    depth: int


def parse(source: str, limits: Limits = DEFAULT_LIMITS) -> Expression:
    """Lex and parse ``source``; raises :class:`ExprError` on any defect or limit.

    As in :func:`evaluate`, a Python failure that no check caught becomes
    :attr:`Code.INTERNAL` over the whole source."""
    try:
        return _parse(source, limits)
    except INTERNAL_FAILURES as exc:
        raise ExprError(Code.INTERNAL, 0, len(source)) from exc


def _parse(source: str, limits: Limits) -> Expression:
    parser = _Parser(source, tokenize(source, limits), limits)
    root = parser.expression(0, 1)
    token = parser.peek()
    if token.kind is not Tok.END:
        raise ExprError(Code.UNEXPECTED_TOKEN, token.start, token.end, token=parser.text(token))
    return Expression(source, root, parser.nodes, parser.depths[id(root)])


class _Parser:
    __slots__ = ("depths", "i", "limits", "nodes", "source", "tokens")

    def __init__(self, source: str, tokens: tuple[Token, ...], limits: Limits) -> None:
        self.tokens = tokens
        self.limits = limits
        self.i = 0
        self.nodes = 0
        self.depths: dict[int, int] = {}
        self.source = source

    def peek(self) -> Token:
        return self.tokens[self.i]

    def advance(self) -> Token:
        token = self.tokens[self.i]
        if token.kind is not Tok.END:
            self.i += 1
        return token

    def expect(self, kind: Tok, opener: Token) -> Token:
        """Consume a closing token or report what was expected (Clang ``ExpectAndConsume``)."""
        token = self.peek()
        if token.kind is not kind:
            raise ExprError(Code.EXPECTED_CLOSING, opener.start, token.end, char=_CLOSERS[kind])
        return self.advance()

    def node[N: Node](self, node: N) -> N:
        """Count ``node`` and record its tree depth; enforce both limits."""
        self.nodes += 1
        if self.nodes > self.limits.max_nodes:
            raise ExprError(Code.TOO_MANY_NODES, node.start, node.end, count=self.limits.max_nodes)
        depth = 1 + max((self.depths[id(c)] for c in children(node)), default=0)
        if depth > self.limits.max_depth:
            raise ExprError(Code.TOO_DEEP, node.start, node.end, count=self.limits.max_depth)
        self.depths[id(node)] = depth
        return node

    def expression(self, min_bp: int, nesting: int) -> Node:
        """Parse operators binding harder than ``min_bp``; ``nesting`` counts recursion."""
        if nesting > self.limits.max_depth:
            token = self.peek()
            raise ExprError(Code.TOO_DEEP, token.start, token.end, count=self.limits.max_depth)
        left = self.prefix(min_bp, nesting)
        while True:
            token = self.peek()
            if token.kind is Tok.OP and isinstance(token.value, str):
                op = token.value
                bp = BP_CMP if op in COMPARISONS else BINARY_BP.get(op, 0)
                if bp <= min_bp:
                    return left
                left = self.binary(left, op, bp, nesting)
            elif token.kind in (Tok.AND, Tok.OR):
                bp = BP_AND if token.kind is Tok.AND else BP_OR
                if bp <= min_bp:
                    return left
                self.advance()
                right = self.expression(bp, nesting + 1)
                op = "and" if token.kind is Tok.AND else "or"
                left = self.node(Logic(op, left, right, left.start, right.end))
            elif token.kind is Tok.IF and min_bp < BP_IF:
                left = self.conditional(left, nesting)
            elif token.kind is Tok.LBRACKET:
                left = self.subscript(left, nesting)
            elif token.kind is Tok.LPAREN:
                if not isinstance(left, Name):
                    raise ExprError(Code.NOT_CALLABLE, left.start, token.end)
                left = self.call(left, nesting)
            else:
                return left

    def binary(self, left: Node, op: str, bp: int, nesting: int) -> Node:
        """The right operand of ``op``: ``**`` is right-associative and takes a unary
        operand; a comparison may not be followed by another one."""
        self.advance()
        if op in COMPARISONS:
            right = self.expression(BP_CMP, nesting + 1)
            nxt = self.peek()
            if nxt.kind is Tok.OP and nxt.value in COMPARISONS:
                raise ExprError(Code.CHAINED_COMPARISON, left.start, nxt.end)
        elif op == "**":
            right = self.expression(BP_UNARY, nesting + 1)
        else:
            right = self.expression(bp, nesting + 1)
        return self.node(Binary(op, left, right, left.start, right.end))

    def conditional(self, then: Node, nesting: int) -> Node:
        """``then if test else other``; right-associative."""
        self.advance()
        test = self.expression(BP_IF, nesting + 1)
        if self.peek().kind is not Tok.ELSE:
            bad = self.peek()
            raise ExprError(Code.UNEXPECTED_TOKEN, bad.start, bad.end, token=self.text(bad))
        self.advance()
        other = self.expression(0, nesting + 1)
        return self.node(Conditional(then, test, other, then.start, other.end))

    def text(self, token: Token) -> str:
        """The source text of ``token``, cut to 20 characters for a message."""
        return self.source[token.start : min(token.end, token.start + 20)]

    def prefix(self, min_bp: int, nesting: int) -> Node:
        token = self.advance()
        kind = token.kind
        if kind in (Tok.INT, Tok.FLOAT, Tok.STR, Tok.BYTES):
            assert token.value is not None
            if isinstance(token.value, int) and not (
                self.limits.int_min <= token.value < self.limits.int_max
            ):
                raise ExprError(
                    Code.INT_RANGE,
                    token.start,
                    token.end,
                    min=self.limits.int_min,
                    max=self.limits.int_max - 1,
                )
            return self.node(Literal(token.value, token.start, token.end))
        if kind in (Tok.TRUE, Tok.FALSE):
            return self.node(Literal(kind is Tok.TRUE, token.start, token.end))
        if kind is Tok.NAME:
            assert isinstance(token.value, str)
            return self.node(Name(token.value, token.start, token.end))
        if kind is Tok.LPAREN:
            inner = self.expression(0, nesting + 1)
            # Parentheses make no node.
            self.expect(Tok.RPAREN, token)
            return inner
        # "not" may follow "not" ("not not x", as in Python) but no operator that binds harder.
        if kind is Tok.NOT and min_bp <= BP_NOT:
            operand = self.expression(BP_NOT, nesting + 1)
            return self.node(Unary("not", operand, token.start, operand.end))
        if kind is Tok.OP and token.value in ("-", "+", "~"):
            operand = self.expression(BP_UNARY, nesting + 1)
            assert isinstance(token.value, str)
            return self.node(Unary(token.value, operand, token.start, operand.end))
        if kind is Tok.END:
            raise ExprError(Code.EXPECTED_EXPRESSION, token.start, token.end)
        raise ExprError(Code.UNEXPECTED_TOKEN, token.start, token.end, token=self.text(token))

    def call(self, callee: Name, nesting: int) -> Node:
        opener = self.advance()
        args: list[Node] = []
        if self.peek().kind is not Tok.RPAREN:
            while True:
                args.append(self.expression(0, nesting + 1))
                if self.peek().kind is not Tok.COMMA:
                    break
                self.advance()
        close = self.expect(Tok.RPAREN, opener)
        # The callee name was counted as a Name node; the call replaces it.
        self.nodes -= 1
        return self.node(Call(callee.name, tuple(args), callee.start, close.end))

    def subscript(self, target: Node, nesting: int) -> Node:
        opener = self.advance()
        lower: Node | None = None
        if self.peek().kind is not Tok.COLON:
            lower = self.expression(0, nesting + 1)
            if self.peek().kind is not Tok.COLON:
                close = self.expect(Tok.RBRACKET, opener)
                return self.node(Index(target, lower, target.start, close.end))
        self.advance()
        upper = None
        if self.peek().kind is not Tok.RBRACKET:
            upper = self.expression(0, nesting + 1)
        close = self.expect(Tok.RBRACKET, opener)
        return self.node(Slice(target, lower, upper, target.start, close.end))
