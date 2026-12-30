"""Byte edits in execution order. A negative insertion index counts gaps."""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class _Rule:
    id: str
    index: int
    stage: str = field(default="logical", kw_only=True)


@dataclass(frozen=True, slots=True)
class SetByte(_Rule):
    value: int
    mask: int = 255


@dataclass(frozen=True, slots=True)
class InsertBytes(_Rule):
    data: bytes


@dataclass(frozen=True, slots=True)
class RemoveBytes(_Rule):
    count: int


type ByteRule = SetByte | InsertBytes | RemoveBytes
