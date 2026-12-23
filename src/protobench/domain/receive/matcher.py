"""Bounded reply matchers: echo, fixed bytes, parameter codec bytes, safe regex or next frame."""

from dataclasses import dataclass
from time import thread_time_ns

from protobench.domain.model.types import Invalid
from protobench.domain.receive.settings import Search
from protobench.domain.validation import Issue, issue


@dataclass(frozen=True, slots=True)
class ResponseMatcher:
    mode: str
    offset: int = 0
    expected: bytes | None = None
    code: bytes | None = None
    search: Search | None = None
    budget_s: float = 0.05

    def matches(self, data: bytes, code_value: bytes | None = None) -> bool:
        if self.mode == "next":
            return True
        if self.mode == "echo":
            return self.code is not None and code_value == self.code
        if self.mode in ("fixed", "param"):
            expected = self.expected or b""
            return bool(expected) and data[self.offset : self.offset + len(expected)] == expected
        if self.mode == "regex":
            return self._regex(data)
        return False

    def evaluate(self, data: bytes, code_value: bytes | None = None) -> tuple[bool, Issue | None]:
        if self.mode == "regex":
            return self._regex_eval(data)
        return self.matches(data, code_value), None

    def _regex(self, data: bytes) -> bool:
        return self._regex_eval(data)[0]

    def _regex_eval(self, data: bytes) -> tuple[bool, Issue | None]:
        search = self.search
        if search is None:
            return False, None
        start = thread_time_ns()
        try:
            done = search(data, self.budget_s)
        except TimeoutError:
            return False, issue("receive.error.timeout")
        except Invalid as exc:
            return False, exc.problem
        if not done:
            return False, None
        if (thread_time_ns() - start) > self.budget_s * 1e9 * 2:
            return False, issue("receive.error.timeout")
        return True, None
