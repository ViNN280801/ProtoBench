"""Document interchange with an injected loader for optional YAML and regex support."""

from __future__ import annotations

from abc import ABC, abstractmethod
import hashlib
import json
from collections.abc import Callable
from configparser import Error as ConfigError
from dataclasses import dataclass
from functools import partial
from types import ModuleType
from typing import Any, Protocol as TypingProtocol, cast

from protobench_storage.formats.descriptors import (
    EXPERIMENT_KIND,
    KIND,
    RECORDS,
    VERSION,
    Tree,
    schema,
)
from protobench_storage.formats.document import Decoder, Finding, Node, fail
from protobench_storage.formats.document import FormatError as FormatError
from protobench_storage.formats.migrations import STEPS, migrate
from protobench_storage.formats.project import Projection
from protobench_storage.formats.validate import validate as validate_protocol
from protobench_storage.experiment import ExperimentDocument
from protobench_storage.experiment_preflight import validate_static
from protobench_frames.model.protocol import Protocol
from protobench_frames.receive.settings import Compiler
from protobench_core.validation import Issue, Level, issue
from protobench_storage.connection_tree import MAX_BYTES, secret_key
from protobench_storage.formats.ini import Ini, check_assignments, sections
from protobench_storage.formats.readers import (
    Budget,
    Json,
    Located,
    Yaml,
    check_text,
    location,
    scalar,
)
from protobench_storage.receive_regex import compile_pattern


