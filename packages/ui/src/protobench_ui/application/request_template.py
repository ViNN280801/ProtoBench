"""Translate a short request template to ordinary editable protocol fields."""

from __future__ import annotations

import re

from protobench_ui.application.protocol_editor import Draft, Row
from protobench_storage.formats.descriptors import Tree, ID

_SLOT = re.compile(r"\{([^:]+):(.+?)\}")
_NUMBER = re.compile(r"([ui](?:8|16|24|32|40|48|56|64)|f32|f64)(le|be)?")


def _slot(token: str, text: bool) -> Tree:
    match = _SLOT.fullmatch(token)
    if not match or not re.fullmatch(ID, match[1]):
        raise ValueError
    name, spec = match.groups()
    block: Tree = {"kind": "field", "param": name}
    if text:
        if spec == "s":
            return block | {"type": "text"}
        if spec == "d":
            return block | {"type": "i64", "text_format": {"style": "decimal"}}
        fixed = re.fullmatch(r"\.([0-9])f", spec)
        if fixed:
            return block | {
                "type": "f64",
                "text_format": {"style": "fixed", "precision": int(fixed[1])},
            }
    else:
        if spec in ("bytes", "ascii", "text", "bcd"):
            return block | {"type": spec}
        number = _NUMBER.fullmatch(spec)
        if number:
            if number[2]:
                block["byte_order"] = "big" if number[2] == "be" else "little"
            return block | {"type": number[1]}
    raise ValueError


def append_template(draft: Draft, row: Row, template: str, text: bool) -> Draft:
    """Append without renumbering blocks or replacing existing parameter metadata."""
    if not template.strip() or len(template) > 65536:
        raise ValueError
    item = draft.record(row)
    blocks: list[Tree] = list(item.get("payload", ()))
    occupied = {b["id"] for b in blocks}
    params = {p["id"]: p for p in item.get("params", ())}
    serial = 0
    for token in re.findall(r"\{[^{}]*\}|[^{}]+|[{}]", template):
        if token in ("{", "}"):
            raise ValueError
        if token.startswith("{"):
            block = _slot(token, text)
            key = block["param"]
            if params.setdefault(key, {"id": key, "type": block["type"]})["type"] != block["type"]:
                raise ValueError
        elif text:
            block = {
                "kind": "field",
                "type": "text",
                "value": token.replace(r"\r", "\r").replace(r"\n", "\n"),
            }
        elif token.strip():
            block = {"kind": "const", "bytes": bytes.fromhex(token).hex(" ").upper()}
        else:
            continue
        serial += 1
        while f"part{serial}" in occupied:
            serial += 1
        blocks.append({"id": f"part{serial}"} | block)
    changed = draft.change(row, "payload", blocks)
    return changed.change(row, "params", list(params.values())) if params else changed
