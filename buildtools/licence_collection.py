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
from protobench_ui.application.licence_modules import MODULE_IDS, LicenceExtra, ModuleLicences
from protobench_ui.application.licences import Component, LicencesError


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


_USAGE = (
    "Required records include the module itself. Extras apply only when enabled. "
    "Check conditional markers on the target platform. Platform and builder records "
    "cover multiple build variants. Verify the actual payload separately."
)


def _module_lines(module: ModuleLicences) -> list[str]:
    lines = [
        f"Module {module.id} - {module.component.name}",
        f"  Own licence - {module.component.id}",
    ]
    for title, records in (
        ("Direct dependencies and notices", module.direct),
        ("Transitive dependencies and notices", module.transitive),
        ("Platform and builder variants", module.bundled),
    ):
        if records:
            lines.append(f"  {title} - {', '.join(_ids(records))}")
    for kind, features in (("Optional", module.extras), ("Conditional", module.conditional)):
        for f in features:
            marker = f" ({f.marker})" if f.marker else ""
            lines.append(f"  {kind} [{f.name}]{marker} - {', '.join(_ids(f.components))}")
    return lines


def _overview(book: NoticeBook, module: ModuleLicences | None) -> str:
    lines = ["ProtoBench licence notices", "Source catalogue", "", _USAGE]
    for scope in (module,) if module else book.modules:
        lines.extend(["", *_module_lines(scope)])
    components = module.components if module else book.components
    lines.extend(["", f"Component records ({len(components)})"])
    for c in components:
        version = book.version if c.version == "build" else c.version
        lines.extend(
            [
                "",
                f"[{c.id}] {c.name} {version}",
                c.copyright,
                f"Licence - {c.licence}",
                f"Used for - {c.used}",
                f"Source - {c.source}",
                *(f"  texts/{name}" for name in (c.text, *c.extra_texts)),
            ]
        )
    return "\n".join(lines) + "\n"


def _manifest(
    book: NoticeBook, module: ModuleLicences | None, *, ascii_only: bool = False
) -> tuple[str, list[str]]:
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
        "usage": _USAGE,
        "modules": [_membership(m) for m in modules],
        "components": records,
        "texts": {name: hashlib.sha256(book.texts[name]).hexdigest() for name in names},
    }
    return json.dumps(manifest, indent=2, ensure_ascii=ascii_only, sort_keys=True) + "\n", names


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
            (folder / "NOTICES.txt").write_text(
                _overview(book, selected), encoding="utf-8", newline="\n"
            )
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
        print(_manifest(book, selected, ascii_only=True)[0], end="")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Collect source licences offline, including separately identified extras.",
        epilog=(
            "From the repository root, run python -m buildtools.licence_collection "
            "--collect build/notices. Add --module ui to collect only the UI and its dependencies."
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
