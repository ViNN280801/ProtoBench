"""Lexer and Pratt parser of the expression language: tokens, precedence, limits, errors."""

from __future__ import annotations

import sys
from typing import Any

import pytest

from protobench.domain.expr import Code, ExprError, Limits, parse
from protobench.domain.expr.lexer import RESERVED, Tok, char_class, tokenize
from protobench.domain.expr.nodes import Binary, Call, Conditional, Index, Literal, Logic, Name
from protobench.domain.expr.nodes import Node, Slice, Unary


def shape(node: Node) -> object:
    """A compact nested tuple of the tree for precedence assertions."""
    match node:
        case Literal():
            return node.value
        case Name():
            return node.name
        case Unary():
            return (node.op, shape(node.operand))
        case Binary() | Logic():
            return (node.op, shape(node.left), shape(node.right))
        case Conditional():
            return ("if", shape(node.then), shape(node.test), shape(node.other))
        case Call():
            return (node.name, *(shape(a) for a in node.args))
        case Index():
            return ("[]", shape(node.target), shape(node.index))
        case Slice():
            lower = None if node.lower is None else shape(node.lower)
            upper = None if node.upper is None else shape(node.upper)
            return ("[:]", shape(node.target), lower, upper)


def tree(source: str) -> object:
    return shape(parse(source).root)


def code_of(source: str, limits: Limits | None = None) -> tuple[Code, int, int]:
    with pytest.raises(ExprError) as info:
        parse(source, limits or Limits())
    return info.value.code, info.value.start, info.value.end


@pytest.mark.parametrize(
    ("source", "kinds"),
    [
        ("1 + x", [Tok.INT, Tok.OP, Tok.NAME, Tok.END]),
        ("a.b.c", [Tok.NAME, Tok.END]),
        ("True False and or not if else", [Tok.TRUE, Tok.FALSE, Tok.AND, Tok.OR, Tok.NOT]),
        ("( ) [ ] , :", [Tok.LPAREN, Tok.RPAREN, Tok.LBRACKET, Tok.RBRACKET, Tok.COMMA]),
        ("1.5 .5 5. 1e3 2E-2", [Tok.FLOAT] * 5),
        ('\'a\' "b" x"01"', [Tok.STR, Tok.STR, Tok.BYTES]),
    ],
)
def test_token_kinds(source: str, kinds: list[Tok]) -> None:
    assert [t.kind for t in tokenize(source)][: len(kinds)] == kinds


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("0x1F", 31),
        ("0b101", 5),
        ("0", 0),
        ("42", 42),
        ("1.25", 1.25),
        ("1e-400", 0.0),
        ("'a\\n\\t\\r\\0\\\\\\'\\\"'", "a\n\t\r\0\\'\""),
        ("'\\x41'", "A"),
        ('x"02 1C"', b"\x02\x1c"),
        ('x""', b""),
        ("a.b", "a.b"),
        ("x1_y", "x1_y"),
    ],
)
def test_literal_values(source: str, value: object) -> None:
    token = tokenize(source)[0]
    assert token.value == value
    assert (token.start, token.end) == (0, len(source))


def test_operators_maximal_munch() -> None:
    ops = [t.value for t in tokenize("** // << >> <= >= == != + - * / % < > & | ^ ~")[:-1]]
    assert ops == "** // << >> <= >= == != + - * / % < > & | ^ ~".split()


def test_char_class_non_ascii_is_zero() -> None:
    assert char_class("\u0436") == 0
    assert char_class("a") != 0


@pytest.mark.parametrize(
    ("source", "code", "start", "end"),
    [
        ("1 $ 2", Code.UNEXPECTED_CHAR, 2, 3),
        ("\u0436", Code.UNEXPECTED_CHAR_CODE, 0, 1),
        ("012", Code.BAD_NUMBER, 0, 3),
        ("12ab", Code.BAD_NUMBER, 0, 4),
        ("1.2.3", Code.BAD_NUMBER, 0, 5),
        ("0x", Code.BAD_NUMBER, 0, 2),
        ("0xg", Code.BAD_NUMBER, 0, 3),
        ("1e", Code.BAD_NUMBER, 0, 2),
        ("1e+", Code.BAD_NUMBER, 0, 3),
        ("1e400", Code.FLOAT_NOT_FINITE, 0, 5),
        ("'abc", Code.UNTERMINATED_STRING, 0, 4),
        ("'a\nb'", Code.UNTERMINATED_STRING, 0, 2),
        ("'\\q'", Code.BAD_ESCAPE, 1, 3),
        ("'\\x4'", Code.BAD_ESCAPE, 1, 3),
        ('x"0"', Code.BAD_BYTES_LITERAL, 2, 4),
        ('x"zz"', Code.BAD_BYTES_LITERAL, 2, 4),
        ('x"01', Code.UNTERMINATED_STRING, 0, 4),
        ("__import__", Code.RESERVED_NAME, 0, 10),
        ("a.__class__", Code.RESERVED_NAME, 2, 11),
        ("_x", Code.RESERVED_NAME, 0, 2),
        ("lambda", Code.RESERVED_NAME, 0, 6),
        ("None", Code.RESERVED_NAME, 0, 4),
    ],
)
def test_lexer_errors(source: str, code: Code, start: int, end: int) -> None:
    assert code_of(source) == (code, start, end)


