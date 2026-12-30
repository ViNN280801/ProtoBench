"""Syntax tree of the expression language. Nodes are immutable values; ``start`` and ``end``
are offsets into the source (end exclusive) for diagnostics."""

from __future__ import annotations

from dataclasses import dataclass

type Value = bool | int | float | bytes | str
"""Every value an expression can produce. ``bool`` is a type of its own here, not an int."""


@dataclass(frozen=True, slots=True)
class Literal:
    """A number, string, bytes literal, ``True`` or ``False``."""

    value: Value
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Name:
    """A read-only name of the scope or a constant; dotted names are one name."""

    name: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Unary:
    """``-x``, ``+x``, ``~x`` and ``not x``."""

    op: str
    operand: Node
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Binary:
    """Arithmetic, bitwise and comparison operators; ``op`` is the operator text."""

    op: str
    left: Node
    right: Node
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Logic:
    """``and`` / ``or`` with short-circuit evaluation; both operands are bool."""

    op: str
    left: Node
    right: Node
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Conditional:
    """``then if test else other``."""

    then: Node
    test: Node
    other: Node
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Call:
    """A call of a whitelisted function by name; nothing else is callable."""

    name: str
    args: tuple[Node, ...]
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Index:
    """``target[index]``."""

    target: Node
    index: Node
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Slice:
    """``target[lower:upper]``; a missing bound is ``None``. No step."""

    target: Node
    lower: Node | None
    upper: Node | None
    start: int
    end: int


type Node = Literal | Name | Unary | Binary | Logic | Conditional | Call | Index | Slice


def children(node: Node) -> tuple[Node, ...]:
    """The direct children of ``node`` in source order."""
    match node:
        case Literal() | Name():
            return ()
        case Unary():
            return (node.operand,)
        case Binary() | Logic():
            return (node.left, node.right)
        case Conditional():
            return (node.then, node.test, node.other)
        case Call():
            return node.args
        case Index():
            return (node.target, node.index)
        case Slice():
            return tuple(n for n in (node.target, node.lower, node.upper) if n is not None)
