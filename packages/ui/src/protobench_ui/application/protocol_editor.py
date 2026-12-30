"""Session snapshots for protocol edits. Path copy keeps untouched records shared."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4
from weakref import ReferenceType

from protobench_ui.application.connection_profiles import ChannelDraft
from protobench_ui.application.library_programs import LibraryProgramEntry, ProgramLibraryItem
from protobench_ui.application.devices.aliases import AliasRegistry
from protobench_ui.application.devices.device_list import DeviceListModel
from protobench_transports.devices import DeviceInfo, DeviceKey, ScanResult
from protobench_storage.formats.descriptors import KIND, VERSION, Tree
from protobench_storage.formats.document import Finding
from protobench_frames.frame.builder import BuiltFrame
from protobench_frames.model.protocol import Overrides, Protocol as ProtocolModel
from protobench_frames.resolve.resolver import ResolvedCommand
from protobench_frames.receive.settings import Compiler
from protobench_core.validation import Issue


@dataclass(frozen=True, slots=True)
class Row:
    section: str = ""
    key: str = ""

    @property
    def path(self) -> str:
        return f"{self.section}[{self.key}]" if self.section else "protocol"


def read(record: Tree, path: str) -> Any:
    for part in path.split("."):
        if part not in record:
            return None
        record = record[part]
    return record


def _write(record: Tree, path: str, value: Any) -> Tree:
    key, _, tail = path.partition(".")
    changed = record.copy()
    if tail:
        child = _write(record.get(key, {}), tail, value)
        value = child if child else None
    if value is None:
        changed.pop(key, None)
    else:
        changed[key] = value
    return changed


class Identity:
    """Shared only by snapshots of one document. Baselines use weak keys."""


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class Draft:
    """Committed snapshots own their records. Mutations always publish a new draft."""

    _tree: Tree
    identity: Identity = field(default_factory=Identity)

    @classmethod
    def new(cls, name: str, version: str) -> Draft:
        return cls(
            {
                "format": KIND,
                "format_version": VERSION,
                "app": {"version": version},
                "protocol": {"id": uuid4().hex, "name": name},
                "defaults": {
                    "layout": {
                        "blocks": [
                            {"id": "code", "kind": "code"},
                            {"id": "data", "kind": "payload"},
                        ]
                    }
                },
                "commands": [],
            }
        )

    def tree(self) -> Tree:
        return deepcopy(self._tree)

    def items(self, section: str) -> tuple[Tree, ...]:
        return tuple(self._tree.get(section, ()))

    def record(self, row: Row) -> Tree:
        if not row.section:
            return self._tree
        return next(item for item in self.items(row.section) if item["id"] == row.key)

    @property
    def name(self) -> str:
        return str(self._tree["protocol"]["name"])

    def add(self, row: Row, name: str, group: str = "") -> Draft:
        item: Tree = {"id": row.key, "name": name}
        if row.section == "commands":
            item["code"] = "00"
            if group:
                item["group"] = group
        return replace(self, _tree=self._tree | {row.section: [*self.items(row.section), item]})

    def change(self, row: Row, path: str, value: Any) -> Draft:
        record = self.record(row)
        changed = _write(record, path, deepcopy(value))
        if not row.section:
            return replace(self, _tree=changed)
        items = [changed if item is record else item for item in self.items(row.section)]
        return replace(self, _tree=self._tree | {row.section: items})

    def remove(self, rows: Sequence[Row]) -> Draft:
        deleted = set(rows)

        def keep(section: str) -> list[Tree]:
            return [item for item in self.items(section) if Row(section, item["id"]) not in deleted]

        tree = self._tree.copy()
        for section in {row.section for row in rows}:
            tree[section] = keep(section)
        tree["commands"] = [
            _write(item, "group", None) if Row("groups", item.get("group", "")) in deleted else item
            for item in self.items("commands")
            if Row("commands", item["id"]) not in deleted
        ]
        return replace(self, _tree=tree)

    def move(self, row: Row, before: Row | None) -> Draft:
        items = list(self.items(row.section))
        item = self.record(row)
        items.remove(item)
        items.insert(items.index(self.record(before)) if before else len(items), item)
        return replace(self, _tree=self._tree | {row.section: items})

    def paste(self, commands: Sequence[Tree]) -> tuple[Draft, Row]:
        items = list(self.items("commands"))
        for original in commands:
            copied = original | {"id": uuid4().hex}
            items.append(copied)
        return replace(self, _tree=self._tree | {"commands": items}), Row(
            "commands", items[-1]["id"]
        )

    def inherited(self, row: Row, path: str, variant: str | None) -> tuple[Any, str]:
        """Nearest parent for a sparse settings leaf, excluding the selected owner."""
        base = "protocol" if path in ("encoding", "byte_order") else "defaults"
        value = read(self._tree, base + "." + path)
        source = "protocol"
        if row.section in ("groups", "commands"):
            group = self.record(row).get("group") if row.section == "commands" else None
            for section, key in (("variants", variant), ("groups", group)):
                if key:
                    parent = next(
                        (i for i in self.items(section) if i["id"] == key), dict[str, Any]()
                    )
                    leaf = read(parent, "overrides.settings." + path)
                    if leaf is not None:
                        value, source = leaf, key
        return value, source


@dataclass(frozen=True, slots=True)
class Checked:
    digest: str
    issues: tuple[Issue, ...]
    frame: BuiltFrame = BuiltFrame()
    reply: tuple[str, ...] = ()
    resolved: ResolvedCommand | None = None
    command_id: str = ""
    protocol: ProtocolModel | None = None
    source: ReferenceType[Draft] | None = None
    compiler: Compiler | None = None


@dataclass(frozen=True, slots=True)
class Stored:
    draft: Draft
    digest: str
    disk: str
    report: tuple[Finding, ...]
    # Digest before the writer stamp, for comparison with immutable undo snapshots.
    edit_digest: str = ""


@dataclass(frozen=True, slots=True)
class LibraryEntry:
    key: str
    version: str
    digest: str
    relative: str
    device_class: str = ""
    preview_png: bytes = field(default=b"", repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class Recovery:
    draft: Draft
    digest: str = ""
    disk: str | None = None


def valid_recovery_token(token: str) -> bool:
    return re.fullmatch(r"[a-f0-9]{32}\.[a-f0-9]{64}(?:\.(?:[a-f0-9]{64})?){2}", token) is not None


def hint_devices(channel: ChannelDraft, scan: ScanResult | None) -> dict[DeviceKey, DeviceInfo]:
    """Offer only unambiguous profile identities from a successful scan of this kind."""
    if not scan or scan.kind != channel.kind or scan.errors:
        return {}
    # Use the panel's uniqueness rules without importing absent devices or alias preferences.
    model = DeviceListModel(channel.kind)
    model.update(scan, AliasRegistry(), 0)
    result: dict[DeviceKey, DeviceInfo] = {}
    for row in model.entries:
        if not row.key or not row.info or row.info.kind != channel.kind:
            continue
        try:
            replace(channel, device=row.key).check_identity()
        except ValueError:
            continue
        result[row.key] = row.info
    return result


class ProtocolFiles(Protocol):
    def keep(self, snapshot: Recovery) -> str: ...
    def recover(self, token: str) -> Recovery: ...
    def forget(self, token: str) -> None: ...
    def check(
        self, draft: Draft, command: str, variant: str | None, send: Overrides | None = None
    ) -> Checked: ...
    def read(self, path: Path) -> Stored: ...
    def save(self, draft: Draft, path: Path, expected: str | None) -> Stored: ...
    def entries(self) -> tuple[LibraryEntry, ...]: ...
    def copy(self, entry: LibraryEntry) -> Draft: ...
    def read_entry(self, entry: LibraryEntry) -> Stored: ...
    def program_entries(self) -> tuple[LibraryProgramEntry, ...]: ...
    def read_program_entry(self, entry: LibraryProgramEntry) -> ProgramLibraryItem: ...
    def parse(self, text: str, shape: str) -> Any: ...
    def hint(self, draft: Draft, key: str) -> ChannelDraft: ...


type EditorFactory = Callable[[], ProtocolFiles]
