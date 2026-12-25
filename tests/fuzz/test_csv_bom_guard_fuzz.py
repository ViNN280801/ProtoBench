"""Pure fuzz for BOM-tolerant formula guard parity (no Qt imports)."""

from __future__ import annotations

from hypothesis import example, given, strategies as st

from protobench.application.export_layouts import guard_formula_text
from protobench.domain.program.journal import safe_csv_text
from protobench.infrastructure.capture import _safe

CHARS = st.text(
    alphabet=st.sampled_from(
        ["=", "+", "-", "@", " ", "\t", "\r", "\n", "\ufeff", "\x00", "'", "a", "1", "x"]
    ),
    max_size=40,
)


@given(body=CHARS, boms=st.integers(min_value=0, max_value=4))
@example(body="=7*6", boms=1)
@example(body="=cmd", boms=2)
@example(body="\t=HYPERLINK(x)", boms=1)
@example(body=" plain", boms=1)
@example(body="", boms=3)
def test_guard_parity_and_bom_invariant(body: str, boms: int) -> None:
    text = "\ufeff" * boms + body
    a = safe_csv_text(text)
    b = _safe(text)
    assert a == b == guard_formula_text(text)
    assert not a.startswith("\ufeff")
    risky = body.lstrip().startswith(("=", "+", "-", "@")) or body.startswith(("\t", "\r", "\n"))
    if risky and body.strip("\ufeff") != "":
        assert a.startswith("'")
