#!/usr/bin/env python3
"""Build the release of ProtoBench on this OS (the work lives in ``buildtools/package.py``).

``python deploy.py`` builds the PyInstaller folder, packs it the way this OS expects,
runs ``--check-start`` and prints the post-deploy report. ``--no-package`` keeps only the
folder. An AppImage comes with the source bundle of its runtime (``package.runtime_sources``).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from buildtools import frozen_serial_smoke, package  # noqa: E402


def check_appimage(image: Path) -> str:
    """``--check-start`` of the AppImage. ``APPIMAGE_EXTRACT_AND_RUN=1`` unpacks it into
    ``TMPDIR`` and leaves it there (160 MiB), so the call gets a folder under ``build/`` that
    is removed afterwards, also when the check fails."""
    with package.appimage_scratch() as scratch:
        return package.check_start(
            [str(image)], {"APPIMAGE_EXTRACT_AND_RUN": "1", "TMPDIR": str(scratch)}
        )


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-package", action="store_true", help="do not pack the folder")
    args = parser.parse_args(argv)
    target = package.current_target()
    folder = package.pyinstaller(target)
    program = folder / package.exe_name()
    if sys.platform == "darwin":
        program = folder / f"{package.NAME}.app" / "Contents" / "MacOS" / package.NAME
    for note in package.check_build(folder):
        print(note)
    print(package.check_start([str(program)]))
    for evidence in frozen_serial_smoke.run([str(program)]):
        print(evidence.render())
    packages: list[Path] = []
    if not args.no_package:
        if sys.platform.startswith("linux"):
            image = package.appimage(folder, target)
            # The runtime inside the AppImage contains LGPL libfuse: its sources go with it.
            packages.append(package.runtime_sources(target))
            print(check_appimage(image))
            packages.append(image)
        else:
            packages.append(package.zip_folder(folder))
    package.report(folder, packages)
    return 0


if __name__ == "__main__":
    sys.exit(main())
