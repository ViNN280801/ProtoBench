"""Pure builders and storage helpers for the built-in photometer example (UX35)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from protobench_ui.application.connection_profiles import (
    ChannelDraft,
    ConnectionProfile,
    ProfileEntry,
    ProfileFiles,
    Retry,
)
from protobench_ui.application.experiment_editor import CodecPort, FilesPort
from protobench_ui.application.protocol_editor import Draft, ProtocolFiles
from protobench_storage.experiment import (
    CleanupBlock,
    ExperimentDocument,
    FaultAction,
    FaultPolicy,
    LoopStep,
    ProtocolRef,
    RecordStep,
    Role,
    SendSpec,
    SendStep,
    Series,
    SeriesSource,
    Step,
    WaitStep,
)
from protobench_storage.formats.project import Projection
from protobench_frames.model.protocol import Protocol as ProtocolModel
from protobench_transports.network import TcpSettings
from protobench_storage.simulator.world_protocol import (
    PH_PROTOCOL_ID,
    photometer_protocol_tree,
)

EXAMPLE_DIRNAME = "examples"
EXAMPLE_PROTOCOL_FILENAME = "photometer_protocol.json"
EXAMPLE_PROGRAM_FILENAME = "photometer_program.json"
EXAMPLE_ROLE_ID = "photometer"
EXAMPLE_SERIES_ID = "absorbance"
EXAMPLE_PROTOCOL_ID = PH_PROTOCOL_ID
LOOP_COUNT = 3


class ExampleServerPort(Protocol):
    """Lifecycle and bound loopback port of the example TCP simulator."""

    @property
    def port(self) -> int: ...

    def start(self) -> None: ...

    def close(self) -> None: ...


def example_file_paths(settings_path: Path) -> tuple[Path, Path]:
    """(protocol, program) paths in one portable folder next to the settings profile."""
    folder = settings_path.parent / EXAMPLE_DIRNAME
    return folder / EXAMPLE_PROTOCOL_FILENAME, folder / EXAMPLE_PROGRAM_FILENAME


def photometer_profile_draft(port: int) -> ChannelDraft:
    """TCP client draft to the loopback simulator on an explicit ephemeral port."""
    settings = TcpSettings(
        role="client",
        host="127.0.0.1",
        port=port,
        connect_timeout_ms=2000,
        auto_reconnect=False,
    )
    return ChannelDraft(settings=settings, retry=Retry(enabled=False))


def photometer_connection_profile(name: str, port: int) -> ConnectionProfile:
    """Saved connection profile pointing at the current simulator port."""
    return ConnectionProfile(name=name, channel=photometer_profile_draft(port))


def photometer_protocol_draft(name: str, app_version: str) -> Draft:
    """Protocol editor draft matching the photometer simulator wire commands."""
    tree = photometer_protocol_tree(PH_PROTOCOL_ID, compatible=True)
    byte_order = tree["defaults"].pop("byte_order", "big")
    tree["protocol"]["byte_order"] = byte_order
    tree["protocol"]["name"] = name
    tree["app"]["version"] = app_version
    return Draft(tree)


def photometer_protocol_model(name: str, app_version: str) -> ProtocolModel:
    """Projected protocol model of the example (identical command set to the device)."""
    return Projection().project(photometer_protocol_draft(name, app_version).tree())


def photometer_program_model(
    name: str,
    app_version: str,
    *,
    protocol_id: str = EXAMPLE_PROTOCOL_ID,
    protocol_file: str = EXAMPLE_PROTOCOL_FILENAME,
    role_id: str = EXAMPLE_ROLE_ID,
    loop_count: int = LOOP_COUNT,
    pause_ms: int = 40,
) -> ExperimentDocument:
    """Runnable absorbance example with series recording and lamp-off cleanup."""
    if not 1 <= loop_count <= 100:
        raise ValueError("loop count out of range")
    if not 1 <= pause_ms <= 5000:
        raise ValueError("pause out of range")
    lamp_step = SendSpec(role=role_id, command="lamp_off")
    measure_steps: tuple[Step, ...] = (
        SendStep(id="measure_step", send=SendSpec(role=role_id, command="measure")),
        RecordStep(id="record_step", series=(EXAMPLE_SERIES_ID,)),
        WaitStep(id="loop_pause", duration_ms=pause_ms),
    )
    program: tuple[Step, ...] = (
        SendStep(id="start_lamp", send=SendSpec(role=role_id, command="start")),
        WaitStep(id="warmup_pause", duration_ms=pause_ms),
        LoopStep(id="measure_loop", count=LOOP_COUNT, steps=measure_steps),
        SendStep(id="read_back", send=SendSpec(role=role_id, command="read_a")),
        SendStep(id="lamp_off_step", send=lamp_step),
    )
    role = Role(
        id=role_id,
        protocol=ProtocolRef(id=protocol_id, file=protocol_file),
        response_timeout_ms=1000,
        cleanup=CleanupBlock(
            deadline_ms=5000,
            steps=(SendStep(id="cleanup_lamp_off", send=lamp_step),),
        ),
    )
    return ExperimentDocument(
        id="photometer_simulator_example",
        name=name,
        app_version=app_version,
        roles=(role,),
        series=(
            Series(
                id=EXAMPLE_SERIES_ID,
                source=SeriesSource(role=role_id, command="measure", field="A"),
            ),
        ),
        program=program,
        fault_policy=FaultPolicy(on_step_error=FaultAction.STOP, on_disconnect=FaultAction.STOP),
    )


_EXAMPLE_PROFILE_STEM = hashlib.sha256(b"protobench.example.photometer.profile.v1").hexdigest()[:32]


def _example_profile_name(entries: list[ProfileEntry], own_path: Path, wanted: str) -> str:
    taken = {e.profile.name.casefold() for e in entries if e.path != own_path}
    if wanted.casefold() not in taken:
        return wanted
    candidate = f"{wanted} (example)"
    suffix = 2
    while candidate.casefold() in taken:
        candidate = f"{wanted} (example {suffix})"
        suffix += 1
    return candidate


def upsert_example_profile(
    files: ProfileFiles, profile: ConnectionProfile
) -> tuple[ProfileEntry, tuple[ProfileEntry, ...]]:
    """Create or update only the dedicated example profile path, skipping identical writes.

    Identity is a deterministic managed filename, never the localized display name:
    language switches reuse one entry and colliding user profiles are left untouched.
    Returns the saved entry and the fresh profile list. Raises the storage port's
    ``ProfileConflict``, ``ValueError`` or ``OSError`` on write or concurrency failure.
    """
    entries, _ = files.list_profiles()
    path = files.new_path().parent / f"{_EXAMPLE_PROFILE_STEM}.json"
    existing = next((e for e in entries if e.path == path), None)
    name = _example_profile_name(entries, path, profile.name)
    after = profile if name == profile.name else replace(profile, name=name)
    if existing is not None and existing.profile.image_png and not after.image_png:
        after = replace(after, image_png=existing.profile.image_png)
    if existing is not None and existing.profile == after:
        return existing, tuple(entries)
    before = existing.profile if existing is not None else None
    files.change(path, before, after)
    fresh, _ = files.list_profiles()
    saved = next((e for e in fresh if e.path == path), None)
    if saved is None:
        raise OSError("saved profile is missing from the store listing")
    return saved, tuple(fresh)


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    if path.is_symlink() or path.is_junction():
        raise ValueError("refusing linked example file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_protocol_file(files: ProtocolFiles, draft: Draft, path: Path) -> None:
    """Atomically save the example protocol unless the file already has this content."""
    expected = _sha256(path)
    if expected is not None:
        try:
            current = files.read(path)
        except (OSError, ValueError):
            current = None
        if current is not None and current.draft.tree() == draft.tree():
            return
    files.save(draft, path, expected)


def ensure_program_file(
    codec: CodecPort, files: FilesPort, model: ExperimentDocument, path: Path
) -> None:
    """Atomically save the example program unless the file already has this content."""
    expected = _sha256(path)
    if expected is not None:
        try:
            saved = files.read(path).experiment
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, ExperimentDocument) and saved.to_tree() == model.to_tree():
            return
    doc = codec.from_model(model)
    if expected is not None:
        doc = replace(doc, disk_digest=expected)
    files.save(doc, path)
