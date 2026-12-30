"""Typed setting keys, value codecs and the key registry.

Every persisted value is stored as text (measured with PySide6 6.9.3: an INI file read by
``QSettings`` gives every value back as ``str``, a one-element list as ``str`` and writes an
empty list as ``@Invalid()``). A codec turns a typed value into text and back; lists are JSON
text. Stored text never starts with ``@`` and holds no control character other than tab,
line feed and carriage return, nor U+FEFF, so the profile pre-parser (architecture A59) can
refuse every value that would reach ``QSettings``' variant decoding.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Protocol

NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:/[a-z][a-z0-9_]*)+$")
QT_GENERAL_GROUP = "general"
"""``QSettings`` reads the INI section ``[General]`` (any case) as keys without a group."""
MAX_TEXT = 65536
_FORBIDDEN_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]")
"""Characters stored text may not hold: control characters other than tab, line feed and
carriage return, and U+FEFF (``QSettings`` drops it at the start of a value)."""


def check_stored_text(text: str) -> None:
    """Raise ``ValueError`` when ``text`` may not be stored (see the module docstring)."""
    if len(text) > MAX_TEXT:
        raise ValueError("text too long")
    if text.startswith("@"):
        raise ValueError("text starts with @")
    if _FORBIDDEN_CONTROL.search(text):
        raise ValueError("control character in text")


class Codec[T](Protocol):
    """Converts a typed value to stored text and back."""

    def encode(self, value: T) -> str:
        """Return the stored text of ``value``; raise ``ValueError`` when it is invalid."""
        ...

    def decode(self, text: str) -> T:
        """Return the value of ``text``; raise ``ValueError`` when it is invalid."""
        ...


@dataclass(frozen=True, slots=True)
class StrCodec:
    """Plain text with a length limit."""

    max_length: int = 4096

    def encode(self, value: str) -> str:
        if not isinstance(value, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("not a string")
        if len(value) > self.max_length:
            raise ValueError("string too long")
        check_stored_text(value)
        return value

    def decode(self, text: str) -> str:
        return self.encode(text)


@dataclass(frozen=True, slots=True)
class BoolCodec:
    """``true`` / ``false``, the spelling ``QSettings`` uses."""

    def encode(self, value: bool) -> str:
        if not isinstance(value, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("not a bool")
        return "true" if value else "false"

    def decode(self, text: str) -> bool:
        if text == "true":
            return True
        if text == "false":
            return False
        raise ValueError("not a bool")


@dataclass(frozen=True, slots=True)
class IntCodec:
    """Decimal integer in ``[minimum, maximum]``."""

    minimum: int
    maximum: int

    def encode(self, value: int) -> str:
        if isinstance(value, bool) or not isinstance(value, int):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("not an int")
        if not self.minimum <= value <= self.maximum:
            raise ValueError("int out of range")
        return str(value)

    def decode(self, text: str) -> int:
        if not re.fullmatch(r"-?[0-9]{1,19}", text):
            raise ValueError("not an int")
        return int(self.encode(int(text)))


@dataclass(frozen=True, slots=True)
class FloatCodec:
    """Finite float in ``[minimum, maximum]``, written with a decimal point."""

    minimum: float
    maximum: float

    def encode(self, value: float) -> str:
        if isinstance(value, bool) or not isinstance(value, (int, float)):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("not a number")
        number = float(value)
        if not math.isfinite(number) or not self.minimum <= number <= self.maximum:
            raise ValueError("number out of range")
        return repr(number)

    def decode(self, text: str) -> float:
        if not re.fullmatch(r"-?[0-9]{1,20}(?:\.[0-9]{1,20})?(?:e[-+]?[0-9]{1,3})?", text):
            raise ValueError("not a number")
        number = float(text)
        self.encode(number)
        return number


@dataclass(frozen=True, slots=True)
class ChoiceCodec:
    """One of a fixed set of identifiers."""

    choices: tuple[str, ...]

    def encode(self, value: str) -> str:
        if value not in self.choices:
            raise ValueError("not a known choice")
        return value

    def decode(self, text: str) -> str:
        return self.encode(text)


@dataclass(frozen=True, slots=True)
class StrListCodec:
    """List of strings stored as one JSON array text."""

    max_items: int = 64
    max_item_length: int = 256

    def encode(self, value: tuple[str, ...]) -> str:
        if not isinstance(value, tuple):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("not a tuple")
        self._check(value)
        return json.dumps(list(value), ensure_ascii=False, separators=(",", ":"))

    def decode(self, text: str) -> tuple[str, ...]:
        if len(text) > MAX_TEXT:
            raise ValueError("text too long")
        try:
            loaded: object = json.loads(text)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ValueError("not a JSON list") from exc
        if not isinstance(loaded, list):
            raise ValueError("not a JSON list")
        items = tuple(str(item) for item in loaded if isinstance(item, str))  # pyright: ignore[reportUnknownVariableType]
        if len(items) != len(loaded):  # pyright: ignore[reportUnknownArgumentType]
            raise ValueError("list item is not a string")
        self._check(items)
        return items

    def _check(self, items: tuple[str, ...]) -> None:
        if len(items) > self.max_items:
            raise ValueError("too many items")
        for item in items:
            if not isinstance(item, str):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise ValueError("list item is not a string")
            if len(item) > self.max_item_length or _FORBIDDEN_CONTROL.search(item):
                raise ValueError("bad list item")


@dataclass(frozen=True, slots=True)
class BytesCodec:
    """Bytes (window geometry and state) stored as base64 text."""

    max_size: int = 16384

    def encode(self, value: bytes) -> str:
        if not isinstance(value, bytes):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise ValueError("not bytes")
        if len(value) > self.max_size:
            raise ValueError("too many bytes")
        return base64.b64encode(value).decode("ascii")

    def decode(self, text: str) -> bytes:
        if len(text) > (self.max_size * 4) // 3 + 4:
            raise ValueError("too many bytes")
        try:
            data = base64.b64decode(text.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError) as exc:
            raise ValueError("not base64") from exc
        self.encode(data)
        return data


@dataclass(frozen=True, slots=True)
class SettingKey[T]:
    """A persisted value: name ``group/sub/key``, default, codec and optional validator.

    ``in_profile`` is false for values that are not part of the exported look-and-feel
    profile (the format marker).
    """

    name: str
    default: T
    codec: Codec[T]
    validator: Callable[[T], bool] | None = None
    in_profile: bool = True

    def __post_init__(self) -> None:
        if not NAME_RE.match(self.name):
            raise ValueError(f"bad setting name {self.name!r}")
        if self.name.split("/", 1)[0].casefold() == QT_GENERAL_GROUP:
            raise ValueError(f"setting {self.name!r} in the group QSettings reads without name")
        self.encode(self.default)

    def encode(self, value: T) -> str:
        """Validate ``value`` and return its stored text."""
        if self.validator is not None and not self.validator(value):
            raise ValueError("value refused by the validator")
        text = self.codec.encode(value)
        check_stored_text(text)
        return text

    def decode(self, text: str) -> T:
        """Return the value of stored ``text``; raise ``ValueError`` when it is invalid."""
        check_stored_text(text)
        value = self.codec.decode(text)
        if self.validator is not None and not self.validator(value):
            raise ValueError("value refused by the validator")
        return value


type AnyKey = (
    SettingKey[str]
    | SettingKey[bool]
    | SettingKey[int]
    | SettingKey[float]
    | SettingKey[tuple[str, ...]]
    | SettingKey[bytes]
)


class SettingsRegistry:
    """All known keys by name; the pre-parser refuses every other name."""

    def __init__(self, keys: Iterable[AnyKey] = ()) -> None:
        self._keys: dict[str, AnyKey] = {}
        for key in keys:
            self.register(key)

    def register(self, key: AnyKey) -> None:
        """Add ``key``; a second key with the same name is a programming error."""
        if key.name in self._keys:
            raise ValueError(f"setting {key.name!r} registered twice")
        self._keys[key.name] = key

    def get(self, name: str) -> AnyKey | None:
        """Return the key called ``name`` or ``None``."""
        return self._keys.get(name)

    def names(self) -> frozenset[str]:
        """Return every registered name."""
        return frozenset(self._keys)

    def __iter__(self) -> Iterator[AnyKey]:
        return iter(self._keys.values())

    def __len__(self) -> int:
        return len(self._keys)
