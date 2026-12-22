"""Frame-building projection of a protocol. None means absent in sparse settings."""

from dataclasses import dataclass

from protobench.domain.devices import ChannelKind
from protobench.domain.expr import Value
from protobench.domain.model.layout import Block, Operation, Order, SpanRange
from protobench.domain.model.rules import ByteRule


@dataclass(frozen=True, slots=True)
class Timing:
    response_timeout_ms: int | None = None
    retries: int | None = None
    min_interval_ms: int | None = None
    inter_byte_ms: int | None = None
    after_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Receive:
    mode: str | None = None
    max_frame: int | None = None
    sync: bytes | None = None
    terminator: bytes | None = None
    start: bytes | None = None
    size: int | None = None
    offset: int | None = None
    byte_order: Order | None = None
    encoding: str | None = None
    width: int | None = None
    adjust: int | None = None
    gap_ms: int | None = None
    pattern: str | None = None
    timeout_ms: int | None = None


@dataclass(frozen=True, slots=True)
class Escaping:
    enabled: bool | None = None
    preset: str | None = None
    range: SpanRange | None = None
    escape: int | None = None
    set: bytes | None = None
    xor: int | None = None


@dataclass(frozen=True, slots=True)
class Settings:
    byte_order: Order | None = None
    encoding: str | None = None
    timing: Timing = Timing()
    receive: Receive = Receive()
    escaping: Escaping = Escaping()


@dataclass(frozen=True, slots=True)
class Overrides:
    settings: Settings = Settings()
    detached_layout: tuple[Block, ...] | None = None
    layout: tuple[Operation, ...] = ()
    response_layout: tuple[Operation, ...] = ()
    rules: tuple[ByteRule, ...] = ()
    disable_rules: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Variant:
    id: str
    kinds: tuple[ChannelKind, ...]
    overrides: Overrides = Overrides()


@dataclass(frozen=True, slots=True)
class Group:
    id: str
    overrides: Overrides = Overrides()


@dataclass(frozen=True, slots=True)
class Parameter:
    id: str
    type: str
    default: Value | None = None
    min: int | float | None = None
    max: int | float | None = None
    table: str | None = None


@dataclass(frozen=True, slots=True)
class Table:
    id: str
    values: tuple[int | str, ...]


@dataclass(frozen=True, slots=True)
class Command:
    id: str
    code: bytes | None = None
    payload: tuple[Block, ...] = ()
    group: str | None = None
    params: tuple[Parameter, ...] = ()
    overrides: Overrides = Overrides()
    response: tuple[Block, ...] | None = None
    alternatives: tuple[tuple[Block, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class Protocol:
    blocks: tuple[Block, ...]
    commands: tuple[Command, ...]
    settings: Settings = Settings()
    rules: tuple[ByteRule, ...] = ()
    groups: tuple[Group, ...] = ()
    variants: tuple[Variant, ...] | None = None
    tables: tuple[Table, ...] = ()
