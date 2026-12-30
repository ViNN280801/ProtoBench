"""Collect complete module and aggregate licence notices from a source checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from buildtools.licence_sources import NoticeBook, notice_book
from protobench.application.licence_modules import MODULE_IDS, LicenceExtra, ModuleLicences
from protobench.application.licences import Component, LicencesError


def _ids(components: tuple[Component, ...]) -> list[str]:
    return [c.id for c in components]


def _features(features: tuple[LicenceExtra, ...]) -> dict[str, object]:
    return {
        f.name: {
            "marker": f.marker,
            "direct": _ids(f.direct),
            "transitive": _ids(f.transitive),
            "components": _ids(f.components),
        }
        for f in features
    }


def _membership(m: ModuleLicences) -> dict[str, object]:
    return {
        "id": m.id,
        "component": m.component.id,
        "required": _ids(m.required),
        "direct": _ids(m.direct),
        "transitive": _ids(m.transitive),
        "extras": _features(m.extras),
        "conditional": _features(m.conditional),
        "platform_and_builder": _ids(m.bundled),
    }


def _manifest(book: NoticeBook, module: ModuleLicences | None) -> tuple[str, list[str]]:
    components = module.components if module else book.components
    modules = (module,) if module else book.modules
    names = sorted({name for c in components for name in (c.text, *c.extra_texts)})
    records: list[dict[str, object]] = []
    for c in components:
        row = asdict(c)
        if c.version == "build":
            row["version"] = book.version
        records.append(row)
    manifest = {
        "scope": "source catalogue",
        "usage": (
            "Required records include the module itself. Extras apply only when enabled. "
            "Check conditional markers on the target platform. Platform and builder records "
            "cover multiple build variants. Verify the actual payload separately."
        ),
        "modules": [_membership(m) for m in modules],
        "components": records,
        "texts": {name: hashlib.sha256(book.texts[name]).hexdigest() for name in names},
    }
    return json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n", names


def _selected(book: NoticeBook, name: str) -> ModuleLicences:
    for module in book.modules:
        if module.id == name:
            return module
    raise LicencesError(f"unknown module {name}")


def export(book: NoticeBook, output: Path, module: str | None = None) -> None:
    """Publish only complete, self-contained folders. Never merge into a previous collection."""
    selections = (_selected(book, module),) if module is not None else (None, *book.modules)
    if os.path.lexists(output):
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        staging = Path(tmp) / "collection"
        for selected in selections:
            folder = staging / (selected.id if selected else "all")
            texts = folder / "texts"
            texts.mkdir(parents=True)
            content, names = _manifest(book, selected)
            for name in names:
                (texts / name).write_bytes(book.texts[name])
            (folder / "manifest.json").write_text(content, encoding="utf-8", newline="\n")
        staging.rename(output)


def collect(root: Path, output: Path, module: str | None = None) -> None:
    export(notice_book(root), output, module)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--collect",
        type=Path,
        metavar="DIR",
        help="Create a new directory with aggregate and per-module manifests and notice texts.",
    )
    parser.add_argument(
        "--module",
        choices=MODULE_IDS,
        help="Select one module. Without --collect print its source manifest.",
    )


def report(book: NoticeBook, output: Path | None, module: str | None) -> None:
    if output is not None:
        export(book, output, module)
        print(f"Collected licence notices in {output}")
    else:
        selected = _selected(book, module) if module is not None else None
        print(_manifest(book, selected)[0], end="")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect source licences offline, including separately identified extras.",
        epilog=(
            "From the repository root, run python -m buildtools.licence_collection "
            "--collect build/notices. Add --module engine to collect only Engine."
        ),
    )
    add_arguments(parser)
    args = parser.parse_args()
    try:
        report(notice_book(), args.collect, args.module)
    except (OSError, LicencesError) as exc:
        print(f"Cannot collect licence notices: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
