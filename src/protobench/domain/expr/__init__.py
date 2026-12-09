"""Safe expression language (architecture section 4, A22-A26): an own lexer, a Pratt parser
and a tree-walking evaluator over a read-only scope. No ``eval``, ``exec``, ``compile`` or
Python ``ast`` touches user text; there is no attribute access, no loop and no user function.

Typical use (computed fields, program conditions, series)::

    expression = parse("sum8(frame[1:]) ^ 0xFF")      # ExprError on a defect or a limit
    value = evaluate(expression, {"frame": b"..."}, Environment(mode=Mode.SEND, counter=c))

Every failure is an :class:`ExprError` with a message key (:class:`Code`), arguments and the
source span; :meth:`ExprError.to_issue` turns it into a validation issue."""

from protobench.domain.expr.errors import Code, ExprError
from protobench.domain.expr.evaluator import CONSTANTS, evaluate
from protobench.domain.expr.functions import (
    BUILTINS,
    CallSite,
    ChecksumHook,
    Clock,
    Counter,
    Environment,
    FixedClock,
    Function,
    FunctionRegistry,
    Mode,
    StepCounter,
)
from protobench.domain.expr.limits import DEFAULT_LIMITS, UNITS_PER_STEP, Budget, Limits
from protobench.domain.expr.nodes import Node, Value
from protobench.domain.expr.parser import Expression, parse

__all__ = [
    "BUILTINS",
    "CONSTANTS",
    "DEFAULT_LIMITS",
    "Budget",
    "CallSite",
    "ChecksumHook",
    "Clock",
    "Code",
    "Counter",
    "Environment",
    "ExprError",
    "Expression",
    "FixedClock",
    "Function",
    "FunctionRegistry",
    "Limits",
    "Mode",
    "Node",
    "StepCounter",
    "UNITS_PER_STEP",
    "Value",
    "evaluate",
    "parse",
]
