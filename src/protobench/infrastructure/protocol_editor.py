"""Protocol editor operations. Run on workers only, never bind a channel."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import struct
import zlib
from typing import Any, cast
from uuid import uuid4
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import lru_cache, partial
from weakref import ref
from pathlib import Path
from types import ModuleType

from protobench.application.connection_profiles import ChannelDraft
from protobench.application.library_programs import (
    LibraryProgramEntry,
    ProgramLibraryItem,
    program_manifest_entries,
)
from protobench.application.protocol_editor import LibraryEntry, Recovery, valid_recovery_token
from protobench.domain.formats.descriptors import ID, Tree
from protobench.domain.formats.document import Decoder, Finding, Frozen, fail
from protobench.infrastructure.connection_json import from_hint
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.infrastructure.formats.readers import Json, Budget
from protobench.infrastructure.connection_tree import MAX_BYTES
from protobench.infrastructure.profile_ini import read_limited, atomic_write
from protobench.application.protocol_editor import Checked, Draft, Row, Stored
from protobench.application import frame_engine
from protobench.domain.model.protocol import Overrides
from protobench.domain.formats.document import FormatError
from protobench.domain.formats.project import literal, literal_count, Projection
from protobench.domain.frame.builder import BuiltFrame
from protobench.domain.resolve.resolver import NO_OVERRIDES, resolve, ResolvedCommand
from protobench.domain.model.layout import (
    MAX_FRAME,
    Address,
    Bits,
    Checksum,
    Field,
    Length,
    Payload,
    Size,
)
from protobench.domain.model.rules import InsertBytes, RemoveBytes
from protobench.domain.model.types import encode
from protobench.domain.receive.settings import width
from protobench.domain.validation import Issue, Level, issue
from protobench.infrastructure.formats import Codec, Document, ExperimentCodec
from protobench.infrastructure.formats.files import Files


def _stored(doc: Document) -> Stored:
    assert doc.disk_digest
    return Stored(Draft(doc.root.tree()), doc.digest, doc.disk_digest, doc.issues)


def _maximum_request(resolved: ResolvedCommand) -> int:
    """Bound the initial buffer without substituting guessed send arguments."""
    total = 0
    for block in resolved.blocks:
        if isinstance(block, Payload):
            continue  # Empty slot. Non-empty payloads were already expanded.
        if isinstance(block, (Field, Bits)) and isinstance(block.size, Size):
            count = literal_count(block.size.expr, block.id)
            if count is None:
                return MAX_FRAME
            block = replace(block, size=count)
        size = width(block, resolved.command.code)
        if size is None:
            if not isinstance(block, Field) or block.value is None:
                return MAX_FRAME
            size = len(encode(block, block.value, encoding=resolved.settings.encoding or "ascii"))
        if (
            isinstance(block, (Length, Checksum))
            and f"layout.{block.id}.representation" in resolved.provenance
        ):
            size *= 2
        total += size
    return min(total, MAX_FRAME)


def _impossible_rule(resolved: ResolvedCommand) -> Issue | None:
    """A position invalid even at maximum width cannot work for any input."""
    maximum = _maximum_request(resolved)
    for stage in ("logical", "framed", "wire"):
        if stage == "wire" and resolved.settings.escaping.enabled:
            maximum = min(MAX_FRAME, 2 * maximum)
        for rule in resolved.rules:
            if rule.stage != stage:
                continue
            points = maximum + int(isinstance(rule, InsertBytes))
            position = points + rule.index if rule.index < 0 else rule.index
            if not 0 <= position < points or (
                isinstance(rule, RemoveBytes) and position + rule.count > maximum
            ):
                return issue("frame.error.size", f"rules[{rule.id}]")
            if isinstance(rule, RemoveBytes):
                maximum -= rule.count
            elif isinstance(rule, InsertBytes):
                maximum = min(MAX_FRAME, maximum + len(rule.data))
    return None


def _frame(
    resolved: ResolvedCommand, example: Tree, variant: str | None, trace: bool
) -> BuiltFrame:
    values = {
        p.id: literal(example[p.id], p.type, p.id)
        for p in resolved.command.params
        if p.id in example
    }
    from protobench.domain.expr import StepCounter
    from protobench.domain.frame.values import Context

    frame = frame_engine.build_frame(resolved, values, Context(counter=StepCounter(0)), trace=trace)
    if not frame.issues:
        return frame

    path = f"commands[{resolved.command.id}]"
    if variant:
        path += f".variants[{variant}]"

    def diagnostic(problem: Issue) -> Issue:
        # Session addresses and required arguments can be supplied at send time.
        missing = problem.code in ("frame.error.parameter", "expr.error.provider_unavailable") or (
            problem.code == "frame.error.reference"
            and any(
                isinstance(b, Address) and b.source == "session" and b.id == problem.path
                for b in resolved.blocks
            )
        )
        return replace(
            problem,
            path=f"{path}.{problem.path}",
            level=Level.WARNING if missing else problem.level,
        )

    problems = tuple(map(diagnostic, frame.issues))
    if resolved.rules and all(p.level == Level.WARNING for p in problems):
        invalid = _impossible_rule(resolved)
        if invalid:
            problems += (diagnostic(invalid),)
    return replace(frame, issues=problems)


def _preview(
    doc: Document, command: str, variant: str | None, send: Overrides | None = None
) -> Checked:
    """Check every offline request. Only the explicitly selected one needs byte traces."""
    tree = doc.root.tree(known_only=True)
    # Advanced reply matching can preclude binding a document. It does not
    # change the transmit projection checked by the format reader.
    protocol = Projection().project(tree)
    groups = {g.id: g for g in protocol.groups}
    variants: list[str | None] = [v.id for v in protocol.variants or ()] or [None]
    problems: list[Issue] = list(doc.issues)
    frame = BuiltFrame()
    reply: tuple[str, ...] = ()
    selected_resolved: ResolvedCommand | None = None
    selected_id = ""
    if command and variant not in variants:
        frame = BuiltFrame(issues=(issue("editor.variant_pending", "variants", Level.WARNING),))
    budget = Budget.start()
    for cmd, item in zip(protocol.commands, tree["commands"], strict=True):
        if item.get("direction") == "unsolicited":
            continue
        group = groups.get(cmd.group or "")
        local = replace(protocol, commands=(cmd,), groups=(group,) if group else ())
        for key in variants:
            budget.check_time()
            selected = cmd.id == command and key == variant
            active_send = (send or NO_OVERRIDES) if selected else NO_OVERRIDES
            resolved = resolve(local, cmd.id, active_send, variant=key)
            result = _frame(resolved, item.get("example", {}), key, selected)
            problems.extend(result.issues)
            if selected:
                frame = result
                reply = tuple(b.id for b in resolved.response or () if b.enabled)
                selected_resolved = resolved
                selected_id = cmd.id
    budget.check_time()
    return Checked(
        doc.digest, tuple(problems), frame, reply, selected_resolved, selected_id, protocol
    )


_PREVIEW_LIMIT = 64 * 1024
_PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _image_stream(raw: bytes, color: int, depth: int) -> bytearray:
    """Check the chunk boundaries and CRCs. Permit only static raster data."""
    cursor = 8
    stream = bytearray()
    # Consume each permitted metadata chunk once. No text, embedded profiles or animation.
    sizes: dict[bytes, Sequence[int]] = {b"IHDR": (13,), b"pHYs": (9,)}
    if color == 3:
        sizes[b"PLTE"] = range(3, 3 * (1 << depth) + 1, 3)
    else:
        sizes[b"bKGD"] = (2 if color in (0, 4) else 6,)
        if color in (0, 2):
            sizes[b"tRNS"] = sizes[b"bKGD"]
    while cursor + 12 <= len(raw):
        size, tag = struct.unpack_from(">I4s", raw, cursor)
        end = cursor + 8 + size
        if end + 4 > len(raw) or zlib.crc32(raw[cursor + 4 : end]) != int.from_bytes(
            raw[end : end + 4]
        ):
            break
        if tag == b"IDAT":
            if b"PLTE" in sizes:
                break
            stream.extend(raw[cursor + 8 : end])
        elif tag == b"IEND" and not size and end + 4 == len(raw):
            return stream
        elif stream or size not in sizes.pop(tag, ()):
            break
        elif tag == b"PLTE":
            sizes[b"bKGD"] = (1,)
            sizes[b"tRNS"] = range(1, size // 3 + 1)
        cursor = end + 4
    raise ValueError


def _valid_preview(raw: bytes) -> bool:
    """Bound the decoded row size as well as the input, before any GUI image load."""
    if not 45 <= len(raw) <= _PREVIEW_LIMIT or not raw.startswith(_PNG_HEADER):
        return False
    width, height, depth, color, compression, filtering, interlace = struct.unpack_from(
        ">IIBBBBB", raw, 16
    )
    if not (1 <= width <= 520 and 1 <= height <= 344) or compression or filtering or interlace:
        return False
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if not channels or depth not in (1, 2, 4, 8, 16):
        return False
    if (color == 3 and depth == 16) or (color not in (0, 3) and depth < 8):
        return False
    stride = 1 + (width * depth * channels + 7) // 8
    expected = stride * height
    inflater = zlib.decompressobj()
    pixels = inflater.decompress(_image_stream(raw, color, depth), expected + 1)
    return (
        len(pixels) == expected
        and inflater.eof
        and not inflater.unused_data
        and all(method <= 4 for method in pixels[::stride])
    )


def _preview_png(value: object) -> bytes:
    if not isinstance(value, str) or not 0 < len(value) <= 4 * ((_PREVIEW_LIMIT + 2) // 3):
        return b""
    try:
        raw = base64.b64decode(value, validate=True)
        if _valid_preview(raw) and base64.b64encode(raw).decode("ascii") == value:
            return raw
    except (ValueError, zlib.error):
        pass
    return b""


def _entry(raw: object, *, previews: bool = True) -> LibraryEntry:
    if not isinstance(raw, dict):
        fail("entries")
    item = cast(Tree, raw)
    if item.get("kind") != "protocol" or any(
        not isinstance(item.get(k), str) for k in ("id", "version", "digest", "path")
    ):
        fail("entries")
    if not re.fullmatch(ID, item["id"]) or not re.fullmatch("[a-f0-9]{64}", item["digest"]):
        fail("entries")
    path = item["path"]
    if len(path) > 512 or not all(
        re.fullmatch("[A-Za-z0-9_-][A-Za-z0-9_.-]*", part) and not part.endswith(".")
        for part in path.split("/")
    ):
        fail("entries")
    slug = item.get("device_class", "")
    if not isinstance(slug, str) or not re.fullmatch("[a-z][a-z0-9_]{0,47}", slug):
        slug = ""
    preview = _preview_png(item.get("preview_png")) if previews else b""
    return LibraryEntry(item["id"], item["version"], item["digest"], path, slug, preview)


class DraftDecoder(Decoder):
    """A local draft can contain unfinished text in directly editable fields."""

    def value(self, value: Any, shape: str, path: str) -> Frozen:
        if shape in ("ms", "delay", "retries") and type(value) in (str, int):
            return cast(str | int, value)
        if shape in ("encoding", "order", "hex") and isinstance(value, str):
            return value
        return super().value(value, shape, path)


class EditorFiles:
    def __init__(
        self,
        load: Callable[[str], ModuleType],
        writer: str,
        library: Path,
        drafts: Path | None = None,
    ):
        self.codec = Codec(load)
        self.files = Files(self.codec, writer)
        self.library = library
        self.drafts = drafts
        self._load = load
        self._writer = writer

    def _draft_file(self, token: str) -> Path:
        if (
            self.drafts is None
            or self.drafts.is_symlink()
            or self.drafts.is_junction()
            or not re.fullmatch("[a-f0-9]{32}", token)
        ):
            fail("", "formats.io")
        path = self.drafts / (token + ".json")
        if path.is_symlink() or path.is_junction():
            fail("", "formats.io")
        return path

    def keep(self, snapshot: Recovery) -> str:
        # Contents stay out of settings and protocol exports. Check recoverability
        # before reporting success, even for drafts that cannot be sent or saved.
        token = uuid4().hex
        path = self._draft_file(token)
        data = bytearray()
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for part in encoder.iterencode(snapshot.draft.record(Row())):
            data.extend(part.encode())
            if len(data) > MAX_BYTES:
                fail("", "formats.limit")
        self._decode_draft(bytes(data))
        atomic_write(path, bytes(data))
        return ".".join(
            (token, hashlib.sha256(data).hexdigest(), snapshot.digest, snapshot.disk or "")
        )

    @staticmethod
    def _decode_draft(data: bytes) -> Draft:
        if len(data) > MAX_BYTES:
            fail("", "formats.limit")
        budget = Budget.start()
        tree = Json(data.decode(), budget).read()
        DraftDecoder(budget.check_time).value(tree, "Document", "")
        return Draft(tree)

    def _recovery_file(self, token: str) -> Path:
        if not valid_recovery_token(token):
            fail("", "formats.io")
        return self._draft_file(token.partition(".")[0])

    def recover(self, token: str) -> Recovery:
        data = read_limited(self._recovery_file(token), MAX_BYTES)
        _, checksum, digest, disk = token.split(".")
        if hashlib.sha256(data).hexdigest() != checksum:
            fail("", "formats.conflict")
        return Recovery(self._decode_draft(data), digest, disk or None)

    def forget(self, token: str) -> None:
        self._recovery_file(token).unlink(missing_ok=True)

    def check(
        self, draft: Draft, command: str, variant: str | None, send: Overrides | None = None
    ) -> Checked:
        # Reuse matches compiled during validation only for this document revision.
        compiler = lru_cache(maxsize=32)(partial(compile_pattern, load=self._load))
        codec = Codec(self._load, compiler=compiler)
        checked = _preview(codec.validate(draft.tree()), command, variant, send)
        return replace(checked, source=ref(draft), compiler=compiler)

    def read(self, path: Path) -> Stored:
        self._user_path(path)
        return _stored(self.files.read(path))

    def save(self, draft: Draft, path: Path, expected: str | None) -> Stored:
        self._user_path(path, writing=True)
        doc = self.codec.validate(draft.tree())
        checked = _preview(doc, "", None)
        for problem in checked.issues:
            if problem.level == Level.ERROR:
                raise FormatError(problem, source=str(path))
        return replace(
            _stored(self.files.save(replace(doc, disk_digest=expected), path)),
            edit_digest=checked.digest,
        )

    def _user_path(self, path: Path, *, writing: bool = False) -> None:
        try:
            target = path.resolve()
            if target.is_relative_to(self.library.resolve()) or (
                writing and self.drafts and target.is_relative_to(self.drafts.resolve())
            ):
                fail("", "formats.io")
        except (RuntimeError, OSError) as exc:
            raise FormatError(Finding("formats.io"), source=str(path)) from exc

    def parse(self, text: str, shape: str) -> Any:
        if len(text) > MAX_BYTES or len(text.encode()) > MAX_BYTES:
            fail("", "formats.limit")
        budget = Budget.start()
        value = Json(text, budget).read()
        Decoder(budget.check_time).value(value, shape, "")
        return value

    def hint(self, draft: Draft, key: str) -> ChannelDraft:
        known = self.codec.validate(draft.tree()).root.tree(known_only=True)
        for hint in known.get("channels", ()):
            if hint["id"] == key:
                try:
                    return from_hint(hint)
                except ValueError as exc:
                    raise FormatError(Finding("connection_profiles.setup")) from exc
        fail("channels")

    def _resource(self, name: str) -> Path:
        path = self.library
        for part in ("", *name.split("/")):
            path = path / part
            if path.is_symlink() or path.is_junction() or path.is_reserved():
                fail("entries", "formats.io")
        return path

    def entries(self) -> tuple[LibraryEntry, ...]:
        return self._entries(previews=True)

    def _entries(self, *, previews: bool) -> tuple[LibraryEntry, ...]:
        try:
            path = self._resource("manifest.json")
            if not path.exists():
                return ()
            limit = 1024 * 1024
            raw = read_limited(path, limit)
            if len(raw) > limit:
                fail("entries", "formats.limit")
            manifest = Json(raw.decode(), Budget.start()).read()
            if not isinstance(manifest, dict) or not isinstance(
                cast(Tree, manifest).get("entries"), list
            ):
                fail("entries")
            entries = tuple(
                _entry(obj, previews=previews) for obj in cast(Tree, manifest)["entries"]
            )
            if len({e.key for e in entries}) != len(entries):
                fail("entries", "frame.error.identity")
            return entries
        except (OSError, UnicodeError) as exc:
            raise FormatError(Finding("formats.io")) from exc

    def _verified_library_doc(self, entry: LibraryEntry) -> Document:
        if entry not in self._entries(previews=False):
            fail("entries")
        doc = self.files.read(self._resource(entry.relative))
        tree = doc.root.tree()
        info = tree["protocol"]
        if (info["id"], info.get("version", ""), doc.digest) != (
            entry.key,
            entry.version,
            entry.digest,
        ) or "x-library" in tree:
            fail("entries", "formats.conflict")
        return doc

    def copy(self, entry: LibraryEntry) -> Draft:
        doc = self._verified_library_doc(entry)
        tree = doc.root.tree()
        info = tree["protocol"]
        tree["x-library"] = {"id": entry.key, "version": entry.version, "digest": entry.digest}
        info["id"] = uuid4().hex
        return Draft(tree)

    def read_entry(self, entry: LibraryEntry) -> Stored:
        """Return the verified library protocol unchanged, without ``x-library`` or writes."""
        return _stored(self._verified_library_doc(entry))

    def program_entries(self) -> tuple[LibraryProgramEntry, ...]:
        """Read ``programs_manifest.json`` strictly; absent manifest means no programs."""
        try:
            path = self._resource("programs_manifest.json")
            if not path.exists():
                return ()
            limit = 1024 * 1024
            raw = read_limited(path, limit)
            if len(raw) > limit:
                fail("entries", "formats.limit")
            manifest = Json(raw.decode(), Budget.start()).read()
        except (OSError, UnicodeError) as exc:
            raise FormatError(Finding("formats.io")) from exc
        try:
            return program_manifest_entries(manifest)
        except (ValueError, TypeError):
            fail("entries")

    def read_program_entry(self, entry: LibraryProgramEntry) -> ProgramLibraryItem:
        """Verify manifest membership, byte sha256 and official experiment codec rules."""
        if entry not in self.program_entries():
            fail("entries")
        path = self._resource(entry.relative)
        if path.is_symlink():
            fail("entries", "formats.io")
        try:
            raw = read_limited(path, MAX_BYTES)
        except OSError as exc:
            raise FormatError(Finding("formats.io")) from exc
        if len(raw) > MAX_BYTES:
            fail("entries", "formats.limit")
        if hashlib.sha256(raw).hexdigest() != entry.digest:
            fail("entries", "formats.conflict")
        doc = ExperimentCodec(self._load).decode(raw, "json", source=str(path))
        return ProgramLibraryItem(entry=entry, model=doc.experiment, digest=entry.digest)
