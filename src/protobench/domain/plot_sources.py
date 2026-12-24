"""Series source expressions for plots (PS 7, S6): field or expression over fields."""

from __future__ import annotations

import re

from protobench.domain.expr import ExprError, parse
from protobench.domain.validation import Issue, issue

_ASSIGN_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?![=<>!])(.*?)\s*$", re.DOTALL)
MAX_EXPRESSION_CHARS = 4096


def parse_series_expression(text: object) -> tuple[str, tuple[Issue, ...]]:
    """Return the bare expression body (without an optional ``A = `` prefix) and issues.

    ``A = -log10(I / I0)`` and ``-log10(I / I0)`` both yield ``-log10(I / I0)``. The body is
    parsed with the W21 expression parser to refuse syntax errors early. Comparison
    expressions such as ``A == 1`` are left untouched as ordinary expressions.
    """
    if not isinstance(text, str):
        return "", (issue("plots.err.bad_type"),)
    if len(text) > MAX_EXPRESSION_CHARS:
        return "", (issue("plots.err.too_large"),)
    body = text.strip()
    match = _ASSIGN_RE.match(text)
    if match is not None:
        body = match.group(2).strip()
        for idx, ch in enumerate(body):
            if ch == "=" and not _part_of_comparison(body, idx):
                return "", (issue("plots.err.expression"),)
    if not body:
        return "", (issue("plots.err.expression"),)
    try:
        parse(body)
    except ExprError as exc:
        return "", (exc.to_issue(),)
    return body, ()


def _part_of_comparison(body: str, index: int) -> bool:
    prev = body[index - 1] if index > 0 else ""
    nxt = body[index + 1] if index + 1 < len(body) else ""
    return prev in "<>!=" or nxt == "="
