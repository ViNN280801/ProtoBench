#!/usr/bin/env python3
"""Build the release of ProtoBench on this OS (the work lives in ``buildtools/package.py``).

``python deploy.py`` builds the client with Nuitka, verifies the executable and creates a ZIP.
``--no-package`` keeps only the verified folder. ``--builder pyinstaller`` selects a folder
build with an AppImage and runtime sources on Linux or a ZIP on Windows.
``--edition extended --library-input PATH`` bundles a validated reference library into an
isolated ``-extended`` release folder (or ``--release-root PATH``).
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from buildtools import BUILDERS, DEFAULT_BUILDER, frozen_serial_smoke, package  # noqa: E402
from buildtools.cli_help import show_option_help  # noqa: E402
from buildtools.workspace import source_roots  # noqa: E402

EXTENDED_EXAMPLE = "--edition extended --library-input ../profiles/library"
OPTION_EXAMPLES = {
    "--edition": EXTENDED_EXAMPLE,
    "--library-input": EXTENDED_EXAMPLE,
    "--no-package": "--no-package",
    "--release-root": "--release-root build/extended " + EXTENDED_EXAMPLE,
    "--builder": "--builder pyinstaller",
}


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
    if sys.platform == "win32":
        from buildtools.windows_inventory import pyinstaller_zip_problems

        archive = folder.with_name(folder.name + ".zip")
        if not no_package or archive.exists() or archive.is_symlink():
            problems = pyinstaller_zip_problems(folder, archive)
            if problems:
                raise RuntimeError("\n".join(problems))
    package.report(folder, packages)
    return 0


def build_client(
    release_root: Path | None = None,
    *,
    no_package: bool = False,
    builder: str = DEFAULT_BUILDER,
) -> int:
    """Build the public client edition and refuse any bundled library manifests."""
    return build_edition(
        edition="client", release_root=release_root, no_package=no_package, builder=builder
    )


def build_edition(
    edition: str = "client",
    library_input: Path | None = None,
    release_root: Path | None = None,
    *,
    no_package: bool = False,
    builder: str = DEFAULT_BUILDER,
) -> int:
    """Build ``edition`` (``client`` default, or ``extended`` from ``library_input``).

    Extended builds validate the input and verify the bundled library before packaging.
    ``release_root`` redirects release outputs without mutating ``package.RELEASE``.
    Nuitka builds a single executable. PyInstaller requires explicit selection.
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
    parser = argparse.ArgumentParser(
        prog="python deploy.py",
        description=(
            "Build and verify ProtoBench for the current OS.\n"
            "Use --help OPTION for a single option and its example."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""Examples
  python deploy.py
  python deploy.py {EXTENDED_EXAMPLE}
  python deploy.py {EXTENDED_EXAMPLE} --no-package
  python deploy.py --builder pyinstaller --release-root build/client
  python deploy.py --help --library-input

Run from the project root with the standalone dependencies installed.
Replace ../profiles/library with the folder containing both manifests.""",
    )
    parser.add_argument(
        "--edition",
        choices=("client", "extended"),
        default="client",
        help="Build the client without profiles (default) or bundle a validated library "
        "in a separate extended release.",
    )
    parser.add_argument(
        "--library-input",
        type=Path,
        metavar="DIR",
        help="Required for extended only. Supply a flat directory containing manifest.json, "
        "programs_manifest.json and exactly the protocol and program files they declare.",
    )
    parser.add_argument(
        "--builder",
        choices=BUILDERS,
        default=DEFAULT_BUILDER,
        help="Nuitka produces a single executable and ZIP (default). PyInstaller produces "
        "an application folder and a ZIP on Windows or AppImage with runtime sources on Linux.",
    )
    parser.add_argument(
        "--release-root",
        type=Path,
        metavar="DIR",
        help="Write verified outputs under DIR. Defaults to build/release-nuitka for Nuitka "
        "or build/release for PyInstaller.",
    )
    parser.add_argument(
        "--no-package",
        action="store_true",
        help="Keep the verified executable or folder without creating a ZIP or AppImage.",
    )
    raw = list(sys.argv[1:] if argv is None else argv)
    if show_option_help(parser, raw, OPTION_EXAMPLES):
        return 0
    args = parser.parse_args(raw)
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
    sys.path[:0] = [str(path) for path in source_roots(ROOT)]
    sys.exit(main())
