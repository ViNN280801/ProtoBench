"""Drift-free absolute period grid ``t0 + k*T`` and missed tick policies (A43, E17, A46).

Pure integer nanosecond arithmetic on the run clock: never sleeps and reads no clock.
A tick index is always computed as ``k`` from the anchor ``t0_ns``, never by adding ``T``
to the previous wake-up, so wake-up jitter never accumulates into phase drift.

Policies (ES 5.2 / E17):
- ``SKIP`` (default): missed grid instants are skipped and counted exactly in
  ``skipped_total``; the next tick stays on the original grid ``t0 + k*T`` (next grid
  instant strictly greater than or equal to ``now_ns``), with no catch-up burst.
- ``SHIFT``: an overrun starts the next iteration immediately at ``now_ns`` and moves
  the phase anchor so subsequent ticks fall at ``now_ns + m*T``; ``shift_ns`` records
  the phase movement and ``overrun_count`` counts the shift.
- ``STOP``: an overdue tick (``now_ns > due0``) yields ``STOP_OVERRUN`` so the loop's
  step error policy handles it.

``plan(now_ns)`` is pure and idempotent for a given grid state; ``commit(plan)`` applies
the launch and advances ``next_index``. This separation makes repeated timer events
and stale timer callbacks safe without double-counting skips.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from protobench.domain.model.experiment import OverrunPolicy

NS_PER_MS = 1_000_000
MIN_PERIOD_MS = 1  # E32 lower bound on loop period
MAX_DEPTH = 16  # E32 nesting depth limit
MAX_STEPS = 10_000  # E32 total steps limit
MAX_ROLES = 32  # E32 roles limit


def ceil_div(a: int, b: int) -> int:
    """Exact ceiling division for integer ``a`` and positive integer ``b``."""
    return -((-a) // b)


class GridPlanKind(StrEnum):
    LAUNCH = "launch"
    WAIT = "wait"
    STOP_OVERRUN = "stop_overrun"


@dataclass(frozen=True, slots=True)
class GridPlan:
    """Decision of :meth:`PeriodGrid.plan` for ``now_ns``.

    ``at_ns`` is the grid tick instant for ``LAUNCH``/``WAIT`` (on the ``t0 + k*T`` grid
    except after a SHIFT launch, where it equals the immediate ``now_ns``), ``index`` is
    the grid tick index ``k``, ``skipped`` is how many previously pending grid ticks
    are skipped by this launch, and ``shift_ns`` is the phase shift for SHIFT.
    """

    kind: GridPlanKind
    at_ns: int
    index: int
    skipped: int = 0
    shift_ns: int = 0


class PeriodGrid:
    """Absolute drift-free tick grid for one periodic loop."""

    __slots__ = ("next_index", "overrun_count", "period_ns", "policy", "skipped_total", "t0_ns")

    def __init__(
        self,
        t0_ns: int,
        period_ns: int,
        policy: OverrunPolicy = OverrunPolicy.SKIP,
    ) -> None:
        if period_ns < NS_PER_MS * MIN_PERIOD_MS:
            raise ValueError("period_ns must be at least 1 ms")
        self.t0_ns = t0_ns
        self.period_ns = period_ns
        self.policy = policy
        self.next_index = 0
        self.skipped_total = 0
        self.overrun_count = 0

    def tick_ns(self, index: int | None = None) -> int:
        """Absolute clock instant of grid tick ``index`` (default ``next_index``)."""
        k = self.next_index if index is None else index
        return self.t0_ns + k * self.period_ns

    def plan(self, now_ns: int) -> GridPlan:
        """Pure idempotent plan for the next grid event at ``now_ns``."""
        due0 = self.tick_ns(self.next_index)
        if now_ns < due0:
            return GridPlan(GridPlanKind.WAIT, due0, self.next_index, 0)
        if now_ns > due0 and self.policy is OverrunPolicy.STOP:
            return GridPlan(GridPlanKind.STOP_OVERRUN, now_ns, self.next_index, 0)
        if now_ns > due0 and self.policy is OverrunPolicy.SHIFT:
            return GridPlan(
                GridPlanKind.LAUNCH,
                now_ns,
                self.next_index,
                0,
                now_ns - due0,
            )
        k = max(self.next_index, ceil_div(now_ns - self.t0_ns, self.period_ns))
        due = self.tick_ns(k)
        skipped = k - self.next_index
        if due > now_ns:
            return GridPlan(GridPlanKind.WAIT, due, k, skipped)
        return GridPlan(GridPlanKind.LAUNCH, due, k, skipped)

    def commit(self, plan: GridPlan) -> None:
        """Commit a ``LAUNCH`` plan returned by :meth:`plan` (counts skips once)."""
        if plan.kind is not GridPlanKind.LAUNCH:
            raise ValueError("only a LAUNCH plan can be committed")
        if plan.shift_ns:
            self.t0_ns += plan.shift_ns
            self.overrun_count += 1
        if plan.skipped:
            self.skipped_total += plan.skipped
            self.overrun_count += 1
        self.next_index = plan.index + 1

    def reanchor(self, now_ns: int) -> None:
        """A46 / E26: restart phase at resume instant ``now_ns`` without a burst.

        The next tick (index ``next_index``) lands exactly on ``now_ns`` and following
        ticks keep the period ``T`` from there, so ticks missed during a 100 s pause do
        not fire in a catch-up burst.
        """
        self.t0_ns = now_ns - self.next_index * self.period_ns