def _json(tree: Any) -> bytes:
    return json.dumps(tree, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _bounded(data: bytes) -> bytes:
    if len(data) > MAX_BYTES:
        fail("", "formats.limit")
    return data


@dataclass(frozen=True, slots=True)
class Document:
    """Immutable ``root`` tree with a model snapshot projected from that tree.

    ``encode`` and ``Files.save`` serialize ``root``; ``_projection`` is a view of
    the same tree. Do not combine a stale ``root`` with an unrelated model.
    """

    root: Node
    issues: tuple[Finding, ...]
    _projection: Protocol | ExperimentDocument | None
    disk_digest: str | None = None

    @property
    def protocol(self) -> Protocol:
        if not isinstance(self._projection, Protocol):
            fail("commands", "formats.unsupported")
        return self._projection

    @property
    def experiment(self) -> ExperimentDocument:
        if not isinstance(self._projection, ExperimentDocument):
            fail("format", "formats.unsupported")
        return self._projection

    @property
    def digest(self) -> str:
        return hashlib.sha256(_json(self.root.tree())).hexdigest()


def schema_text(root: str = "Document") -> str:
    return json.dumps(schema(root), ensure_ascii=False, indent=2) + "\n"


def _count(value: object, depth: int, budget: Budget) -> None:
    budget.count(depth, "")
    if isinstance(value, dict):
        for key, child in cast(Tree, value).items():
            check_text(key, "")
            _count(child, depth + 1, budget)
    elif isinstance(value, list):
        for member in cast(list[object], value):
            _count(member, depth + 1, budget)
    else:
        scalar(value, "")


def _ini(tree: Tree, root: str) -> bytes:
    result = bytearray()
    for section, leaves in sections(tree, root):
        result.extend(f"[{section}]\n".encode())
        for key, value in leaves.items():
            raw = _json(value)
            for ch in ("\x85", "\u2028", "\u2029"):
                raw = raw.replace(ch.encode(), f"\\u{ord(ch):04x}".encode())
            result.extend(key.encode() + b" = " + raw + b"\n")
            if len(result) > MAX_BYTES:
                fail("", "formats.limit")
        result.extend(b"\n")
    return bytes(result)


def _check_hint(value: object, path: str) -> None:
    if isinstance(value, dict):
        for key, child in cast(Tree, value).items():
            if secret_key(key):
                fail(path + "." + key)
            _check_hint(child, path)
    elif isinstance(value, list):
        for item in cast(list[object], value):
            _check_hint(item, path)


class TreeCodec(ABC):
    shape: str
    kind: str

    def __init__(self, load: Callable[[str], ModuleType]):
        self.load = load

    def encode(self, document: Document, fmt: str = "json") -> bytes:
        if document.root.descriptor != RECORDS[self.shape]:
            fail("format")
        tree = document.root.tree()
        if fmt == "json":
            return _bounded(_json(tree))
        if fmt == "ini":
            return _bounded(_ini(tree, self.shape))
        if fmt == "yaml":
            y = self.load("yaml")
            return _bounded(
                y.dump(
                    tree,
                    Dumper=getattr(y, "CSafeDumper", y.SafeDumper),
                    sort_keys=False,
                    encoding="utf-8",
                    allow_unicode=False,
                )
            )
        fail("", "formats.syntax")

    def _parse(self, text: str, fmt: str, budget: Budget) -> Tree:
        result: Any
        if fmt == "json":
            result = Json(text, budget).read()
        elif fmt == "yaml":
            result = Yaml(text, budget, self.load("yaml")).read()
        elif fmt == "ini":
            result = Ini(text, budget).read(self.shape)
            _count(result, 1, Budget(budget.deadline))
        else:
            fail("", "formats.syntax")
        if not isinstance(result, dict):
            fail("", "formats.value", 1)
        return cast(Tree, result)

    def validate(self, tree: Tree, *, source: str = "") -> Document:
        """Recheck an edited tree before taking a snapshot."""
        try:
            _count(tree, 1, Budget.start())
            # Editor actions may share subtrees. Stop before multiplying a
            # single large literal by every reference in the draft.
            encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            data = bytearray()
            for token in encoder.iterencode(tree):
                data.extend(token.encode())
                if len(data) > MAX_BYTES:
                    fail("", "formats.limit")
            return self.decode(bytes(data), source=source)
        except FormatError as exc:
            raise FormatError(exc.problem, exc.problem.line, source) from exc
        except (ValueError, TypeError, RecursionError) as exc:
            raise FormatError(issue("formats.value"), source=source) from exc

    def decode(self, data: bytes, fmt: str = "json", *, source: str = "") -> Document:
        try:
            text = _bounded(data).decode()
            return self._decode(text, fmt, source)
        except FormatError as exc:
            raise FormatError(exc.problem, exc.problem.line, source) from exc
        except (MemoryError, RecursionError, OverflowError) as exc:
            raise FormatError(issue("formats.limit"), source=source) from exc
        except (ValueError, ConfigError) as exc:
            raise FormatError(issue("formats.syntax"), source=source) from exc

    def _decode(self, text: str, fmt: str, source: str) -> Document:
        budget = Budget.start()
        tree = self._parse(text, fmt, budget)
        decoder = Decoder(budget.check_time)
        try:
            migrated, report = migrate(tree, VERSION, STEPS, kind=self.kind)
            if report:
                _count(migrated, 1, Budget(budget.deadline))
                decoder.warnings.extend(report)
            budget.check_time()
            root = decoder.record(migrated, self.shape)
            if fmt == "ini" and not report:
                check_assignments(cast(Located, tree), root)
            budget.check_time()
            snapshot = self._project(root, migrated, budget)
        except FormatError as exc:
            # Every diagnostic in a single-line JSON document already points to line 1.
            if fmt == "json" and "\n" in text and exc.problem.code != "formats.limit":
                tree = Json(text, Budget(budget.deadline), marks=True).read()
            raise FormatError(
                exc.problem, exc.problem.line or location(tree, exc.problem.path)
            ) from exc
        del migrated
        budget.check_time()
        if fmt == "json" and decoder.warnings and "\n" in text:
            tree = Json(text, Budget(budget.deadline), marks=True).read()

        def locate(item: Issue) -> Finding:
            budget.check_time()
            return Finding(
                item.code, item.args, item.level, item.path, source, location(tree, item.path)
            )

        return Document(root, tuple(map(locate, decoder.warnings)), snapshot)

    @abstractmethod
    def _project(
        self, root: Node, tree: Tree, budget: Budget
    ) -> Protocol | ExperimentDocument | None: ...


class EmbeddedProfile(TypingProtocol):
    """Profile payload available after the caller validates its outer envelope."""

    @property
    def protocol(self) -> bytes | None: ...


class Codec(TreeCodec):
    kind = KIND
    shape = "Document"

    def __init__(self, load: Callable[[str], ModuleType], *, compiler: Compiler | None = None):
        super().__init__(load)
        self.compiler: Compiler = compiler or partial(compile_pattern, load=load)

    def embedded(self, profile: EmbeddedProfile, *, source: str = "") -> Document | None:
        """Decode a protocol only on an explicit bind request."""
        return None if profile.protocol is None else self.decode(profile.protocol, source=source)

    def _project(self, root: Node, tree: Tree, budget: Budget) -> Protocol | None:
        for hint in tree.get("channels", ()):
            _check_hint(hint, f"channels[{hint['id']}]")
        budget.check_time()
        known = root.tree(known_only=True)
        projector = Projection()
        snapshot = projector.project(known)
        validate_protocol(known, snapshot, self.compiler, budget.check_time)
        return snapshot


DEFAULT_APP_VERSION = "0.1.0.0"


def experiment_tree(model: ExperimentDocument) -> Tree:
    """``model.to_tree()`` with a default 4-part ``app.version`` for new drafts."""
    tree = model.to_tree()
    if not model.app_version:
        tree["app"] = {"version": DEFAULT_APP_VERSION}
    return tree


class ExperimentCodec(TreeCodec):
    """Decode and validate an experiment without opening channels."""

    kind = EXPERIMENT_KIND
    shape = "Experiment"

    def from_model(self, model: ExperimentDocument) -> Document:
        """Validate and wrap a typed model into a saveable ``Document``."""
        return self.validate(experiment_tree(model))

    def _parse(self, text: str, fmt: str, budget: Budget) -> Tree:
        result = super()._parse(text, fmt, budget)
        if result.get("format") != self.kind:
            raise FormatError(
                issue(
                    "experiment.wrong_kind",
                    "format",
                    expected=self.kind,
                    found=str(result.get("format", "")),
                )
            )
        return result

    def _project(self, root: Node, tree: Tree, budget: Budget) -> ExperimentDocument:
        budget.check_time()
        doc = ExperimentDocument.from_tree(root.tree(known_only=True))
        errors = [
            item
            for item in validate_static(doc, check_time=budget.check_time)
            if item.level is Level.ERROR
        ]
        if errors:
            first = errors[0]
            raise FormatError(first)
        budget.check_time()
        return doc
