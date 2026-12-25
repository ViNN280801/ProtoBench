"""Builders for A2 hostile/oversized experiment file tests (ATK-expfile-1, ATK-expfile-2)."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

from protobench.infrastructure.formats import ExperimentCodec
from protobench.infrastructure.formats.files import Files
from protobench.presentation.areas.programs import ProgramsArea
from protobench.presentation.context import UiContext

VALID_STEPS_FULL = 10_000
VALID_STEPS_COMMITTED = 2_000
HOSTILE_STEPS_FULL = 150_000
HOSTILE_STEPS_COMMITTED = 40_000


def make_experiment_tree(nsteps: int) -> dict[str, Any]:
    """Experiment JSON tree with n unique valid log steps and one bound role."""
    return {
        "format": "protobench.experiment",
        "format_version": 1,
        "app": {"version": "0.1.0.0"},
        "id": "exp_a2",
        "name": "A2 experiment",
        "roles": [{"id": "r1", "protocol": {"id": "p1", "file": "protocols/p.json"}}],
        "program": [
            {"id": f"s{i}", "kind": "log", "message": f"log message number {i}"}
            for i in range(nsteps)
        ],
    }


def write_experiment_json(path: Path, nsteps: int) -> Path:
    """Write deterministic experiment JSON to path and return path."""
    data = json.dumps(make_experiment_tree(nsteps), separators=(",", ":")).encode("utf-8")
    path.write_bytes(data)
    return path


def make_programs_area(ctx: UiContext) -> ProgramsArea:
    """Real ProgramsArea wired with production ExperimentCodec and Files."""
    codec = ExperimentCodec(importlib.import_module)
    files = Files(codec, "0.1.0.0")
    return ProgramsArea(ctx, codec=codec, files=files)
