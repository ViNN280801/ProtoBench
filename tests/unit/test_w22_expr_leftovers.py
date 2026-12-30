from __future__ import annotations

import enum
from typing import cast
import tomllib

import pytest

from protobench_ui.resource_files import resources_dir
from protobench.domain.expr import (
    Budget,
    Value,
    Code,
    Environment,
    ExprError,
    Limits,
    Mode,
    evaluate,
    parse,
)
from protobench.domain.expr.functions import BUILTINS, CallSite, Function, Impl
from protobench.domain.frame.builder import build
from protobench.domain.model.layout import Field
from protobench.domain.model.protocol import Command, Parameter, Protocol
from protobench.domain.resolve.resolver import resolve


class _E(enum.StrEnum):
    A = "a"


class _BadHook:
    def __init__(self, value: object = 1, raises: bool = False) -> None:
        self.value = value
        self.raises = raises
        self.computed = 0

    def checksum(self, name: str, data: bytes) -> int | None:
        self.computed += 1
        if self.raises:
            raise ValueError("provider failed")
        return self.value  # type: ignore[return-value]


def _returner(value: object) -> Impl:
    def impl(_s: CallSite, _a: tuple[Value, ...]) -> Value:
        return cast(Value, value)

    return impl


def test_r4_extension_result_exact_types() -> None:
    for bad in (None, [1], _E.A, object()):
        env = Environment(functions=BUILTINS.extended(Function("f_bad", 0, 0, _returner(bad))))
        with pytest.raises(TypeError):
            evaluate(parse("f_bad()"), {}, env)
    env = Environment(functions=BUILTINS.extended(Function("f_sur", 0, 0, lambda s, a: "\ud800")))
    with pytest.raises(ExprError) as info:
        evaluate(parse("f_sur()"), {}, env)
    assert info.value.code is Code.SURROGATE


def test_r4_crc_type_and_provider_value_error_rules() -> None:
    hook = _BadHook(True)
    with pytest.raises(TypeError):
        evaluate(parse("crc('X', x\"00\")"), {}, Environment(checksums=hook))
    bad = _BadHook(raises=True)
    with pytest.raises(ExprError) as info:
        evaluate(parse("crc('X', x\"00\")"), {}, Environment(checksums=bad))
    assert info.value.code is Code.PROVIDER_UNAVAILABLE

    class BadCounter:
        def peek(self) -> int:
            raise ValueError("counter broke")

        def advance(self) -> int:
            raise ValueError("counter broke")

    with pytest.raises(ExprError) as cinfo:
        evaluate(parse("counter()"), {}, Environment(mode=Mode.PREVIEW, counter=BadCounter()))
    assert cinfo.value.code is Code.PROVIDER_UNAVAILABLE


def test_reserved_parameter_names_refused_by_frame_engine() -> None:
    for name in ("pi", "e", "len", "frame", "blk"):
        proto = Protocol(
            (Field("f", "u8", param=name),),
            (Command("c", params=(Parameter(name, "u8", 1),)),),
        )
        result = build(resolve(proto, "c"))
        assert result.issues and result.issues[0].code == "frame.error.parameter"


def test_arg_count_plurals_for_zero_to_one() -> None:
    fn = Function("opt", 0, 1, lambda s, a: 0)
    env = Environment(functions=BUILTINS.extended(fn))
    with pytest.raises(ExprError) as info:
        evaluate(parse("opt(1, 2)"), {}, env)
    args = info.value.arguments()
    assert info.value.code is Code.ARG_COUNT and args["count"] == "1"
    root = resources_dir() / "locales"
    ru = tomllib.loads((root / "ru.toml").read_text(encoding="utf-8"))["expr"]["error"]["arg_count"]
    en = tomllib.loads((root / "en.toml").read_text(encoding="utf-8"))["expr"]["error"]["arg_count"]
    assert isinstance(ru, dict) and isinstance(en, dict)
    assert (
        "\u0430\u0440\u0433\u0443\u043c\u0435\u043d\u0442\u0430" in ru["one"]
        and "\u0430\u0440\u0433\u0443\u043c\u0435\u043d\u0442\u043e\u0432" in ru["many"]
    )
    assert "argument." in en["one"] and "arguments." in en["other"]


def test_r5_hook_reported_cost_charged_before_compute() -> None:
    class CostHook:
        def __init__(self) -> None:
            self.computed = 0

        def checksum(self, name: str, data: bytes) -> int | None:
            self.computed += 1
            return 1

        def cost(self, name: str, data: bytes) -> int:
            return len(data) * 64 * 20

    hook = CostHook()
    budget = Budget(500)
    with pytest.raises(ExprError) as info:
        evaluate(parse("crc('SLOW', b)"), {"b": bytes(200)}, Environment(checksums=hook), budget)
    assert info.value.code is Code.BUDGET and hook.computed == 0

    class NegativeCost(CostHook):
        def cost(self, name: str, data: bytes) -> int:
            return -10

    with pytest.raises(ExprError):
        evaluate(parse("crc('SLOW', b)"), {"b": b"abc"}, Environment(checksums=NegativeCost()))


def test_unbound_counter_remains_unavailable_without_injection() -> None:
    proto = Protocol(
        (Field("f", "u8", expr="counter()"),),
        (Command("c"),),
    )
    result = build(resolve(proto, "c"))
    assert result.issues and result.issues[0].code == "expr.error.provider_unavailable"


def test_crc_unit_scale_matches_xor8_calibration() -> None:
    class BaselineCostHook:
        def checksum(self, name: str, data: bytes) -> int | None:
            return 1

        def cost(self, name: str, data: bytes) -> int:
            return len(data)  # 1 unit per byte = 64 units per step baseline rate

    budget = Budget(5000)
    value = evaluate(
        parse("crc('X', d)"),
        {"d": bytes(65536)},
        Environment(checksums=BaselineCostHook(), limits=Limits()),
        budget,
    )
    assert value == 1 and 1024 <= budget.used <= 1100


def test_f6_zero_or_false_cost_on_nonempty_data_refused_before_compute() -> None:
    from protobench.domain.expr import Budget, Code, Environment, ExprError, evaluate, parse

    class ZeroCost:
        def __init__(self) -> None:
            self.computed = 0

        def checksum(self, name: str, data: bytes) -> int | None:
            self.computed += 1
            return 7

        def cost(self, name: str, data: bytes) -> int:
            return 0

    for bad_cost in (0, False):

        class Hook(ZeroCost):
            def cost(self, name: str, data: bytes, _v: object = bad_cost) -> int:
                return _v  # type: ignore[return-value]

        hook = Hook()
        budget = Budget(10000)
        with pytest.raises(ExprError) as info:
            evaluate(parse("crc('S', d)"), {"d": b"abc"}, Environment(checksums=hook), budget)
        assert info.value.code is Code.PROVIDER_UNAVAILABLE and hook.computed == 0

    class OneCost(ZeroCost):
        def cost(self, name: str, data: bytes) -> int:
            return 1

    ok_hook = OneCost()
    assert evaluate(parse("crc('S', d)"), {"d": b"abc"}, Environment(checksums=ok_hook)) == 7
    assert ok_hook.computed == 1