@pytest.mark.parametrize(
    ("source", "start", "code"),
    [
        ("'a\ud800b'", 2, "D800"),
        ("'\\\ud800'", 2, "D800"),
        ('"\udfff"', 1, "DFFF"),
        ("\udc00", 0, "DC00"),
        ("1 + \udbff", 4, "DBFF"),
    ],
)
def test_lone_surrogates_are_refused(source: str, start: int, code: str) -> None:
    with pytest.raises(ExprError) as info:
        parse(source)
    error = info.value
    assert (error.code, error.start, error.end) == (Code.SURROGATE, start, start + 1)
    assert error.arguments() == {"code": code}


def test_a_character_outside_the_bmp_is_one_character_of_a_string() -> None:
    assert tokenize("'\U0001f600'")[0].value == "\U0001f600"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_chars", 0),
        ("max_chars", 4301),
        ("max_nodes", 0),
        ("max_depth", 0),
        ("max_depth", 129),
        ("max_value_bytes", 0),
        ("max_steps", 0),
        ("max_int_exponent", -1),
        ("max_int_exponent", 1025),
        ("max_shift", -1),
        ("max_shift", 1025),
        ("int_min", 1),
        ("int_min", -(2**1024) - 1),
        ("int_max", 0),
        ("int_max", 2**1024 + 1),
    ],
)
def test_limits_refuse_values_out_of_range(field: str, value: int) -> None:
    arguments: dict[str, Any] = {field: value}
    with pytest.raises(ValueError, match=field):
        Limits(**arguments)


@pytest.mark.parametrize("field", ["max_chars", "max_steps", "int_max"])
def test_limits_refuse_a_value_that_is_not_an_int(field: str) -> None:
    for value in (True, 1.0, "10"):
        arguments: dict[str, Any] = {field: value}
        with pytest.raises(TypeError, match=field):
            Limits(**arguments)


def test_limits_accept_their_borders() -> None:
    Limits(max_chars=1, max_nodes=1, max_depth=1, max_value_bytes=1, max_steps=1)
    Limits(max_int_exponent=0, max_shift=0, int_min=0, int_max=1)
    Limits(max_chars=4300, max_depth=128, max_int_exponent=1024, max_shift=1024)
    Limits(int_min=-(2**1024), int_max=2**1024)


def test_limits_follow_the_int_digit_limit_of_python() -> None:
    """CPython refuses to read an int of more than ``sys.get_int_max_str_digits()`` digits,
    so a longer source could hold a literal the lexer cannot convert."""
    old = sys.get_int_max_str_digits()
    try:
        sys.set_int_max_str_digits(5000)
        assert Limits(max_chars=5000).max_chars == 5000
        with pytest.raises(ValueError, match="max_chars"):
            Limits(max_chars=5001)
        sys.set_int_max_str_digits(0)
        assert Limits(max_chars=100_000).max_chars == 100_000
    finally:
        sys.set_int_max_str_digits(old)
    limits = Limits(max_chars=4300)
    assert code_of("9" * 4300, limits)[0] is Code.INT_RANGE


@pytest.mark.parametrize(
    ("source", "code", "start", "args"),
    [
        ("x = 2", Code.USE_EQUALS, 2, {}),
        ("x=2", Code.USE_EQUALS, 1, {}),
        ("1 $ 2", Code.UNEXPECTED_CHAR, 2, {"char": "$"}),
        ("a ? b", Code.UNEXPECTED_CHAR, 2, {"char": "?"}),
        # Look-alikes: a Cyrillic letter, a full-width digit.
        ("\u0441 + 1", Code.UNEXPECTED_CHAR_CODE, 0, {"char": "\u0441", "code": "0441"}),
        ("1 + \uff11", Code.UNEXPECTED_CHAR_CODE, 4, {"char": "\uff11", "code": "FF11"}),
        # Invisible: controls, spaces, zero-width and format characters, combining marks.
        ("1\u00a0+ 2", Code.INVISIBLE_CHAR, 1, {"code": "00A0"}),
        ("\x00", Code.INVISIBLE_CHAR, 0, {"code": "0000"}),
        ("1\x0b", Code.INVISIBLE_CHAR, 1, {"code": "000B"}),
        ("\x7f", Code.INVISIBLE_CHAR, 0, {"code": "007F"}),
        ("a\u200b", Code.INVISIBLE_CHAR, 1, {"code": "200B"}),
        ("\ufeff1", Code.INVISIBLE_CHAR, 0, {"code": "FEFF"}),
        ("a\u0301", Code.INVISIBLE_CHAR, 1, {"code": "0301"}),
        ("1\u2028", Code.INVISIBLE_CHAR, 1, {"code": "2028"}),
    ],
)
def test_refused_characters_are_named_safely(
    source: str, code: Code, start: int, args: dict[str, str]
) -> None:
    """An invisible character is shown by its code point only, a non-ASCII one with it, so a
    message never carries a control character or a letter that looks like a Latin one."""
    with pytest.raises(ExprError) as info:
        parse(source)
    error = info.value
    assert (error.code, error.start, error.end, error.arguments()) == (
        code,
        start,
        start + 1,
        args,
    )


