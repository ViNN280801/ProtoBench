"""Qt-free experiment editor session: immutable model edits, undo, F6 merge and save gates.

Works on W24 :class:`ExperimentDocument` snapshots via ``application.edits.Document``.
Format ``x-`` extensions live on the preserved W24 format tree root; ``merged_tree``
overlays known model fields onto that preserved tree so unknown keys survive edits,
reordering, add/remove and undo/redo (F6). Saving validates through the injected
``ExperimentCodec`` port and writes atomically through the injected ``Files`` port.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, fields, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from protobench_storage.formats import Document as FormatDocument

from protobench.application.edits import Document as SnapshotDocument
from protobench.application.edits import Edit, EditCommand
from protobench.application.program_defaults import W27_ADD_STEP_KINDS, w27_default_step
from protobench.domain.formats.descriptors import ID, Tree
from protobench.domain.formats.document import Decoder, FormatError, Frozen, Node
from protobench.domain.model.experiment import (
    Branch,
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    Guard,
    IfStep,
    LogStep,
    LoopStep,
    Monitor,
    OnError,
    ParallelStep,
    ParamValue,
    PromptMode,
    PromptStep,
    ProtocolRef,
    RecordStep,
    Role,
    Series,
    SendSpec,
    SendStep,
    SetStep,
    Step,
    StepKind,
    Variable,
    VariableType,
    WaitStep,
    iter_steps,
)
from protobench.domain.model.experiment_preflight import (
    MAX_DEPTH,
    MAX_STEPS,
    step_depth,
    validate_static,
)
from protobench.domain.program.runner import ProtocolPin, preflight as runner_preflight
from protobench.domain.validation import Issue, Level, issue

DEFAULT_APP_VERSION = "0.1.0.0"
_KEEP: Any = object()
_PARAM_VALUE_TYPES = (str, int, float, bool)


class EditMode(StrEnum):
    """UX62 editing permission for the step tree."""

    FREE = "free"
    PARAMS_ONLY = "params_only"
    LOCKED = "locked"


class CodecPort(Protocol):
    """Create and validate documents for editing."""

    def validate(self, tree: Tree, *, source: str = "") -> FormatDocument: ...

    def from_model(self, model: ExperimentDocument) -> FormatDocument: ...


@runtime_checkable
class ProgramCodecPort(CodecPort, Protocol):
    """Library copies must also round-trip the encoded bytes before writing."""

    def encode(self, document: FormatDocument) -> bytes: ...

    def decode(self, data: bytes, fmt: str) -> FormatDocument: ...


class FilesPort(Protocol):
    """Read and save program documents with their disk digests."""

    def read(self, path: Path) -> FormatDocument: ...

    def save(self, doc: FormatDocument, path: Path) -> FormatDocument: ...


_ID_RE = re.compile(ID)


def _valid_series_ids(value: object) -> bool:
    if not isinstance(value, tuple) or not value:
        return False
    items = cast("tuple[object, ...]", value)
    return all(isinstance(item, str) and bool(item) for item in items)


class PureUndoHistory:
    """Qt-free ``HistoryPort`` with undo/redo for tests, tools and headless sessions."""

    def __init__(self, limit: int = 1000) -> None:
        self._limit = max(1, limit)
        self._items: list[Edit] = []
        self._index = 0

    @property
    def count(self) -> int:
        return len(self._items)

    @property
    def index(self) -> int:
        return self._index

    def push(self, command: Edit) -> None:
        del self._items[self._index :]
        self._items.append(command)
        self._index += 1
        if len(self._items) > self._limit:
            drop = len(self._items) - self._limit
            del self._items[:drop]
            self._index -= drop
        command.redo()

    def undo(self) -> bool:
        if self._index == 0:
            return False
        self._index -= 1
        self._items[self._index].undo()
        return True

    def redo(self) -> bool:
        if self._index >= len(self._items):
            return False
        self._items[self._index].redo()
        self._index += 1
        return True

    def command_at(self, index: int) -> Edit | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def can_undo(self) -> bool:
        return self._index > 0

    def can_redo(self) -> bool:
        return self._index < len(self._items)

    def clear(self) -> None:
        self._items.clear()
        self._index = 0


def default_experiment(doc_id: str = "experiment", name: str = "Program") -> ExperimentDocument:
    """A clean one-role draft that passes static preflight with no errors."""
    return ExperimentDocument(
        id=doc_id,
        name=name,
        app_version=DEFAULT_APP_VERSION,
        roles=(Role(id="meter", protocol=ProtocolRef(id="meter_proto"), response_timeout_ms=1000),),
        variables=(Variable(id="v", type=VariableType.FLOAT, initial=0.0),),
        fault_policy=FaultPolicy(on_step_error=FaultAction.HOLD),
    )


@dataclass(frozen=True, slots=True)
class SaveResult:
    """Outcome of ``ExperimentEditor.save`` (never raises for expected file errors)."""

    ok: bool
    path: Path | None = None
    issues: tuple[Issue, ...] = ()
    error: Issue | None = None
    needs_path: bool = False
    needs_services: bool = False


def _child_lists(step: Step) -> list[tuple[str, tuple[Step, ...]]]:
    if isinstance(step, LoopStep):
        return [("steps", step.steps)]
    if isinstance(step, IfStep):
        return [("then", step.then_steps), ("else", step.else_steps)]
    if isinstance(step, ParallelStep):
        return [(b.id, b.steps) for b in step.branches]
    return []


def _with_child_list(step: Step, slot: str, items: tuple[Step, ...]) -> Step:
    if isinstance(step, LoopStep) and slot == "steps":
        return replace(step, steps=items)
    if isinstance(step, IfStep) and slot == "then":
        return replace(step, then_steps=items)
    if isinstance(step, IfStep) and slot == "else":
        return replace(step, else_steps=items)
    if isinstance(step, ParallelStep) and any(b.id == slot for b in step.branches):
        return replace(
            step,
            branches=tuple(Branch(b.id, items if b.id == slot else b.steps) for b in step.branches),
        )
    return step


def _is_container(step: Step, slot: str) -> bool:
    return any(name == slot for name, _ in _child_lists(step))


def _locate(
    steps: tuple[Step, ...], step_id: str, parent_id: str | None = None, slot: str = "steps"
) -> tuple[str | None, str, int] | None:
    for index, item in enumerate(steps):
        if item.id == step_id:
            return parent_id, slot, index
        for child_slot, child_items in _child_lists(item):
            found = _locate(child_items, step_id, item.id, child_slot)
            if found is not None:
                return found
    return None


def _get_container(
    steps: tuple[Step, ...], parent_id: str | None, slot: str
) -> tuple[Step, ...] | None:
    if parent_id is None:
        return steps if slot == "steps" else None
    for item in steps:
        if item.id == parent_id:
            for child_slot, child_items in _child_lists(item):
                if child_slot == slot:
                    return child_items
            return None
        for _child_slot, child_items in _child_lists(item):
            found = _get_container(child_items, parent_id, slot)
            if found is not None:
                return found
    return None


def _replace_container(
    steps: tuple[Step, ...],
    parent_id: str | None,
    slot: str,
    new_items: tuple[Step, ...],
) -> tuple[tuple[Step, ...], bool]:
    if parent_id is None:
        return (new_items, True) if slot == "steps" else (steps, False)
    out: list[Step] = []
    changed = False
    for item in steps:
        if item.id == parent_id:
            if _is_container(item, slot):
                item = _with_child_list(item, slot, new_items)
                changed = True
        else:
            for child_slot, child_items in _child_lists(item):
                replaced, ok = _replace_container(child_items, parent_id, slot, new_items)
                if ok:
                    item = _with_child_list(item, child_slot, replaced)
                    changed = True
                    break
        out.append(item)
    return tuple(out), changed


def _replace_node(
    steps: tuple[Step, ...], step_id: str, new_node: Step
) -> tuple[tuple[Step, ...], bool]:
    out: list[Step] = []
    changed = False
    for item in steps:
        if item.id == step_id:
            item = new_node
            changed = True
        else:
            for child_slot, child_items in _child_lists(item):
                replaced, ok = _replace_node(child_items, step_id, new_node)
                if ok:
                    item = _with_child_list(item, child_slot, replaced)
                    changed = True
                    break
        out.append(item)
    return tuple(out), changed


def _index_nodes(root: Node) -> dict[str, list[Node]]:
    found: dict[str, list[Node]] = {}

    def walk(node: object) -> None:
        if isinstance(node, Node):
            members = dict(node.members)
            node_id = members.get("id")
            if isinstance(node_id, str):
                found.setdefault(node_id, []).append(node)
            for value in node.members:
                walk(value[1])
        elif isinstance(node, tuple):
            for item in cast("tuple[object, ...]", node):
                walk(item)

    walk(root)
    return found


def _compatible_node(old_node: Node, item: Mapping[str, Any]) -> bool:
    old_map = dict(old_node.members)
    if old_node.descriptor and old_node.descriptor.name in (
        "ExpMonitor",
        "ExpGuard",
        "ExpVariable",
        "ExpRole",
        "ExpSeries",
    ):
        return False  # Named collections have independent IDs and their own source nodes.
    if ("kind" in old_map) != ("kind" in item):
        return False
    if "kind" in item and old_map.get("kind") != item["kind"]:
        return False
    if "protocol" in item and "protocol" not in old_map:
        return False
    if "type" in item and "type" not in old_map:
        return False
    if "steps" in item and "steps" not in old_map and "kind" not in item:
        return False
    return True


def _merge_value(old: object, new: Any, index: Mapping[str, list[Node]]) -> Any:
    if isinstance(new, list):
        new_items: list[Any] = list(cast("Any", new))
        result: list[Any] = []
        for item in new_items:
            child: Node | None = None
            if isinstance(item, dict):
                item_map = cast("dict[str, Any]", item)
                item_id = item_map.get("id")
                if isinstance(item_id, str):
                    candidates = index.get(item_id, [])
                    child = next((c for c in candidates if _compatible_node(c, item_map)), None)
                if child is not None:
                    result.append(_merge_node(child, item_map, index))
                else:
                    result.append(_merge_new_dict(item_map, index))
            else:
                result.append(deepcopy(item))
        return result
    if isinstance(old, Node) and isinstance(new, dict):
        return _merge_node(old, cast("dict[str, Any]", new), index)
    return deepcopy(new)


def _merge_new_dict(item: dict[str, Any], index: Mapping[str, list[Node]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, list):
            out[key] = _merge_value(None, value, index)
        else:
            out[key] = deepcopy(value)
    return out


def _merge_node(
    node: Node,
    known: Mapping[str, Any],
    index: Mapping[str, list[Node]],
    collections: Mapping[str, dict[str, Node]] | None = None,
) -> dict[str, Any]:
    members = dict(node.members)
    merged = node.tree()
    for stale in members.keys() - known.keys():
        merged.pop(stale, None)
    for key, value in known.items():
        if collections and key in collections:
            sources = collections[key]
            merged[key] = [
                _merge_node(source, item, _index_nodes(source))
                if (source := sources.get(item["id"]))
                else item
                for item in value
            ]
        elif key in members:
            merged[key] = _merge_value(members[key], value, index)
        else:
            merged[key] = _merge_value(None, value, index)
    return merged


type Rule = Monitor | Guard
type Definition = Role | Variable | Series

_DEFINITIONS = {
    Role: ("roles", "ExpRole", "programs.undo.role"),
    Variable: ("variables", "ExpVariable", "programs.undo.variable"),
    Series: ("series", "ExpSeries", "programs.definitions.change_series"),
}


def _with_definitions(
    model: ExperimentDocument, key: str, items: tuple[Definition, ...]
) -> ExperimentDocument:
    if key == "roles":
        return replace(model, roles=cast("tuple[Role, ...]", items))
    if key == "variables":
        return replace(model, variables=cast("tuple[Variable, ...]", items))
    return replace(model, series=cast("tuple[Series, ...]", items))


def _has_extensions(value: Frozen) -> bool:
    if isinstance(value, Node):
        return bool(value.extras) or any(_has_extensions(child) for _, child in value.members)
    if isinstance(value, tuple):
        return any(_has_extensions(child) for child in value)
    return False


class _ExperimentSnapshots(SnapshotDocument[ExperimentDocument]):
    """Removing and recreating an ID can leave equal model data but lose file extensions."""

    def __init__(self, model: ExperimentDocument, sources: dict[str, dict[str, Node]]) -> None:
        super().__init__(model)
        self._sources = sources
        self._saved_sources = {name: items.copy() for name, items in sources.items()}

    @property
    def modified(self) -> bool:
        return super().modified or self._saved_sources != self._sources

    def mark_saved(self) -> None:
        self._saved_sources = {name: items.copy() for name, items in self._sources.items()}
        super().mark_saved()


class _CollectionEdit(EditCommand[ExperimentDocument]):
    """Keep file extensions attached across rename, deletion, save and undo."""

    def __init__(
        self,
        document: SnapshotDocument[ExperimentDocument],
        after: ExperimentDocument,
        sources: dict[str, Node],
        old: Rule | Definition | None,
        new: Rule | Definition | None,
        label: str,
        item_id: str,
    ) -> None:
        super().__init__(document, after, label, {"id": item_id}, None)
        self.sources = sources
        self.old = old
        self.new = new
        self.source = sources.get(old.id) if old else None

    def redo(self) -> None:
        if self.source and self.old:
            self.sources.pop(self.old.id)
            if self.new:
                self.sources[self.new.id] = self.source
        super().redo()

    def undo(self) -> None:
        if self.source and self.old:
            if self.new:
                self.sources.pop(self.new.id)
            self.sources[self.old.id] = self.source
        super().undo()


def _rule_problem(after: ExperimentDocument, key: str, rule: Rule) -> Issue | None:
    if isinstance(rule, Monitor):
        if not _ID_RE.fullmatch(rule.send.command):
            return issue("programs.rules.command")
        if rule.send.params_dict().keys() & rule.send.params_expr_dict().keys():
            return issue("programs.rules.duplicate")
    path = f"{key}[{rule.id}]"
    for problem in validate_static(after):
        if problem.level is Level.ERROR and (
            problem.path in (key, path) or problem.path.startswith(path + ".")
        ):
            return problem
    if isinstance(rule, Monitor):
        shape = "ExpMonitor"
        record = ExperimentDocument("", "", monitors=(rule,)).to_tree()[key][0]
    else:
        shape = "ExpGuard"
        record = ExperimentDocument("", "", guards=(rule,)).to_tree()[key][0]
    try:
        Decoder(lambda: None).record(record, shape, path)
    except FormatError as exc:
        return exc.problem
    return None


def _walk_with_ancestors(
    steps: tuple[Step, ...], ancestors: tuple[str, ...] = ()
) -> list[tuple[Step, tuple[str, ...]]]:
    out: list[tuple[Step, tuple[str, ...]]] = []
    for step in steps:
        out.append((step, ancestors))
        for _slot, child_items in _child_lists(step):
            out.extend(_walk_with_ancestors(child_items, ancestors + (step.id,)))
    return out


class ExperimentEditor:
    """Undoable editor session over an immutable ``ExperimentDocument`` snapshot."""

    def __init__(
        self,
        model: ExperimentDocument | None = None,
        *,
        codec: CodecPort | None = None,
        files: FilesPort | None = None,
        history: Any = None,
        preserved_doc: FormatDocument | None = None,
    ) -> None:
        self._codec = codec
        self._files = files
        self._history: Any = history if history is not None else PureUndoHistory()
        self._path: Path | None = None
        self._disk_digest: str | None = None
        self._root: Node | None = None
        if preserved_doc is not None:
            model = preserved_doc.experiment
            self._root = preserved_doc.root
            self._disk_digest = preserved_doc.disk_digest
        elif model is None:
            model = default_experiment()
        if not model.app_version:
            model = replace(model, app_version=DEFAULT_APP_VERSION)
        if self._root is None and codec is not None:
            try:
                self._root = codec.from_model(model).root
            except FormatError:
                self._root = None
        self._sources: dict[str, dict[str, Node]] = {
            name: {} for name in ("monitors", "guards", "roles", "variables", "series")
        }
        if self._root is not None:
            for name, records in self._root.members:
                if name in self._sources and isinstance(records, tuple):
                    for node in records:
                        if isinstance(node, Node) and _has_extensions(node):
                            self._sources[name][str(dict(node.members)["id"])] = node
        self._doc = _ExperimentSnapshots(model, self._sources)
        self._mode = EditMode.FREE
        self._mode_listeners: list[Callable[[EditMode], None]] = []
        self._serial = 0
        self._used_ids: set[str] = set(self.all_step_ids())
        if self._root is not None:
            self._used_ids |= set(_index_nodes(self._root))

    @classmethod
    def open_file(
        cls,
        path: Path,
        *,
        codec: CodecPort,
        files: FilesPort,
        history: Any = None,
    ) -> ExperimentEditor:
        loaded = files.read(path)
        editor = cls(preserved_doc=loaded, codec=codec, files=files, history=history)
        editor.set_file_path(path)
        return editor

    def set_file_path(self, path: Path) -> None:
        self._path = path

    def attach_services(self, codec: CodecPort | None, files: FilesPort | None) -> None:
        self._codec = codec
        self._files = files

    def set_history(self, history: Any) -> None:
        self._history = history

    @property
    def document(self) -> SnapshotDocument[ExperimentDocument]:
        return self._doc

    @property
    def model(self) -> ExperimentDocument:
        return self._doc.snapshot

    @property
    def history(self) -> Any:
        return self._history

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def disk_digest(self) -> str | None:
        return self._disk_digest

    @property
    def preserved_root(self) -> Node | None:
        return self._root

    @property
    def mode(self) -> EditMode:
        return self._mode

    def set_edit_mode(self, mode: EditMode) -> None:
        if mode is not self._mode:
            self._mode = mode
            for callback in tuple(self._mode_listeners):
                callback(mode)

    def on_mode_change(self, callback: Callable[[EditMode], None]) -> Callable[[], None]:
        self._mode_listeners.append(callback)

        def unsubscribe() -> None:
            if callback in self._mode_listeners:
                self._mode_listeners.remove(callback)

        return unsubscribe

    def can_edit_structure(self) -> bool:
        return self._mode is EditMode.FREE

    def can_edit_parameters(self) -> bool:
        return self._mode in (EditMode.FREE, EditMode.PARAMS_ONLY)

    def can_edit_parameter_of(self, step_id: str) -> bool:
        return self.can_edit_parameters() and isinstance(self.find_step(step_id), SendStep)

    def merged_tree(self) -> dict[str, Any]:
        known = self.model.to_tree()
        app = dict(known.get("app") or {})
        app["version"] = self.model.app_version or DEFAULT_APP_VERSION
        known["app"] = app
        if self._root is not None:
            return _merge_node(self._root, known, _index_nodes(self._root), self._sources)
        return known

    def find_step(self, step_id: str) -> Step | None:
        for step in iter_steps(self.model.program):
            if step.id == step_id:
                return step
        return None

    def all_step_ids(self) -> set[str]:
        return {s.id for s in self.model.all_steps()}

    def is_descendant(self, ancestor_id: str, candidate_id: str) -> bool:
        for node, ancestors in _walk_with_ancestors(self.model.program):
            if node.id == candidate_id and ancestor_id in ancestors:
                return True
        return False

    def _commit(
        self,
        after: ExperimentDocument,
        label_key: str,
        label_args: dict[str, str] | None = None,
        *,
        allow_params: bool = False,
    ) -> bool:
        permitted = self.can_edit_parameters() if allow_params else self.can_edit_structure()
        if not permitted or after == self.model:
            return False
        cleanup_count = sum(
            len(list(iter_steps(r.cleanup.steps))) for r in after.roles if r.cleanup is not None
        )
        total = sum(1 for _ in iter_steps(after.program)) + cleanup_count
        if total > MAX_STEPS or step_depth(after.program) > MAX_DEPTH:
            return False
        command = EditCommand(self._doc, after, label_key, dict(label_args or {}), None)
        self._history.push(command)
        return True

    def _replace_program_step(
        self,
        step_id: str,
        updater: Callable[[Step], Step],
        label_key: str,
        *,
        allow_params: bool = False,
    ) -> bool:
        current = self.find_step(step_id)
        if current is None:
            return False
        updated = updater(current)
        program, ok = _replace_node(self.model.program, step_id, updated)
        if not ok:
            return False
        return self._commit(
            replace(self.model, program=program), label_key, allow_params=allow_params
        )

    def _new_id(self) -> str:
        while True:
            self._serial += 1
            candidate = f"s{self._serial}"
            if candidate not in self._used_ids and _ID_RE.match(candidate):
                self._used_ids.add(candidate)
                return candidate

    def _default_step(self, kind: StepKind, sid: str, role_id: str | None) -> Step:
        rid = role_id or (self.model.roles[0].id if self.model.roles else "meter")
        var_id = self.model.variables[0].id if self.model.variables else "v"
        if kind is StepKind.SEND:
            return SendStep(id=sid, send=SendSpec(role=rid, command="cmd"))
        if kind is StepKind.WAIT:
            return WaitStep(id=sid, duration_ms=1000)
        if kind is StepKind.LOOP:
            return LoopStep(id=sid, count=10)
        if kind is StepKind.IF:
            return IfStep(id=sid, when="1 > 0")
        if kind is StepKind.SET:
            return SetStep(id=sid, variable=var_id, value="0")
        if kind is StepKind.RECORD:
            return RecordStep(id=sid, series=("main",))
        if kind is StepKind.PROMPT:
            return PromptStep(id=sid, message="prompt", mode=PromptMode.INFO)
        return LogStep(id=sid, message="log")

    def add_step(
        self,
        kind: Any,
        *,
        parent_id: str | None = None,
        slot: str = "steps",
        index: int | None = None,
        role_id: str | None = None,
    ) -> str | None:
        if not self.can_edit_structure() or not isinstance(kind, StepKind):
            return None
        container = _get_container(self.model.program, parent_id, slot)
        if container is None:
            return None
        sid = self._new_id()
        series = self.model.series
        variables = self.model.variables
        if kind in W27_ADD_STEP_KINDS:
            rid = role_id or (self.model.roles[0].id if self.model.roles else "meter")
            node, extra = w27_default_step(kind, sid, rid, self.model)
            series += extra
        else:
            node = self._default_step(kind, sid, role_id)
        if kind is StepKind.RECORD:
            if series:
                series_id = series[0].id
            else:
                series_id = self._new_series_id()
                series = series + (Series(id=series_id, expression="0"),)
            node = replace(cast("RecordStep", node), series=(series_id,))
        elif kind is StepKind.SET and not variables:
            var_id = self._new_variable_id()
            variables = variables + (Variable(id=var_id, type=VariableType.FLOAT, initial=0.0),)
            node = replace(cast("SetStep", node), variable=var_id)
        position = len(container) if index is None else max(0, min(index, len(container)))
        items = container[:position] + (node,) + container[position:]
        program, ok = _replace_container(self.model.program, parent_id, slot, items)
        if not ok or not self._commit(
            replace(self.model, program=program, series=series, variables=variables),
            "programs.undo.add_step",
        ):
            return None
        return sid

    def _new_series_id(self) -> str:
        existing = {s.id for s in self.model.series}
        n = len(existing) + 1
        existing.update(v.id for v in self.model.variables)
        while f"series_{n}" in existing:
            n += 1
        return f"series_{n}"

    def _new_variable_id(self) -> str:
        existing = {v.id for v in self.model.variables}
        n = len(existing) + 1
        existing.update(s.id for s in self.model.series)
        while f"v{n}" in existing:
            n += 1
        return f"v{n}"

    def remove_step(self, step_id: str) -> bool:
        if not self.can_edit_structure():
            return False
        loc = _locate(self.model.program, step_id)
        if loc is None:
            return False
        parent_id, slot, index = loc
        container = _get_container(self.model.program, parent_id, slot)
        assert container is not None
        items = container[:index] + container[index + 1 :]
        program, ok = _replace_container(self.model.program, parent_id, slot, items)
        if not ok:
            return False
        return self._commit(
            replace(self.model, program=program),
            "programs.undo.remove_step",
        )

    def move_step(self, step_id: str, direction: int) -> bool:
        if not self.can_edit_structure() or direction == 0:
            return False
        loc = _locate(self.model.program, step_id)
        if loc is None:
            return False
        parent_id, slot, index = loc
        container = _get_container(self.model.program, parent_id, slot)
        if container is None:
            return False
        target = index + (1 if direction > 0 else -1)
        if not 0 <= target < len(container):
            return False
        items = list(container)
        items[index], items[target] = items[target], items[index]
        program, ok = _replace_container(self.model.program, parent_id, slot, tuple(items))
        if not ok:
            return False
        return self._commit(
            replace(self.model, program=program),
            "programs.undo.move_step",
        )

    def reparent_step(
        self,
        step_id: str,
        target_parent_id: str | None = None,
        *,
        slot: str = "steps",
        index: int | None = None,
    ) -> bool:
        if not self.can_edit_structure():
            return False
        loc = _locate(self.model.program, step_id)
        if loc is None:
            return False
        if target_parent_id == step_id or (
            target_parent_id is not None and self.is_descendant(step_id, target_parent_id)
        ):
            return False
        dest = _get_container(self.model.program, target_parent_id, slot)
        node = self.find_step(step_id)
        if dest is None or node is None:
            return False
        src_parent, src_slot, src_index = loc
        src = _get_container(self.model.program, src_parent, src_slot)
        assert src is not None
        without = src[:src_index] + src[src_index + 1 :]
        p1, ok1 = _replace_container(self.model.program, src_parent, src_slot, without)
        if not ok1:
            return False
        dest2 = _get_container(p1, target_parent_id, slot)
        assert dest2 is not None
        position = len(dest2) if index is None else max(0, min(index, len(dest2)))
        after_items = dest2[:position] + (node,) + dest2[position:]
        program, ok2 = _replace_container(p1, target_parent_id, slot, after_items)
        if not ok2:
            return False
        return self._commit(
            replace(self.model, program=program),
            "programs.undo.move_step",
        )

    def set_on_error(self, step_id: str, on_error: Any) -> bool:
        if not isinstance(on_error, OnError):
            return False
        return self._replace_program_step(
            step_id,
            lambda s: replace(s, on_error=on_error),
            "programs.undo.on_error",
        )

    def set_send_param(
        self,
        step_id: str,
        param: Any,
        value: Any,
        *,
        expression: bool = False,
    ) -> bool:
        if not self.can_edit_parameters() or not isinstance(param, str) or not param:
            return False
        step = self.find_step(step_id)
        if not isinstance(step, SendStep):
            return False
        if value is not None and not isinstance(value, _PARAM_VALUE_TYPES):
            return False
        params = dict(step.send.params)
        exprs = dict(step.send.params_expr)
        if value is None:
            params.pop(param, None)
            exprs.pop(param, None)
        elif expression:
            exprs[param] = str(value)
            params.pop(param, None)
        else:
            params[param] = value
            exprs.pop(param, None)
        spec = replace(
            step.send,
            params=tuple(sorted(params.items())),
            params_expr=tuple(sorted(exprs.items())),
        )
        return self._replace_program_step(
            step_id,
            lambda s: replace(s, send=spec) if isinstance(s, SendStep) else s,
            "programs.undo.params",
            allow_params=True,
        )

    def set_send_params(self, step_id: str, params: Any) -> bool:
        if not self.can_edit_parameters() or not isinstance(params, Mapping):
            return False
        untyped = cast("Mapping[object, object]", params)
        if not untyped or not all(
            isinstance(k, str) and bool(k) and isinstance(v, _PARAM_VALUE_TYPES)
            for k, v in untyped.items()
        ):
            return False
        typed_params = cast("Mapping[str, ParamValue]", params)
        step = self.find_step(step_id)
        if not isinstance(step, SendStep):
            return False
        merged_params = dict(step.send.params)
        merged_params.update(typed_params)
        exprs = {k: v for k, v in step.send.params_expr if k not in typed_params}
        spec = replace(
            step.send,
            params=tuple(sorted(merged_params.items())),
            params_expr=tuple(sorted(exprs.items())),
        )
        return self._replace_program_step(
            step_id,
            lambda s: replace(s, send=spec) if isinstance(s, SendStep) else s,
            "programs.undo.params",
            allow_params=True,
        )

    def update_step(
        self,
        step_id: str,
        *,
        title: Any = _KEEP,
        enabled: Any = _KEEP,
        timeout_ms: Any = _KEEP,
        command: Any = _KEEP,
        role_id: Any = _KEEP,
        duration_ms: Any = _KEEP,
        count: Any = _KEEP,
        period_ms: Any = _KEEP,
        when: Any = _KEEP,
        message: Any = _KEEP,
        variable: Any = _KEEP,
        value: Any = _KEEP,
        on_error: Any = _KEEP,
        series: Any = _KEEP,
    ) -> bool:
        raw = {
            key: val
            for key, val in (
                ("title", title),
                ("enabled", enabled),
                ("timeout_ms", timeout_ms),
                ("command", command),
                ("role_id", role_id),
                ("duration_ms", duration_ms),
                ("count", count),
                ("period_ms", period_ms),
                ("when", when),
                ("message", message),
                ("variable", variable),
                ("value", value),
                ("on_error", on_error),
                ("series", series),
            )
            if val is not _KEEP
        }
        if not raw or not self._types_ok(raw):
            return False
        step = self.find_step(step_id)
        if step is None:
            return False
        if self._mode is EditMode.PARAMS_ONLY:
            if set(raw) != {"timeout_ms"} or not isinstance(step, SendStep):
                return False
            return self._apply_step_fields(step_id, step, raw, "programs.undo.params", True)
        if not self.can_edit_structure():
            return False
        return self._apply_step_fields(step_id, step, raw, "programs.undo.edit_step", False)

    @staticmethod
    def _types_ok(raw: Mapping[str, Any]) -> bool:
        for key, val in raw.items():
            if key in ("timeout_ms", "duration_ms", "count", "period_ms"):
                if val is not None and (isinstance(val, bool) or not isinstance(val, int)):
                    return False
            elif key in ("title", "command", "role_id", "when", "message", "variable", "value"):
                if not isinstance(val, str):
                    return False
            elif key == "enabled":
                if not isinstance(val, bool):
                    return False
            elif key == "on_error" and not isinstance(val, OnError):
                return False
            elif key == "series" and not _valid_series_ids(val):
                return False
        return True

    def _apply_step_fields(
        self,
        step_id: str,
        step: Step,
        raw: Mapping[str, Any],
        label_key: str,
        allow_params: bool,
    ) -> bool:
        valid_names = {f.name for f in fields(step)} - {"id"}
        step_changes = {k: v for k, v in raw.items() if k in valid_names}
        send_changes: dict[str, Any] = {}
        if isinstance(step, SendStep):
            for src, dst in (
                ("command", "command"),
                ("role_id", "role"),
                ("timeout_ms", "timeout_ms"),
            ):
                if src in raw:
                    send_changes[dst] = raw[src]
        if not step_changes and not send_changes:
            return False

        def apply(s: Step) -> Step:
            updated = replace(s, **step_changes) if step_changes else s
            if send_changes and isinstance(updated, SendStep):
                updated = replace(updated, send=replace(updated.send, **send_changes))
            return updated

        return self._replace_program_step(step_id, apply, label_key, allow_params=allow_params)

    def change_rule(self, old: Rule | None, new: Rule | None) -> Issue | None:
        """Append, replace or remove one rule, returning a problem without partial changes."""
        rule = new or old
        if not self.can_edit_structure() or rule is None or (old and type(old) is not type(rule)):
            return issue("programs.rules.stale")
        monitor = isinstance(rule, Monitor)
        key = "monitors" if monitor else "guards"
        items: list[Rule] = list(self.model.monitors if monitor else self.model.guards)
        if old is not None:
            if old not in items:
                return issue("programs.rules.stale")
            pos = items.index(old)
            items.pop(pos)
        else:
            pos = len(items)
        if new is not None:
            items.insert(pos, new)
        if monitor:
            after = replace(self.model, monitors=cast("tuple[Monitor, ...]", tuple(items)))
        else:
            after = replace(self.model, guards=cast("tuple[Guard, ...]", tuple(items)))
        if new is not None:
            problem = _rule_problem(after, key, new)
            if problem:
                return problem
        if new != old:
            label = "programs.rules.change_monitor" if monitor else "programs.rules.change_guard"
            self._history.push(
                _CollectionEdit(self._doc, after, self._sources[key], old, new, label, rule.id)
            )
        return None

    def change_definition(self, old: Definition | None, new: Definition | None) -> Issue | None:
        """Change one definition without introducing dangling references in other records."""
        item = new or old
        if not self.can_edit_structure() or item is None or (old and type(old) is not type(item)):
            return issue("programs.rules.stale")
        key, shape, label = _DEFINITIONS[type(item)]
        items: list[Definition] = list(getattr(self.model, key))
        if old is not None and old not in items:
            return issue("programs.rules.stale")
        pos = len(items) if old is None else items.index(old)
        items[pos : pos + int(old is not None)] = [new] if new else []
        after = _with_definitions(self.model, key, tuple(items))
        problem = self._definition_problem(old, new, after, key, shape)
        if problem:
            return problem
        if new != old:
            self._history.push(
                _CollectionEdit(self._doc, after, self._sources[key], old, new, label, item.id)
            )
        return None

    def _definition_problem(
        self,
        old: Definition | None,
        new: Definition | None,
        after: ExperimentDocument,
        key: str,
        shape: str,
    ) -> Issue | None:
        if not after.roles and isinstance(old, Role):
            return issue("experiment.no_roles")
        if isinstance(old, Series) and isinstance(new, Series) and new.source is None:
            original = self._sources[key].get(old.id)
            source = dict(original.members).get("source") if original else None
            if isinstance(source, Node) and source.extras:
                return issue("programs.definitions.source_extensions")
        errors = [p for p in validate_static(after) if p.level is Level.ERROR]
        if errors:
            previous = set(self.static_issues())
            path = f"{key}[{new.id}]" if new else ""
            for problem in errors:
                if problem.path == path or problem not in previous:
                    if (
                        old
                        and (not new or new.id != old.id)
                        and problem.code == "experiment.unknown_id"
                    ):
                        return issue("programs.definitions.used", id=old.id, location=problem.path)
                    return problem
        if new:
            single = _with_definitions(ExperimentDocument("", ""), key, (new,))
            try:
                Decoder(lambda: None).record(single.to_tree()[key][0], shape, f"{key}[{new.id}]")
            except FormatError as exc:
                return exc.problem
        return None

    def add_variable(self, variable: Variable) -> bool:
        if not self.can_edit_structure() or any(v.id == variable.id for v in self.model.variables):
            return False
        return self._commit(
            replace(self.model, variables=self.model.variables + (variable,)),
            "programs.undo.variable",
        )

    def update_variable(
        self,
        var_id: str,
        *,
        type: Any = None,
        initial: Any = _KEEP,
        unit: Any = None,
    ) -> bool:
        if not self.can_edit_structure():
            return False
        if type is not None and not isinstance(type, VariableType):
            return False
        if unit is not None and not isinstance(unit, str):
            return False
        if (
            initial is not _KEEP
            and initial is not None
            and not isinstance(initial, _PARAM_VALUE_TYPES)
        ):
            return False
        out: list[Variable] = []
        found = False
        for item in self.model.variables:
            if item.id == var_id:
                found = True
                if type is not None:
                    item = replace(item, type=type)
                if initial is not _KEEP:
                    item = replace(item, initial=cast("ParamValue | None", initial))
                if unit is not None:
                    item = replace(item, unit=unit)
            out.append(item)
        if not found:
            return False
        return self._commit(
            replace(self.model, variables=tuple(out)),
            "programs.undo.variable",
        )

    def remove_variable(self, var_id: str) -> bool:
        if not self.can_edit_structure() or all(v.id != var_id for v in self.model.variables):
            return False
        remaining = tuple(v for v in self.model.variables if v.id != var_id)
        return self._commit(replace(self.model, variables=remaining), "programs.undo.variable")

    def add_role(self, role: Role) -> bool:
        if not self.can_edit_structure() or self.model.role(role.id) is not None:
            return False
        return self._commit(
            replace(self.model, roles=self.model.roles + (role,)),
            "programs.undo.role",
        )

    def remove_role(self, role_id: str) -> bool:
        if not self.can_edit_structure() or self.model.role(role_id) is None:
            return False
        roles = tuple(r for r in self.model.roles if r.id != role_id)
        return self._commit(replace(self.model, roles=roles), "programs.undo.role")

    def update_role(
        self,
        role_id: str,
        *,
        title: str | None = None,
        protocol_id: str | None = None,
        response_timeout_ms: Any = _KEEP,
        cleanup: Any = _KEEP,
    ) -> bool:
        if not self.can_edit_structure():
            return False
        roles: list[Role] = []
        found = False
        for item in self.model.roles:
            if item.id == role_id:
                found = True
                if title is not None:
                    item = replace(item, title=title)
                if protocol_id is not None:
                    item = replace(item, protocol=replace(item.protocol, id=protocol_id))
                if response_timeout_ms is not _KEEP:
                    item = replace(item, response_timeout_ms=response_timeout_ms)
                if cleanup is not _KEEP:
                    item = replace(item, cleanup=cast("CleanupBlock | None", cleanup))
            roles.append(item)
        if not found:
            return False
        return self._commit(replace(self.model, roles=tuple(roles)), "programs.undo.role")

    def set_default_on_error(self, action: Any) -> bool:
        if not self.can_edit_structure() or not isinstance(action, FaultAction):
            return False
        return self._commit(
            replace(
                self.model, fault_policy=replace(self.model.fault_policy, on_step_error=action)
            ),
            "programs.undo.policy",
        )

    def set_fault_policy(self, policy: FaultPolicy) -> bool:
        if not self.can_edit_structure():
            return False
        return self._commit(
            replace(self.model, fault_policy=policy),
            "programs.undo.policy",
        )

    def undo(self) -> bool:
        """Undo one step allowed by ``EditMode`` (LOCKED refuses; PARAMS_ONLY top param only)."""
        if not self.can_undo():
            return False
        if hasattr(self._history, "undo"):
            return bool(self._history.undo())
        stack = getattr(self._history, "stack", None)
        if stack is not None and stack.canUndo():
            stack.undo()
            return True
        return False

    def redo(self) -> bool:
        """Redo one step allowed by ``EditMode`` (same deterministic rule as ``undo``)."""
        if not self.can_redo():
            return False
        if hasattr(self._history, "redo"):
            return bool(self._history.redo())
        stack = getattr(self._history, "stack", None)
        if stack is not None and stack.canRedo():
            stack.redo()
            return True
        return False

    def _candidate_command(self, redo: bool) -> Any:
        stack = getattr(self._history, "stack", None)
        if stack is not None:
            try:
                index = stack.index() if redo else stack.index() - 1
                return stack.command(index) if 0 <= index < stack.count() else None
            except RuntimeError:
                return None
        getter = getattr(self._history, "command_at", None)
        if callable(getter):
            base_index = self._history.index if redo else self._history.index - 1
            return getter(base_index)
        return None

    @staticmethod
    def _is_param_command(command: Any) -> bool:
        if command is None:
            return False
        edit = getattr(command, "edit", command)
        return getattr(edit, "label_key", None) == "programs.undo.params"

    def can_undo(self) -> bool:
        return self._can_step_history(False)

    def can_redo(self) -> bool:
        return self._can_step_history(True)

    def _can_step_history(self, redo: bool) -> bool:
        if self._mode is EditMode.LOCKED:
            return False
        if self._mode is EditMode.PARAMS_ONLY:
            return self._is_param_command(self._candidate_command(redo))
        if hasattr(self._history, "can_redo" if redo else "can_undo"):
            return bool((self._history.can_redo if redo else self._history.can_undo)())
        stack = getattr(self._history, "stack", None)
        try:
            return bool(stack is not None and (stack.canRedo() if redo else stack.canUndo()))
        except RuntimeError:
            return False

    def static_issues(
        self, protocol_timeouts: Mapping[str, int | None] | None = None
    ) -> tuple[Issue, ...]:
        return tuple(validate_static(self.model, protocol_timeouts=protocol_timeouts))

    def preflight_issues(
        self,
        bindings: Mapping[str, str] | None = None,
        pins: Mapping[str, ProtocolPin] | None = None,
    ) -> tuple[Issue, ...]:
        bmap = dict(bindings or {})
        pin_map = dict(pins or {})
        proto_timeouts: dict[str, int | None] = {}
        for rid, sid in bmap.items():
            pin = pin_map.get(sid)
            if pin is not None and pin.default_timeout_ms is not None:
                proto_timeouts[rid] = pin.default_timeout_ms
        items = list(validate_static(self.model, protocol_timeouts=proto_timeouts))
        items.extend(runner_preflight(self.model, bmap, pin_map))
        seen: set[tuple[str, tuple[tuple[str, str], ...], str]] = set()
        out: list[Issue] = []
        for item in items:
            if item.level is not Level.ERROR:
                continue
            marker = (item.code, item.args, item.path)
            if marker not in seen:
                seen.add(marker)
                out.append(item)
        return tuple(out)

    def save(self, path: Path | None = None) -> SaveResult:
        target = path or self._path
        if target is None:
            return SaveResult(ok=False, needs_path=True)
        if self._codec is None or self._files is None:
            return SaveResult(ok=False, needs_services=True)
        errors = tuple(i for i in self.static_issues() if i.level is Level.ERROR)
        if errors:
            return SaveResult(ok=False, issues=errors)
        try:
            doc = self._codec.validate(self.merged_tree(), source=str(target))
            expected = (
                self._disk_digest if self._path is not None and Path(target) == self._path else None
            )
            if expected is not None:
                doc = replace(doc, disk_digest=expected)
            saved = self._files.save(doc, target)
        except FormatError as exc:
            return SaveResult(ok=False, error=exc.problem, path=target)
        self._root = saved.root
        self._disk_digest = saved.disk_digest
        self._path = Path(target)
        self._doc.mark_saved()
        return SaveResult(ok=True, path=target)
