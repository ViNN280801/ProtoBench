"""Assemble the catalog from the same verified library used by both editors."""

from __future__ import annotations

from dataclasses import dataclass

from protobench_ui.application.connection_profiles import ChannelDraft
from protobench_ui.application.library_programs import ProgramLibraryItem
from protobench_ui.application.protocol_editor import LibraryEntry, ProtocolFiles


@dataclass(frozen=True, slots=True)
class CatalogDevice:
    entry: LibraryEntry
    name: str
    description: str
    command_count: int
    channels: tuple[tuple[str, ChannelDraft], ...]
    programs: tuple[ProgramLibraryItem, ...]


@dataclass(frozen=True, slots=True)
class CatalogChoice:
    entry: LibraryEntry
    channel: ChannelDraft
    program: ProgramLibraryItem | None


def _matches(item: ProgramLibraryItem, entry: LibraryEntry) -> bool:
    """A single device must cover the entire example without other sessions."""
    if len(item.model.roles) != 1:
        return False
    ref = item.model.roles[0].protocol
    return (
        ref.id == entry.key
        and (not ref.version or ref.version == entry.version)
        and (not ref.digest or ref.digest == entry.digest)
        and (not ref.file or ref.file == entry.relative)
    )


def read_catalog(files: ProtocolFiles) -> tuple[CatalogDevice, ...]:
    """Read through the library ports on a worker. Never load settings from raw JSON."""
    entries = files.entries()
    if not entries:
        return ()
    programs = [files.read_program_entry(e) for e in files.program_entries()]
    devices: list[CatalogDevice] = []
    for entry in entries:
        draft = files.read_entry(entry).draft
        channels = tuple(
            (str(h["id"]), files.hint(draft, h["id"])) for h in draft.items("channels")
        )
        devices.append(
            CatalogDevice(
                entry,
                draft.name,
                str(draft.tree()["protocol"].get("description", "")),
                len(draft.items("commands")),
                channels,
                tuple(p for p in programs if _matches(p, entry)),
            )
        )
    return tuple(devices)
