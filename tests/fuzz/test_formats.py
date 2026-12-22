"""Interchange v1. Compare canonical bytes to distinguish float, int, bool and signed zero."""

import json
from typing import Any

from hypothesis import example, given, strategies as st

from protobench import lazy
from protobench.infrastructure.formats import Codec, FormatError

codec = Codec(lazy.load)
ids = st.text("AX_19-ab", min_size=1, max_size=12)
atoms = (
    st.booleans()
    | st.integers(-(2**63), 2**64 - 1)
    | st.floats(allow_infinity=False, allow_nan=False)
    | st.text(max_size=100)
)
values = st.recursive(
    atoms,
    lambda child: (
        st.lists(child, max_size=4)
        | st.dictionaries(st.sampled_from(["x", "no", "yes", "_", "a-b"]), child, max_size=3)
    ),
    max_leaves=12,
)


@given(st.lists(ids, unique=True, max_size=5), values, st.binary(max_size=12))
@example(
    ["no", "0", "016", "0x16"],
    [-0.0, 1e17, "\x00\x85\u2028\u2029\x7f\ufeff\ufffe\uffff\U0001f600"],
    b"",
)
def test_roundtrips(commands: list[str], extra: Any, data: bytes) -> None:
    obj = {
        "format": "protobench.protocol",
        "format_version": 1,
        "app": {"version": "1.2.3.4"},
        "protocol": {"id": "A", "name": "no", "X": extra},
        "defaults": {
            "layout": {
                "blocks": [{"kind": "const", "id": "x", "bytes": data.hex(" ").upper(), "z": extra}]
            }
        },
        "commands": [
            {
                "id": k,
                "name": k,
                "params": [{"id": k, "type": "u8"}],
                "example": {k: 1},
                "x-extra": extra,
            }
            for k in commands
        ],
        "x-transport": extra,
    }
    doc = codec.decode(json.dumps(obj).encode())
    canonical = codec.encode(doc)
    for fmt in ("yaml", "ini", "json", "ini", "yaml", "json"):
        doc = codec.decode(codec.encode(doc, fmt), fmt)
        assert codec.encode(doc) == canonical


@given(st.binary(max_size=4096) | st.text(max_size=4096).map(str.encode))
def test_readers_are_total(data: bytes) -> None:
    for fmt in ("json", "yaml", "ini"):
        try:
            codec.decode(data, fmt)
        except FormatError as exc:
            assert exc.problem.code and exc.problem.path
