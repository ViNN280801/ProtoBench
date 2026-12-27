"""Named sets of ci.py flags, read from ``ci-presets.json`` at the repository root.

The format follows LumTemplateEditor2: ``{"default": NAME, "presets": {NAME: {"description":
..., "args": [...]}}}``. A preset stands for the flags it lists, as if they were typed. Only
the install and venv flags, builder selection and ``--allow-os-skip`` may accompany a preset. A run
without any other flag uses the default preset; ``--preset list`` prints the presets.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO, cast

LIST = "list"
EXTRA_FLAGS = frozenset(
    {"--skip-install", "--force-install", "--recreate-venv", "--no-venv", "--allow-os-skip"}
)
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


class PresetError(ValueError):
    """A broken presets file, an unknown preset, or flags that may not go with a preset."""


@dataclass(frozen=True)
class Preset:
    """One named set of flags."""

    name: str
    description: str
    args: tuple[str, ...]


@dataclass(frozen=True)
class PresetFile:
    """The parsed presets file."""

    path: Path
    default: str
    presets: dict[str, Preset]

    def get(self, name: str) -> Preset:
        """The preset ``name``; :class:`PresetError` when unknown."""
        preset = self.presets.get(name)
        if preset is None:
            known = ", ".join(self.presets)
            raise PresetError(f"unknown preset {name!r}; known: {known} (see --preset {LIST})")
        return preset


def load(path: Path) -> PresetFile:
    """Read and check the presets file."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PresetError(f"cannot read {path}: {exc}") from exc
    except ValueError as exc:
        raise PresetError(f"{path} is not valid JSON: {exc}") from exc
    top = cast("dict[str, object]", data) if isinstance(data, dict) else {}
    raw_presets = top.get("presets")
    if not isinstance(raw_presets, dict):
        raise PresetError(f'{path}: expected an object with "default" and "presets"')
    raw = cast("dict[object, object]", raw_presets)
    presets: dict[str, Preset] = {}
    for name, body in raw.items():
        presets[str(name)] = _preset(path, str(name), body)
    default = top.get("default")
    if not isinstance(default, str) or default not in presets:
        raise PresetError(f'{path}: "default" must name one of the presets')
    return PresetFile(path, default, presets)


def _preset(path: Path, name: str, body: object) -> Preset:
    where = f"{path}: preset {name!r}"
    if not _NAME_RE.match(name) or name == LIST:
        raise PresetError(f"{where}: a name is lowercase letters, digits and '-', and not {LIST!r}")
    if not isinstance(body, dict):
        raise PresetError(f"{where}: expected an object")
    description = body.get("description")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    args = body.get("args")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if not isinstance(description, str) or not description.strip():
        raise PresetError(f'{where}: "description" must be a non-empty string')
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):  # pyright: ignore[reportUnknownVariableType]
        raise PresetError(f'{where}: "args" must be a list of strings')
    items = tuple(str(a) for a in args)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    if "--preset" in items or any(a.startswith("--preset=") for a in items):
        raise PresetError(f"{where}: a preset cannot name another preset")
    return Preset(name, description.strip(), items)


def requested(argv: Sequence[str]) -> str | None:
    """The name given with ``--preset NAME`` or ``--preset=NAME``."""
    for index, arg in enumerate(argv):
        if arg == "--preset":
            if index + 1 >= len(argv):
                raise PresetError(f"--preset needs a name, or {LIST!r}")
            return argv[index + 1]
        if arg.startswith("--preset="):
            return arg.split("=", 1)[1]
    return None


def _without_preset(argv: Sequence[str]) -> list[str]:
    rest: list[str] = []
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg == "--preset":
            skip = True
        elif not arg.startswith("--preset="):
            rest.append(arg)
    return rest


def expand(argv: Sequence[str], presets: PresetFile) -> tuple[list[str], str | None]:
    """The plain flags ``argv`` stands for and the preset used.

    ``--preset NAME`` becomes that preset's flags; a run with only install and venv flags (or
    nothing) becomes the default preset; any other run is left as it is.
    """
    name = requested(argv)
    rest = _without_preset(argv)
    options = iter(rest)
    others: list[str] = []
    for arg in options:
        if arg == "--builder":
            if not next(options, "").strip():
                raise PresetError("--builder needs a name")
        elif not arg.startswith("--builder=") and arg not in EXTRA_FLAGS:
            others.append(arg)
    if name is None:
        if others:
            return list(argv), None
        name = presets.default
    elif name == LIST:
        raise PresetError(f"--preset {LIST} prints the presets; it runs nothing")
    preset = presets.get(name)
    if others:
        allowed = ", ".join(sorted(EXTRA_FLAGS | {"--builder"}))
        raise PresetError(
            f"preset {name!r} cannot be combined with {' '.join(others)};"
            f" only {allowed} may be added"
        )
    return [*preset.args, *rest], name


def render(presets: PresetFile, stream: TextIO) -> None:
    """Print every preset: name, description and the plain command."""
    stream.write(f"Presets ({presets.path.name}); run one with: python ci.py --preset NAME\n")
    for preset in presets.presets.values():
        mark = "  (default)" if preset.name == presets.default else ""
        stream.write(f"\n  {preset.name:<16} {preset.description}{mark}\n")
        stream.write(f"    python ci.py {' '.join(preset.args)}\n")
