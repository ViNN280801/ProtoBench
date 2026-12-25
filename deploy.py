#!/usr/bin/env python3
"""Build the release of ProtoBench on this OS (the work lives in ``buildtools/package.py``).

``python deploy.py`` builds the client PyInstaller folder, packs it the way this OS expects,
runs ``--check-start`` and prints the post-deploy report. ``--no-package`` keeps only the
folder. An AppImage comes with the source bundle of its runtime (``package.runtime_sources``).
``--edition extended --library-input PATH`` bundles a validated reference library into an
isolated ``-extended`` release folder (or ``--release-root PATH``).
``--builder nuitka`` selects the optional Nuitka onefile builder instead (default PyInstaller
behavior is unchanged); its outputs live in ``build/nuitka`` and ``build/release-nuitka``.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from dataclasses import replace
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


def _check_and_pack(
    folder: Path,
    target: package.Target,
    *,
    no_package: bool,
    release_root: Path | None,
    work_root: Path | None = None,
) -> int:
    folder = folder.expanduser().resolve()
    program = folder / package.exe_name()
    if sys.platform == "darwin":
        program = folder / f"{package.NAME}.app" / "Contents" / "MacOS" / package.NAME
    for note in package.check_build(folder):
        print(note)
    print(package.check_start([str(program)]))
    for evidence in frozen_serial_smoke.run([str(program)]):
        print(evidence.render())
    packages: list[Path] = []
    if not no_package:
        if sys.platform.startswith("linux"):
            if release_root is None and work_root is None:
                image = package.appimage(folder, target)
            elif release_root is None:
                image = package.appimage(folder, target, work_root=work_root)
            else:
                image = package.appimage(
                    folder, target, release_root=release_root, work_root=work_root
                )
            # The runtime inside the AppImage contains LGPL libfuse: its sources go with it.
            if release_root is None:
                packages.append(package.runtime_sources(target))
            else:
                packages.append(package.runtime_sources(target, release_root=release_root))
            print(check_appimage(image))
            packages.append(image)
        else:
            packages.append(package.zip_folder(folder))
    package.report(folder, packages)
    return 0


def build_client(
    release_root: Path | None = None,
    *,
    no_package: bool = False,
) -> int:
    """Build the public client edition and refuse any bundled library manifests."""
    return build_edition(edition="client", release_root=release_root, no_package=no_package)


def build_edition(
    edition: str = "client",
    library_input: Path | None = None,
    release_root: Path | None = None,
    *,
    no_package: bool = False,
    builder: str = "pyinstaller",
) -> int:
    """Build ``edition`` (``client`` default, or ``extended`` from ``library_input``).

    Extended builds validate ``library_input`` before PyInstaller runs, stage a clean copy
    into a temporary directory, pass it via ``pyinstaller(..., extra_data=...)``, and verify
    the built bundle's library bytes and readers before any check or packaging step.
    ``release_root`` redirects release outputs without mutating ``package.RELEASE``.
    ``builder`` is ``pyinstaller`` (default, unchanged behavior) or ``nuitka`` (onefile).
    """
    release_root = Path(release_root).expanduser().resolve() if release_root is not None else None
    if builder == "nuitka":
        from buildtools import nuitka_build

        return nuitka_build.build_edition(
            edition=edition,
            library_input=library_input,
            release_root=release_root,
            no_package=no_package,
        )
    if builder != "pyinstaller":
        raise ValueError(f"unknown builder: {builder!r}")
    if edition == "client":
        if library_input is not None:
            raise ValueError("library_input is only allowed for the extended edition")
        target = package.current_target()
        if release_root is None:
            folder = package.pyinstaller(target)
        else:
            folder = package.pyinstaller(target, release_root=release_root)
        package.verify_built_library(folder, None, edition="client")
        return _check_and_pack(folder, target, no_package=no_package, release_root=release_root)
    if edition != "extended":
        raise ValueError(f"unknown edition: {edition!r}")
    if library_input is None:
        raise ValueError("--library-input is required for the extended edition")
    library_input = Path(library_input).expanduser().resolve()
    plan = package.validate_library_input(library_input)
    target = replace(package.current_target(), suffix="-extended")
    work_root = package.WORK.parent / "pyinstaller-extended"
    with tempfile.TemporaryDirectory(prefix="protobench-library-") as scratch:
        staged, dest = package.stage_library_input(plan, Path(scratch) / "library")
        folder = package.pyinstaller(
            target,
            extra_data=[(staged, dest)],
            release_root=release_root,
            work_root=work_root,
        )
        package.verify_built_library(folder, plan, edition="extended")
    return _check_and_pack(
        folder,
        target,
        no_package=no_package,
        release_root=release_root,
        work_root=work_root,
    )


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-package", action="store_true", help="do not pack the folder")
    parser.add_argument(
        "--edition", choices=("client", "extended"), default="client", help="build edition"
    )
    parser.add_argument(
        "--library-input",
        type=Path,
        default=None,
        help="validated flat library directory (required for --edition extended)",
    )
    parser.add_argument(
        "--release-root",
        type=Path,
        default=None,
        help="custom release output root instead of build/release",
    )
    parser.add_argument(
        "--builder",
        choices=("pyinstaller", "nuitka"),
        default="pyinstaller",
        help="release builder (default: pyinstaller; nuitka builds onefile)",
    )
    args = parser.parse_args(argv)
    try:
        return build_edition(
            edition=args.edition,
            library_input=args.library_input,
            release_root=args.release_root,
            no_package=args.no_package,
            builder=args.builder,
        )
    except (ValueError, RuntimeError) as exc:
        print(f"error: {' '.join(str(exc).split())}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
