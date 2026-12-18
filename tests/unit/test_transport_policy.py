"""Application timing policy: scoped GIL switching and one injected clock."""

from __future__ import annotations

import pytest

from protobench.application.transport.policy import SwitchIntervalPolicy
from protobench.infrastructure.transports.clock import PerfCounterClock


class FakeSwitchInterval:
    def __init__(self, initial: float) -> None:
        self.value = initial
        self.writes: list[float] = []

    def get(self) -> float:
        return self.value

    def set(self, value: float) -> None:
        self.value = value
        self.writes.append(value)


def install(
    monkeypatch: pytest.MonkeyPatch, initial: float = 0.005
) -> tuple[SwitchIntervalPolicy, FakeSwitchInterval]:
    fake = FakeSwitchInterval(initial)
    monkeypatch.setattr("protobench.application.transport.policy.sys.getswitchinterval", fake.get)
    monkeypatch.setattr("protobench.application.transport.policy.sys.setswitchinterval", fake.set)
    return SwitchIntervalPolicy(), fake


def test_nested_scopes_restore_only_after_the_last_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, fake = install(monkeypatch)

    with policy.scoped():
        assert fake.value == 0.001
        with policy.scoped():
            assert fake.value == 0.001
        assert fake.value == 0.001
    assert fake.value == 0.005
    assert fake.writes == [0.001, 0.005]


def test_an_external_interval_change_is_not_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, fake = install(monkeypatch)

    with policy.scoped():
        fake.set(0.002)
    assert fake.value == 0.002
    assert fake.writes == [0.001, 0.002]


def test_an_already_finer_interval_is_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy, fake = install(monkeypatch, 0.0005)

    with policy.scoped():
        assert fake.value == 0.0005
    assert fake.writes == []


def test_scope_restores_after_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    policy, fake = install(monkeypatch)

    with pytest.raises(RuntimeError, match="stop"):
        with policy.scoped():
            raise RuntimeError("stop")
    assert fake.value == 0.005


def test_clock_delegates_to_perf_counter_ns(monkeypatch: pytest.MonkeyPatch) -> None:
    values = iter([10, 25])
    monkeypatch.setattr(
        "protobench.infrastructure.transports.clock.time.perf_counter_ns",
        lambda: next(values),
    )
    clock = PerfCounterClock()
    assert clock.monotonic_ns() == 10
    assert clock.monotonic_ns() == 25
