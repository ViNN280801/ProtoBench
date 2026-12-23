"""Stream framer combining W16 framing with W23 decode, matching and unsolicited routing."""

from dataclasses import replace

from protobench.domain.model.layout import Block
from protobench.domain.model.types import Invalid
from protobench.domain.receive.fields import DecodeResult
from protobench.domain.receive.response import ResponsePlan
from protobench.domain.receive.settings import ReceivePlan
from protobench.domain.receive.stream import Deframer, Received
from protobench.domain.validation import Issue, issue


class ResponseFramer:
    """Per-peer, per-connection incremental framer. Runs in the channel worker thread."""

    def __init__(self, plan: ResponsePlan, datagram: bool = False) -> None:
        self.plan = plan
        self._d = self._make_deframer(datagram)
        self._errors = 0

    def _make_deframer(self, datagram: bool) -> Deframer:
        blocks: tuple[Block, ...] | None = (
            self.plan.blocks
            if self.plan.blocks is not None and not self.plan.alternatives
            else None
        )
        if blocks is None and self._needs_explicit_range_blocks():
            blocks = self.plan.blocks or (
                self.plan.alternatives[0] if self.plan.alternatives else None
            )
        last: Invalid | None = None
        for candidate in [blocks, None] if blocks is not None else [None]:
            try:
                fplan = ReceivePlan(
                    self.plan.settings,
                    candidate,
                    self.plan.command_code,
                    "next",
                    self.plan.tables,
                    self.plan.message,
                    self.plan.padded,
                    self.plan.compiler,
                    framing_only=True,
                )
                return Deframer(fplan, datagram=datagram)
            except Invalid as exc:
                last = exc
        raise last if last is not None else Invalid(issue("receive.error.setting"))

    def _needs_explicit_range_blocks(self) -> bool:
        esc = self.plan.settings.escaping
        return bool(esc.enabled and esc.range is not None)

    @property
    def errors(self) -> int:
        return self._errors

    @property
    def stopped(self) -> bool:
        return self._d.stopped

    @property
    def at_boundary(self) -> bool:
        return self._d.at_boundary

    @property
    def due_ns(self) -> int | None:
        return self._d.due_ns

    def feed(self, data: bytes, t_ns: int, *, complete: bool = True) -> list[Received]:
        return self._wrap(self._d.feed(data, t_ns, complete=complete))

    def poll(self, t_ns: int) -> list[Received]:
        return self._wrap(self._d.poll(t_ns))

    def finish(self, t_ns: int) -> list[Received]:
        return self._wrap(self._d.finish(t_ns))

    def _wrap(self, frames: list[Received]) -> list[Received]:
        out = [self._route(base) for base in frames]
        self._errors += sum(item.problem is not None for item in out)
        return out

    @staticmethod
    def _try(plan: ResponsePlan, data: bytes) -> tuple[DecodeResult | None, bool, Issue | None]:
        try:
            result = plan.decode(data)
        except Invalid as exc:
            return None, False, exc.problem
        ok, match_problem = plan.match_eval(data, result)
        return result, ok, match_problem

    def _inbound_hits(self, data: bytes) -> list[tuple[ResponsePlan, DecodeResult]]:
        hits: list[tuple[ResponsePlan, DecodeResult]] = []
        for rule in self.plan.inbound:
            result, ok, problem = self._try(rule, data)
            if problem is None and ok and result is not None:
                hits.append((rule, result))
        return hits

    def _route(self, base: Received) -> Received:
        data = base.logical
        if base.problem is not None:
            return replace(
                base,
                problem=base.problem,
                blocks=(),
                values=(),
                matches=False,
                decoded_response=True,
            )
        hits = self._inbound_hits(data)
        primary = None if self.plan.ambient else self.plan
        if primary is not None:
            p_res, p_ok, p_prob = self._try(primary, data)
            use_primary = p_res is not None and p_prob is None and p_ok
            if primary.match_mode == "next" and hits:
                use_primary = False
            if use_primary and p_res is not None:
                return self._from_result(base, p_res, primary.command_id, True, False)
            return self._fallback(base, p_prob, hits)
        return self._fallback(base, None, hits)

    @staticmethod
    def _from_result(
        base: Received,
        result: DecodeResult,
        command_id: str | None,
        matches: bool,
        unsolicited: bool,
    ) -> Received:
        return Received(
            wire=base.wire,
            logical=base.logical,
            t_ns=base.t_ns,
            problem=None,
            blocks=result.readings,
            matches=matches,
            values=result.values,
            command_id=command_id,
            unsolicited=unsolicited,
            decoded_response=True,
        )

    def _fallback(
        self,
        base: Received,
        primary_problem: Issue | None,
        hits: list[tuple[ResponsePlan, DecodeResult]],
    ) -> Received:
        if len(hits) == 1:
            rule, result = hits[0]
            return self._from_result(base, result, rule.command_id, False, True)
        problem = primary_problem
        if len(hits) > 1:
            problem = issue("receive.error.ambiguous", self.plan.command_id or "response")
        return Received(
            wire=base.wire,
            logical=base.logical,
            t_ns=base.t_ns,
            problem=problem,
            blocks=(),
            matches=False,
            values=(),
            command_id=None,
            unsolicited=True,
            decoded_response=True,
        )
