"""Literal terminal payloads. Escapes insert bytes, not Unicode code points."""

from __future__ import annotations

from dataclasses import dataclass
from string import hexdigits

ENDINGS = {"none": b"", "lf": b"\n", "cr": b"\r", "crlf": b"\r\n"}
_ESCAPES = {"r": 13, "n": 10, "t": 9, "\\": 92}


class InputError(ValueError):
    def __init__(self, offset: int) -> None:
        super().__init__(offset)
        self.offset = offset


@dataclass(frozen=True, slots=True)
class CommandLine:
    mode: str
    text: str
    ending: str = "none"

    def data(self) -> bytes:
        if self.mode == "hex":
            try:
                return bytes.fromhex(self.text)
            except ValueError as exc:
                offset = 0
                while offset < len(self.text):
                    if self.text[offset] in " \t\r\n\v\f":
                        offset += 1
                        continue
                    pair = self.text[offset : offset + 2]
                    if len(pair) != 2 or not all(c in hexdigits for c in pair):
                        break
                    offset += 2
                raise InputError(offset) from exc
        if self.mode != "text" or self.ending not in ENDINGS:
            raise InputError(0)
        result = bytearray()
        i = 0
        while i < len(self.text):
            if self.text[i] != "\\":
                end = self.text.find("\\", i)
                if end < 0:
                    end = len(self.text)
                result.extend(self.text[i:end].encode())
                i = end
                continue
            key = self.text[i + 1 : i + 2]
            digits = self.text[i + 2 : i + 4]
            if key == "x" and len(digits) == 2 and all(c in hexdigits for c in digits):
                result.append(int(digits, 16))
                i += 4
            elif key in _ESCAPES:
                result.append(_ESCAPES[key])
                i += 2
            else:
                raise InputError(i)
        return bytes(result) + ENDINGS[self.ending]