def test_inside_a_string_any_visible_or_invisible_character_is_text() -> None:
    assert tokenize("'\u00a0\u0441\u200b='")[0].value == "\u00a0\u0441\u200b="


def test_length_limit_is_inclusive() -> None:
    parse("1" + " " * 999)
    assert code_of("1" + " " * 1000)[0] is Code.TOO_LONG


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("1 + 2 * 3", ("+", 1, ("*", 2, 3))),
        ("1 - 2 - 3", ("-", ("-", 1, 2), 3)),
        ("-2 ** 2", ("-", ("**", 2, 2))),
        ("2 ** -1", ("**", 2, ("-", 1))),
        ("2 ** 3 ** 2", ("**", 2, ("**", 3, 2))),
        ("2 ** -1 * 3", ("*", ("**", 2, ("-", 1)), 3)),
        ("a | b ^ c & d", ("|", "a", ("^", "b", ("&", "c", "d")))),
        ("a & b << 1 + 2", ("&", "a", ("<<", "b", ("+", 1, 2)))),
        ("a == b | c", ("==", "a", ("|", "b", "c"))),
        ("not a == b", ("not", ("==", "a", "b"))),
        ("not a and b or c", ("or", ("and", ("not", "a"), "b"), "c")),
        ("a or b and c", ("or", "a", ("and", "b", "c"))),
        ("a and not b", ("and", "a", ("not", "b"))),
        ("not not a", ("not", ("not", "a"))),
        ("not not not a == b", ("not", ("not", ("not", ("==", "a", "b"))))),
        ("a and not not b", ("and", "a", ("not", ("not", "b")))),
        ("not not a or b", ("or", ("not", ("not", "a")), "b")),
        ("1 if a or b else 2 if c else 3", ("if", 1, ("or", "a", "b"), ("if", 2, "c", 3))),
        ("~-+x", ("~", ("-", ("+", "x")))),
        ("f(1, 2 + 3)", ("f", 1, ("+", 2, 3))),
        ("f()", ("f",)),
        ("b[1][2]", ("[]", ("[]", "b", 1), 2)),
        ("b[1:]", ("[:]", "b", 1, None)),
        ("b[:2]", ("[:]", "b", None, 2)),
        ("b[:]", ("[:]", "b", None, None)),
        ("-b[0] ** 2", ("-", ("**", ("[]", "b", 0), 2))),
        ("(1 + 2) * 3", ("*", ("+", 1, 2), 3)),
        ("a // b % c / d", ("/", ("%", ("//", "a", "b"), "c"), "d")),
        ("a >> 1 < 2", ("<", (">>", "a", 1), 2)),
        ("True != False", ("!=", True, False)),
    ],
)
def test_precedence(source: str, expected: object) -> None:
    assert tree(source) == expected


@pytest.mark.parametrize(
    ("source", "code"),
    [
        ("", Code.EXPECTED_EXPRESSION),
        ("1 +", Code.EXPECTED_EXPRESSION),
        ("1 2", Code.UNEXPECTED_TOKEN),
        (")", Code.UNEXPECTED_TOKEN),
        ("(1", Code.EXPECTED_CLOSING),
        ("f(1", Code.EXPECTED_CLOSING),
        ("b[1", Code.EXPECTED_CLOSING),
        ("b[1:2", Code.EXPECTED_CLOSING),
        ("a < b < c", Code.CHAINED_COMPARISON),
        ("a == b != c", Code.CHAINED_COMPARISON),
        ("a == not b", Code.UNEXPECTED_TOKEN),
        ("1 if a", Code.UNEXPECTED_TOKEN),
        ("(1)(2)", Code.NOT_CALLABLE),
        ("f(1)(2)", Code.NOT_CALLABLE),
        ("f(1,)", Code.UNEXPECTED_TOKEN),
        ("2 ** not a", Code.UNEXPECTED_TOKEN),
        ("- not a", Code.UNEXPECTED_TOKEN),
        ("a < not not b", Code.UNEXPECTED_TOKEN),
    ],
)
def test_parse_errors(source: str, code: Code) -> None:
    assert code_of(source)[0] is code


