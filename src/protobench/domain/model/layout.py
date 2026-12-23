"""Immutable request and response blocks. IDs name spans even when they are empty."""

from __future__ import annotations

from dataclasses import KW_ONLY, dataclass
from typing import ClassVar, Literal

from protobench.domain.checksums import CrcParams
from protobench.domain.expr import Value

MAX_FRAME = 65536
type Order = Literal["big", "little"]


@dataclass(frozen=True, slots=True)
class SpanRange:
    """Inclusive endpoints in effective layout order."""

    start: str
    end: str


@dataclass(frozen=True, slots=True)
class Size:
    expr: str


@dataclass(frozen=True, slots=True)
class TextFormat:
    style: str
    width: int | None = None
    precision: int | None = None


@dataclass(frozen=True, slots=True)
class _Block:
    id: str
    kind: ClassVar[str]
    _: KW_ONLY
    enabled: bool = True
    optional: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class _Represented(_Block):
    representation: str = "binary"


@dataclass(frozen=True, slots=True)
class Const(_Represented):
    kind = "const"
    data: bytes


@dataclass(frozen=True, slots=True)
class Raw(Const):
    kind = "raw"


@dataclass(frozen=True, slots=True)
class Code(_Represented):
    kind = "code"


@dataclass(frozen=True, slots=True)
class Payload(_Represented):
    kind = "payload"


@dataclass(frozen=True, slots=True)
class Field(_Represented):
    kind = "field"
    type: str
    value: Value | None = None
    param: str | None = None
    expr: str | None = None
    byte_order: Order | None = None
    size: int | Size | Literal["rest"] | None = None
    encoding: str | None = None
    table: str | None = None
    text_format: TextFormat | None = None
    sign_magnitude: bool = False
    reverse_bits: bool = False
    offset: int | None = None
    after_marker: bytes | None = None
    token: int | None = None
    text_parse: Literal["int", "float"] | None = None
    scale: int | float | None = None
    offset_value: int | float | None = None
    unit: str | None = None


@dataclass(frozen=True, slots=True)
class Address(Field):
    kind = "address"
    source: Literal["session"] | None = None


@dataclass(frozen=True, slots=True)
class BitField:
    id: str
    offset: int
    width: int
    value: Value | None = None
    param: str | None = None
    expr: str | None = None
    table: str | None = None


@dataclass(frozen=True, slots=True)
class Bits(_Represented):
    kind = "bits"
    size: int | Size
    fields: tuple[BitField, ...]
    byte_order: Order | None = None


@dataclass(frozen=True, slots=True)
class Length(_Block):
    kind = "length"
    range: SpanRange
    size: int
    adjust: int = 0
    byte_order: Order | None = None
    encoding: str = "binary"
    width: int | None = None


@dataclass(frozen=True, slots=True)
class Checksum(_Block):
    kind = "checksum"
    range: SpanRange
    algorithm: str | CrcParams
    byte_order: Order | None = None
    form: str = "binary"
    input_word_reverse: int | None = None
    check: bytes | None = None
    check_input: bytes | None = None


@dataclass(frozen=True, slots=True)
class Repeat(_Block):
    kind = "repeat"
    count_expr: str
    blocks: tuple[Block, ...] = ()


type Block = Const | Code | Payload | Field | Bits | Length | Checksum | Repeat


@dataclass(frozen=True, slots=True)
class PatchLiteral:
    """A string whose byte or text semantics depend on the selected layout."""

    text: str

    def resolve(self, kind: str) -> str | bytes:
        if kind not in ("bytes", "hex_text"):
            return self.text
        data = bytes.fromhex(self.text)
        if data.hex(" ").upper() != self.text:
            raise ValueError
        return data


type Property = (
    PatchLiteral | Value | None | TextFormat | Size | SpanRange | CrcParams | tuple[BitField, ...]
)


@dataclass(frozen=True, slots=True)
class Set:
    id: str
    block: str
    props: tuple[tuple[str, Property], ...]


@dataclass(frozen=True, slots=True)
class Insert:
    id: str
    block: Block
    after: str | None = None


@dataclass(frozen=True, slots=True)
class Remove:
    id: str
    block: str


@dataclass(frozen=True, slots=True)
class Move:
    id: str
    block: str
    after: str | None = None


type Operation = Set | Insert | Remove | Move


def default_escape_bounds(blocks: tuple[Block, ...]) -> tuple[int, int]:
    """Half-open block indices. Only active outer delimiters are implicit references."""
    lo = int(bool(blocks) and blocks[0].id == "prefix")
    hi = len(blocks) - int(bool(blocks) and blocks[-1].id == "suffix")
    return lo, hi
