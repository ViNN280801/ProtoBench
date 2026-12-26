"""Select a per-profile run directory and provide the long-format writer."""

from __future__ import annotations

import os
from pathlib import Path

from protobench.application.ports import Clock
from protobench.application.run_recording import RunCoordinator
from protobench.infrastructure.run_recording import RunRecording
from protobench.infrastructure.single_instance import canonical_settings_key


def _data_home() -> Path:
    windows = os.name == "nt"
    base = Path(os.environ.get("LOCALAPPDATA" if windows else "XDG_DATA_HOME", ""))
    if base.is_absolute():
        return base
    return Path.home() / ("AppData/Local" if windows else ".local/share")


def _open_writer(folder: Path, clock: Clock, t0_mono_ns: int) -> RunRecording:
    return RunRecording(folder, clock=clock, t0_mono_ns=t0_mono_ns)


def create_run_coordinator(settings_file: Path, *, data_root: Path | None = None) -> RunCoordinator:
    if data_root is None:
        data_root = _data_home() / "ProtoBench" / "runs" / canonical_settings_key(settings_file)
    return RunCoordinator(data_root, _open_writer)
