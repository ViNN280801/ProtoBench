"""Hand-written lexer: one pass over the source, character classes from a table, keywords
looked up after a name is read (the Clang ``Lexer`` / ``CharInfo`` / ``IdentifierTable``
scheme). Locations are offsets into the source.

Declared profile: names are ASCII ``[A-Za-z_][A-Za-z0-9_]*`` joined by dots
(``blk.crc``, ``role.command.field``); a dotted name is one token, never attribute access.
A name segment that starts with ``_`` is refused, so no dunder can be written at all."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from enum import Enum, auto

from protobench.domain.expr.errors import Code, ExprError
from protobench.domain.expr.limits import DEFAULT_LIMITS, Limits


class Tok(Enum):
    """Token kinds."""

    INT = auto()
    FLOAT = auto()
    STR = auto()
    BYTES = auto()
    NAME = auto()
    TRUE = auto()
    FALSE = auto()
    AND = auto()
    OR = auto()
    NOT = auto()
    IF = auto()
    ELSE = auto()
    OP = auto()
    LPAREN = auto()
    RPAREN = auto()
    LBRACKET = auto()
    RBRACKET = auto()
    COMMA = auto()
    COLON = auto()
    END = auto()


@dataclass(frozen=True, slots=True)
class Token:
    """One token: kind, source span and, for literals, names and operators, its value."""

    kind: Tok
    start: int
    end: int
    value: int | float | str | bytes | None = None


KEYWORDS = {
    "True": Tok.TRUE,
    "False": Tok.FALSE,
    "and": Tok.AND,
    "or": Tok.OR,
    "not": Tok.NOT,
    "if": Tok.IF,
    "else": Tok.ELSE,
}
# Python keywords the language does not have; refused as names so that a later version can
# give them a meaning without breaking a saved expression.
RESERVED = frozenset(
    {"None", "lambda", "import", "for", "while", "in", "is", "def", "class", "return", "yield"}
)

# Character classes (Clang CharInfo): one table lookup per character.
_SPACE, _DIGIT, _LETTER, _PUNCT = 1, 2, 4, 8
_TABLE = [0] * 128
for _c in " \t\r\n":
    _TABLE[ord(_c)] = _SPACE
for _c in "0123456789":
    _TABLE[ord(_c)] = _DIGIT
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_":
    _TABLE[ord(_c)] = _LETTER
for _c in "+-*/%<>=!&|^~()[],:":
    _TABLE[ord(_c)] = _PUNCT
_CLASS = tuple(_TABLE)

# Longest operators first: the lexer takes the longest match (maximal munch).
_OPERATORS: tuple[str, ...] = (
    *("**", "//", "<<", ">>", "<=", ">=", "==", "!="),
    *("+", "-", "*", "/", "%", "<", ">", "&", "|", "^", "~"),
)
_SINGLE = {
    "(": Tok.LPAREN,
    ")": Tok.RPAREN,
    "[": Tok.LBRACKET,
    "]": Tok.RBRACKET,
    ",": Tok.COMMA,
    ":": Tok.COLON,
}
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\", "'": "'", '"': '"'}
_HEX = "0123456789abcdefABCDEF"


def char_class(ch: str) -> int:
    """Class bits of one character; every non-ASCII character is 0 (not part of a token)."""
    code = ord(ch)
    return _CLASS[code] if code < 128 else 0


def is_surrogate(ch: str) -> bool:
    """A code point of U+D800..U+DFFF: JSON text such as ``"\\ud800"`` loads as one, and it
    cannot be written as UTF-8 later (a log, a CSV cell, a saved file)."""
    return 0xD800 <= ord(ch) <= 0xDFFF


def surrogate_error(ch: str, start: int) -> ExprError:
    """The error of a lone surrogate ``ch`` at ``start``."""
    return ExprError(Code.SURROGATE, start, start + 1, code=f"{ord(ch):04X}")


def _unexpected(ch: str, start: int) -> ExprError:
    """The error of a character outside the language. A lone ``=`` gets the hint to write
    ``==``; a control, space, format or combining character is named by its code point
    only, any other non-ASCII character with it (a Cyrillic letter looks like a Latin one)."""
    end = start + 1
    if ch == "=":
        return ExprError(Code.USE_EQUALS, start, end)
    code = f"{ord(ch):04X}"
    category = unicodedata.category(ch)
    if category[0] in "CZ" or category in ("Mn", "Me"):
        return ExprError(Code.INVISIBLE_CHAR, start, end, code=code)
    if ch.isascii():
        return ExprError(Code.UNEXPECTED_CHAR, start, end, char=ch)
    return ExprError(Code.UNEXPECTED_CHAR_CODE, start, end, char=ch, code=code)


def tokenize(source: str, limits: Limits = DEFAULT_LIMITS) -> tuple[Token, ...]:
    """Split ``source`` into tokens ending with :attr:`Tok.END`.

    Raises :class:`ExprError` for a source over ``limits.max_chars``, a character outside the
    language, a malformed literal or a reserved name."""
    if len(source) > limits.max_chars:
        raise ExprError(Code.TOO_LONG, 0, len(source), count=limits.max_chars)
    return tuple(_Lexer(source).run())


class _Lexer:
    __slots__ = ("pos", "src")

    def __init__(self, source: str) -> None:
        self.src = source
        self.pos = 0

    def run(self) -> list[Token]:
        tokens: list[Token] = []
        src = self.src
        while True:
            while self.pos < len(src) and char_class(src[self.pos]) == _SPACE:
                self.pos += 1
            if self.pos >= len(src):
                tokens.append(Token(Tok.END, self.pos, self.pos))
                return tokens
            tokens.append(self.token())

    def token(self) -> Token:
        src, start = self.src, self.pos
        ch = src[start]
        cls = char_class(ch)
        if ch in "xX" and src.startswith('"', start + 1):
            return self.bytes_literal()
        if cls == _LETTER:
            return self.name()
        if cls == _DIGIT or (
            ch == "." and start + 1 < len(src) and char_class(src[start + 1]) == _DIGIT
        ):
            return self.number()
        if ch in "\"'":
            return self.string(ch)
        if ch in _SINGLE:
            self.pos += 1
            return Token(_SINGLE[ch], start, self.pos)
        for op in _OPERATORS:
            if src.startswith(op, start):
                self.pos += len(op)
                return Token(Tok.OP, start, self.pos, op)
        if is_surrogate(ch):
            raise surrogate_error(ch, start)
        raise _unexpected(ch, start)

    def _segment(self) -> None:
        src = self.src
        seg = self.pos
        while self.pos < len(src) and char_class(src[self.pos]) & (_LETTER | _DIGIT):
            self.pos += 1
        if src[seg] == "_":
            raise ExprError(Code.RESERVED_NAME, seg, self.pos, name=src[seg : self.pos])

    def name(self) -> Token:
        src, start = self.src, self.pos
        self._segment()
        while (
            self.pos + 1 < len(src)
            and src[self.pos] == "."
            and char_class(src[self.pos + 1]) == _LETTER
        ):
            self.pos += 1
            self._segment()
        text = src[start : self.pos]
        if text in KEYWORDS:
            return Token(KEYWORDS[text], start, self.pos)
        if text in RESERVED:
            raise ExprError(Code.RESERVED_NAME, start, self.pos, name=text)
        return Token(Tok.NAME, start, self.pos, text)

    def _digits(self, allowed: str) -> None:
        while self.pos < len(self.src) and self.src[self.pos] in allowed:
            self.pos += 1

    def number(self) -> Token:
        src, start = self.src, self.pos
        if src.startswith(("0x", "0X", "0b", "0B"), start):
            base = 16 if src[start + 1] in "xX" else 2
            self.pos += 2
            self._digits(_HEX if base == 16 else "01")
            body = src[start + 2 : self.pos]
            self._reject_tail(start)
            if not body:
                raise ExprError(Code.BAD_NUMBER, start, self.pos, text=src[start : self.pos])
            return Token(Tok.INT, start, self.pos, int(body, base))
        self._digits("0123456789")
        is_float = False
        if self.pos < len(src) and src[self.pos] == ".":
            is_float = True
            self.pos += 1
            self._digits("0123456789")
        if self.pos < len(src) and src[self.pos] in "eE":
            is_float = True
            self.pos += 1
            if self.pos < len(src) and src[self.pos] in "+-":
                self.pos += 1
            mark = self.pos
            self._digits("0123456789")
            if mark == self.pos:
                raise ExprError(Code.BAD_NUMBER, start, self.pos, text=src[start : self.pos])
        self._reject_tail(start)
        text = src[start : self.pos]
        if is_float:
            value = float(text)
            if value in (float("inf"), float("-inf")):
                raise ExprError(Code.FLOAT_NOT_FINITE, start, self.pos)
            return Token(Tok.FLOAT, start, self.pos, value)
        if len(text) > 1 and text[0] == "0":
            # Python refuses 012 as well: it would read as octal in C.
            raise ExprError(Code.BAD_NUMBER, start, self.pos, text=text)
        return Token(Tok.INT, start, self.pos, int(text))

    def _reject_tail(self, start: int) -> None:
        """A letter, digit or dot right after a number makes the whole run malformed."""
        src = self.src
        if self.pos < len(src) and (
            char_class(src[self.pos]) & (_LETTER | _DIGIT) or src[self.pos] == "."
        ):
            while self.pos < len(src) and (
                char_class(src[self.pos]) & (_LETTER | _DIGIT) or src[self.pos] == "."
            ):
                self.pos += 1
            raise ExprError(Code.BAD_NUMBER, start, self.pos, text=src[start : self.pos])

    def string(self, quote: str) -> Token:
        src, start = self.src, self.pos
        self.pos += 1
        out: list[str] = []
        while True:
            if self.pos >= len(src) or src[self.pos] in "\r\n":
                raise ExprError(Code.UNTERMINATED_STRING, start, self.pos)
            ch = src[self.pos]
            if ch == quote:
                self.pos += 1
                return Token(Tok.STR, start, self.pos, "".join(out))
            if is_surrogate(ch):
                raise surrogate_error(ch, self.pos)
            if ch != "\\":
                out.append(ch)
                self.pos += 1
                continue
            esc = src[self.pos + 1 : self.pos + 2]
            if esc and is_surrogate(esc):
                raise surrogate_error(esc, self.pos + 1)
            if esc in _ESCAPES:
                out.append(_ESCAPES[esc])
                self.pos += 2
            elif esc == "x" and _all_hex(src[self.pos + 2 : self.pos + 4]):
                out.append(chr(int(src[self.pos + 2 : self.pos + 4], 16)))
                self.pos += 4
            else:
                end = min(self.pos + 2, len(src))
                raise ExprError(Code.BAD_ESCAPE, self.pos, end, text=src[self.pos : end])

    def bytes_literal(self) -> Token:
        """``x"02 1C"``: hex digit pairs, spaces between pairs allowed."""
        src, start = self.src, self.pos
        self.pos += 2
        out = bytearray()
        while True:
            while self.pos < len(src) and src[self.pos] == " ":
                self.pos += 1
            if self.pos >= len(src):
                raise ExprError(Code.UNTERMINATED_STRING, start, self.pos)
            if src[self.pos] == '"':
                self.pos += 1
                return Token(Tok.BYTES, start, self.pos, bytes(out))
            pair = src[self.pos : self.pos + 2]
            if not _all_hex(pair):
                raise ExprError(Code.BAD_BYTES_LITERAL, self.pos, min(self.pos + 2, len(src)))
            out.append(int(pair, 16))
            self.pos += 2


def _all_hex(text: str) -> bool:
    return len(text) == 2 and all(c in _HEX for c in text)