def test_parse_error_positions() -> None:
    assert code_of("1 2") == (Code.UNEXPECTED_TOKEN, 2, 3)
    assert code_of("(1 + 2") == (Code.EXPECTED_CLOSING, 0, 6)
    assert code_of("1 +") == (Code.EXPECTED_EXPRESSION, 3, 3)


def test_node_limit_is_inclusive() -> None:
    limits = Limits(max_nodes=5, max_depth=100)
    expression = parse("1 + 2 + 3", limits)
    assert expression.node_count == 5
    assert code_of("1 + 2 + 3 + 4", limits)[0] is Code.TOO_MANY_NODES
    # The callee name of a call is not a node of its own.
    assert parse("f(1, 2)", Limits(max_nodes=3)).node_count == 3


def test_depth_limit_counts_tree_depth() -> None:
    limits = Limits(max_depth=3)
    assert parse("1 + 2 + 3", limits).depth == 3
    assert code_of("1 + 2 + 3 + 4", limits)[0] is Code.TOO_DEEP
    assert parse("-(1)", limits).depth == 2


def test_depth_limit_counts_parentheses() -> None:
    parse("(" * 31 + "1" + ")" * 31)
    assert code_of("(" * 32 + "1" + ")" * 32)[0] is Code.TOO_DEEP
    assert code_of("-" * 500 + "1")[0] is Code.TOO_DEEP


def test_int_literal_range() -> None:
    assert tree(str(2**64 - 1)) == 2**64 - 1
    assert code_of(str(2**64))[0] is Code.INT_RANGE
    assert code_of("0x1" + "0" * 16)[0] is Code.INT_RANGE


def test_expression_keeps_source() -> None:
    assert parse("1+1").source == "1+1"


# Killers of hand mutants that survived the unit suite (each row names what it pins).


def test_a_dotted_segment_cannot_start_with_a_digit() -> None:
    assert code_of("a.1b") == (Code.BAD_NUMBER, 1, 4)


@pytest.mark.parametrize("word", sorted(RESERVED))
def test_every_reserved_word_is_refused(word: str) -> None:
    assert code_of(f"1 + {word}") == (Code.RESERVED_NAME, 4, 4 + len(word))


@pytest.mark.parametrize(
    ("source", "code", "start", "end"),
    [
        ("'a\rb'", Code.UNTERMINATED_STRING, 0, 2),
        ('x"0A\tFF"', Code.BAD_BYTES_LITERAL, 4, 6),
    ],
)
def test_line_breaks_and_tabs_end_literals(source: str, code: Code, start: int, end: int) -> None:
    assert code_of(source) == (code, start, end)


@pytest.mark.parametrize(
    ("source", "value"), [('X"0a"', b"\n"), ("0X1f", 31), ("0B11", 3), ("0x1F", 31)]
)
def test_upper_case_prefixes(source: str, value: object) -> None:
    assert tokenize(source)[0].value == value


def test_message_arguments_from_the_source_are_cut() -> None:
    with pytest.raises(ExprError) as info:
        parse("'\\q" + "z" * 50 + "'")
    assert info.value.arguments() == {"text": "\\q"}
    with pytest.raises(ExprError) as info:
        parse("1 '" + "y" * 900 + "'")
    assert info.value.arguments() == {"token": "'" + "y" * 19}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("~2 * 3", ("*", ("~", 2), 3)),
        ("-7 % 2", ("%", ("-", 7), 2)),
        ("-7 // 2", ("//", ("-", 7), 2)),
        ("a or b or c", ("or", ("or", "a", "b"), "c")),
        ("a and b and c", ("and", ("and", "a", "b"), "c")),
    ],
)
def test_unary_binds_harder_than_a_term_and_logic_is_left_associative(
    source: str, expected: object
) -> None:
    assert tree(source) == expected


def test_a_bare_conditional_cannot_be_a_condition() -> None:
    assert code_of("1 if t if t else t else 2")[0] is Code.UNEXPECTED_TOKEN
    assert tree("1 if (t if t else t) else 2") == ("if", 1, ("if", "t", "t", "t"), 2)


def test_chained_comparison_span() -> None:
    assert code_of("a < b < c") == (Code.CHAINED_COMPARISON, 0, 7)


def test_int_literal_range_names_the_largest_int() -> None:
    with pytest.raises(ExprError) as info:
        parse(str(2**64))
    assert info.value.arguments() == {"max": str(2**64 - 1), "min": str(-(2**63))}
