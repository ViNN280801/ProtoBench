#!/usr/bin/env python3
"""ProtoBench CI: one entry for the local run and the (disabled) GitHub workflows.

``python ci.py`` runs the default preset of ``ci-presets.json`` (``gate``: every stage but
``mutation``); ``--preset NAME`` runs another, ``--preset list`` prints them. Stages:
env, format, lint, types, i18n, test, coverage, fuzz, mutation, security, bench, exe,
licences (CI spec section 3). It stops at the first failed stage; the last line is
``CI OK`` on success. A stage that cannot run on this OS (``OS_ONLY_STAGES``) is skipped
with its reason printed, and the summary names it again. Such a run did not check what was
asked: it ends with ``CI INCOMPLETE`` and the skipped stages, exit code 3. With
``--allow-os-skip`` it ends with ``CI OK`` (exit 0) and still names what was not checked.
An empty stage selection is an error (exit 2).

Without ``--no-venv`` the script creates ``venv312`` with uv (Python 3.12), installs the
project from ``uv.lock`` and runs itself again inside it; an install stamp (hash of
all project manifests, ``uv.lock`` and the extras) skips a repeated install.
With ``--no-venv`` it installs the libraries and the application in editable mode.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from buildtools import BUILDERS, DEFAULT_BUILDER, ci_presets, workspace  # noqa: E402
from buildtools.cli_help import show_option_help  # noqa: E402

VENV = ROOT / "venv312"
PRESETS_FILE = ROOT / "ci-presets.json"
STAGE_HELP = {
    "env": "dependency installation and environment checks",
    "format": "Ruff formatting checks",
    "lint": "Ruff lint and import layer checks",
    "types": "strict mypy and Pyright checks",
    "i18n": "translation dictionaries and UI string checks",
    "test": "unit, Qt and integration tests with branch coverage",
    "coverage": "per-layer coverage thresholds",
    "fuzz": "Hypothesis fuzz tests",
    "mutation": "mutation testing with mutmut",
    "security": "security regression tests",
    "bench": "paired startup benchmarks against the base revision",
    "exe": "client build, startup verification and packaging",
    "licences": "runtime dependency and licence checks",
}
STAGES = tuple(STAGE_HELP)
OPTION_EXAMPLES = {
    "--stages": "--stages list",
    "--preset": "--preset quick",
    "--builder": "--builder pyinstaller --stages exe",
    "--test-workers": "--test-workers 4 --stages test",
    "--fuzz-profile": "--fuzz-profile full --stages fuzz",
    "--fuzz-examples": "--fuzz-examples 500 --stages fuzz",
    "--fuzz-seconds": "--fuzz-seconds 1200 --stages fuzz",
    "--mutation-min-score": "--mutation-min-score 70 --stages mutation",
    "--skip-install": "--skip-install --stages lint",
    "--force-install": "--force-install --stages env",
    "--recreate-venv": "--recreate-venv --stages env",
    "--no-venv": "--no-venv --skip-install --stages format",
    "--allow-os-skip": "--allow-os-skip --stages test,mutation",
    **{f"--skip-{s}": f"--skip-{s}" for s in STAGES},
    "--skip-test": "--skip-test --skip-coverage",
    "--skip-mutation": "--skip-mutation --stages test,mutation",
}
LINT_PATHS = (
    "src",
    *(f"{member}/src" for member in workspace.MEMBERS),
    "packages/examples",
    "packages/tests",
    "packages/ui/examples",
    "packages/ui/tests",
    "tests",
    "buildtools",
    "ci.py",
    "deploy.py",
)
STAMP_NAME = "ci-install.sha256"
INSIDE_ENV = "PROTOBENCH_CI_INSIDE_VENV"
COVERAGE_JSON = ROOT / "build" / "coverage" / "coverage.json"
DEFAULT_FUZZ_EXAMPLES = {"quick": 200, "full": 2000}
DEFAULT_FUZZ_SECONDS = 900
MAX_WORKERS = 8
#: Stages that exist only on some OSes: stage -> (``sys.platform`` prefixes, why not here).
OS_ONLY_STAGES = {
    "mutation": (
        ("linux", "darwin"),
        "mutmut needs os.fork, which Windows lacks: run it on Linux or macOS (WSL works)",
    ),
}
INCOMPLETE_EXIT = 3
"""Exit code of a run that skipped a selected stage for the OS without ``--allow-os-skip``."""


def say(text: str) -> None:
    """Print and flush (output order in logs)."""
    print(text, flush=True)


def build_parser() -> argparse.ArgumentParser:
    """Command line for local checks and CI runners."""
    parser = argparse.ArgumentParser(
        prog="python ci.py",
        description=(
            "Run ProtoBench checks in stage order and stop at the first failure.\n"
            "The default gate includes the client build and excludes mutation testing.\n"
            "Use --help OPTION for a single option and its example."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples
  python ci.py --stages list
  python ci.py --preset list
  python ci.py --preset quick
  python ci.py --stages test,coverage --test-workers 4
  python ci.py --stages exe --builder pyinstaller
  python ci.py --help --fuzz-profile

Exit codes
  0  Checks passed or information printed
  1  Installation or stage failed
  2  Invalid arguments or empty selection
  3  A requested stage is unavailable on this OS""",
    )
    selection = parser.add_argument_group("Select checks")
    selection.add_argument(
        "--stages",
        metavar="LIST",
        help="Run comma-separated stages in canonical order. Use 'list' to show them and exit.",
    )
    selection.add_argument(
        "--preset",
        metavar="NAME",
        help=(
            "Use a preset from ci-presets.json (default gate). Use 'list' to show presets. "
            "Combine a preset only with environment flags, --builder or --allow-os-skip."
        ),
    )
    selection.add_argument(
        "--builder",
        choices=BUILDERS,
        default=DEFAULT_BUILDER,
        help="Build the client in the exe stage with this tool (default %(default)s). "
        "Use deploy.py for an extended build.",
    )
    selection.add_argument(
        "--allow-os-skip",
        action="store_true",
        help="Report unavailable stages and allow success instead of exit code 3.",
    )
    tests = parser.add_argument_group("Test and fuzz limits")
    tests.add_argument(
        "--test-workers",
        type=positive_int,
        metavar="N",
        help=f"Set the pytest worker count (default CPU count capped at {MAX_WORKERS}).",
    )
    tests.add_argument(
        "--fuzz-profile",
        choices=("quick", "full"),
        default="quick",
        help="Use repeatable inputs (quick, default) or randomized inputs (full).",
    )
    tests.add_argument(
        "--fuzz-examples",
        type=positive_int,
        metavar="N",
        help="Override examples per Hypothesis test "
        f"(quick {DEFAULT_FUZZ_EXAMPLES['quick']}, full {DEFAULT_FUZZ_EXAMPLES['full']}).",
    )
    tests.add_argument(
        "--fuzz-seconds",
        type=positive_int,
        default=DEFAULT_FUZZ_SECONDS,
        metavar="SECONDS",
        help="Stop the entire fuzz stage after this many seconds (default %(default)s).",
    )
    tests.add_argument(
        "--mutation-min-score",
        type=float,
        default=60.0,
        metavar="PERCENT",
        help="Require at least this percentage of mutants killed (default %(default)s).",
    )
    env = parser.add_argument_group("Python environment")
    env.add_argument(
        "--skip-install",
        action="store_true",
        help="Use installed dependencies even if the installation stamp is missing or stale.",
    )
    env.add_argument(
        "--force-install",
        action="store_true",
        help="Install dependencies even if the installation stamp matches.",
    )
    env.add_argument(
        "--recreate-venv",
        action="store_true",
        help="Delete and recreate venv312 with uv when launched from outside it.",
    )
    env.add_argument(
        "--no-venv",
        action="store_true",
        help="Use the current Python and install into it instead of creating venv312.",
    )
    skip = parser.add_argument_group("Exclude stages from the selection")
    for stage, description in STAGE_HELP.items():
        help_text = f"Skip {description}."
        if stage == "test":
            help_text += " Also use --skip-coverage to avoid running tests for coverage."
        skip.add_argument(f"--skip-{stage}", action="store_true", help=help_text)
    return parser


def list_stages() -> None:
    """List every stage in execution order, including unavailable ones."""
    say("Stages in execution order")
    for stage, description in STAGE_HELP.items():
        reason = unavailable_reason(stage)
        suffix = f" (unavailable on {sys.platform})" if reason else ""
        if stage == "coverage":
            suffix += " (runs test if needed)"
        say(f"  {stage:<10} {description}{suffix}")
    say("\nExample\npython ci.py --stages test,coverage")


def positive_int(text: str) -> int:
    """argparse type: an integer above zero."""
    value = int(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be above zero")
    return value


def select_stages(args: argparse.Namespace) -> list[str]:
    """Stages to run, in canonical order, without the skipped ones."""
    wanted = [s.strip() for s in str(args.stages or "").split(",") if s.strip()]
    unknown = [s for s in wanted if s not in STAGES]
    if unknown:
        raise SystemExit(f"unknown stages: {', '.join(unknown)}")
    return [s for s in STAGES if s in wanted and not getattr(args, f"skip_{s}")]


def unavailable_reason(stage: str, platform: str = sys.platform) -> str | None:
    """Why ``stage`` cannot run on ``platform``, or ``None`` when it can."""
    if stage not in OS_ONLY_STAGES:
        return None
    platforms, reason = OS_ONLY_STAGES[stage]
    return None if platform.startswith(platforms) else reason


def run(
    cmd: Sequence[str], env: dict[str, str] | None = None, timeout: float | None = None
) -> bool:
    """Run ``cmd`` in the repository root; True on exit status 0."""
    say("$ " + " ".join(cmd))
    try:
        done = subprocess.run(list(cmd), cwd=ROOT, env=env, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        say(f"timed out after {timeout} s")
        return False
    except FileNotFoundError as exc:
        say(f"cannot run: {exc}")
        return False
    return done.returncode == 0


def py(*args: str) -> list[str]:
    """Command running the current Python."""
    return [sys.executable, *args]


def console_script(name: str) -> str:
    """The console script ``name`` installed beside the running interpreter (``name.exe``
    in ``Scripts`` on Windows), else ``name`` for a lookup on ``PATH``."""
    return shutil.which(name, path=str(Path(sys.executable).parent)) or name


def workers(args: argparse.Namespace) -> int:
    """xdist workers: ``--test-workers`` or the CPU count capped at 8."""
    if args.test_workers:
        return int(args.test_workers)
    return max(1, min(MAX_WORKERS, os.cpu_count() or 1))


def qt_env() -> dict[str, str]:
    """Environment of test subprocesses: offscreen Qt on Linux (CI spec 1)."""
    env = dict(os.environ)
    if sys.platform.startswith("linux"):
        env.setdefault("QT_QPA_PLATFORM", "offscreen")
        env.setdefault("QT_IM_MODULE", "compose")
    return env


def extras_for(stages: Sequence[str]) -> str:
    """Extras the stages need; venv312 always gets both (``uv sync`` removes extras)."""
    return "dev,standalone" if "exe" in stages or inside() else "dev"


def install_stamp(extras: str) -> str:
    """Hash of what the install depends on."""
    digest = hashlib.sha256()
    manifests = [f"{member}/pyproject.toml" for member in workspace.MEMBERS]
    for name in ("pyproject.toml", "uv.lock", *manifests):
        digest.update(name.encode())
        path = ROOT / name
        digest.update(path.read_bytes() if path.exists() else b"")
    digest.update(extras.encode())
    digest.update(sys.version.encode())
    return digest.hexdigest()


def stamp_path() -> Path:
    """Where the stamp of the running interpreter's environment lives."""
    return Path(sys.prefix) / STAMP_NAME


# ----- stages ------------------------------------------------------------------------------
def stage_env(args: argparse.Namespace, stages: Sequence[str]) -> bool:
    """Install the project into the running Python when needed."""
    extras = extras_for(stages)
    stamp = install_stamp(extras)
    path = stamp_path()
    current = path.read_text("utf-8").strip() if path.exists() else ""
    if args.skip_install:
        say("install skipped (--skip-install)")
        return True
    if current == stamp and not args.force_install:
        say(f"install up to date ({extras})")
        return True
    # venv312 (entered by ci.py or run directly) is synced from the lock; another Python
    # (--no-venv, GitHub Actions) gets an editable pip install.
    if inside() and shutil.which("uv"):
        flags = [f"--extra={e}" for e in extras.split(",")]
        env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(VENV))
        ok = run(["uv", "sync", "--locked", *flags], env)
    else:
        # pip does not resolve the local sources declared in tool.uv.sources.
        libraries = [arg for member in workspace.MEMBERS for arg in ("-e", member)]
        ok = run(py("-m", "pip", "install", *libraries, "-e", f".[{extras}]"))
    if ok:
        path.write_text(stamp + "\n", "utf-8")
    return ok


def stage_format(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """ruff format --check."""
    return run(py("-m", "ruff", "format", "--check", *LINT_PATHS))


def stage_lint(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """ruff check and the import-linter layer contracts (A1)."""
    if not run(py("-m", "ruff", "check", *LINT_PATHS)):
        return False
    return run([console_script("lint-imports")], workspace.with_sources(ROOT, os.environ))


def stage_types(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """mypy strict and pyright strict."""
    if not run(py("-m", "mypy")):
        return False
    return run(py("-m", "pyright", "--pythonpath", sys.executable))


def stage_i18n(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """Dictionaries and the AST guard (quality gates section 2)."""
    return run(py("-m", "buildtools.i18n_check"))


def pytest_cmd(args: argparse.Namespace, *extra: str) -> list[str]:
    """pytest with xdist (CI spec 2)."""
    return py(
        "-m",
        "pytest",
        "-p",
        "no:cacheprovider",
        "-n",
        str(workers(args)),
        "--dist",
        "loadfile",
        *extra,
    )


def stage_test(args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """Unit, qt and integration tests with coverage data for the coverage stage."""
    COVERAGE_JSON.parent.mkdir(parents=True, exist_ok=True)
    COVERAGE_JSON.unlink(missing_ok=True)
    return run(
        pytest_cmd(
            args,
            "-m",
            "not fuzz and not security and not bench",
            "--cov=protobench",
            *(f"--cov={name}" for name in workspace.MODULES),
            "--cov-branch",
            f"--cov-report=json:{COVERAGE_JSON}",
            "--cov-report=term:skip-covered",
        ),
        qt_env(),
    )


def stage_coverage(args: argparse.Namespace, stages: Sequence[str]) -> bool:
    """Per-layer gate on the data of the test stage of this run. Without that stage in the
    run the tests run here: a report left by an earlier run (of other code) is never used."""
    tested_here = "test" in stages and stages.index("test") < stages.index("coverage")
    if not tested_here and not stage_test(args, stages):
        return False
    if not COVERAGE_JSON.exists():
        say(f"no coverage report at {COVERAGE_JSON}")
        return False
    return run(py("-m", "buildtools.coverage_gate", str(COVERAGE_JSON)))


def stage_fuzz(args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """hypothesis fuzz tests (quality gates 1.1): quick = fixed seed, full = random seeds."""
    env = qt_env()
    env["PROTOBENCH_FUZZ_PROFILE"] = args.fuzz_profile
    env["PROTOBENCH_FUZZ_EXAMPLES"] = str(
        args.fuzz_examples or DEFAULT_FUZZ_EXAMPLES[args.fuzz_profile]
    )
    return run(pytest_cmd(args, "-m", "fuzz", "tests/fuzz"), env, timeout=float(args.fuzz_seconds))


def stage_mutation(args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """mutmut ([tool.mutmut]); fails when mutmut fails or the score is below
    ``--mutation-min-score`` (60 % by the M0 decision). Needs ``os.fork``: Linux and macOS
    (``OS_ONLY_STAGES``)."""
    return run(
        py("-m", "buildtools.mutation", "--min-score", str(args.mutation_min_score)), qt_env()
    )


def stage_security(args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """Confirmed attacker findings (tests/security)."""
    return run(pytest_cmd(args, "-m", "security", "tests/security"), qt_env())


def stage_bench(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """Paired base/current startup benchmark; history is telemetry."""
    return run(py("-m", "buildtools.bench", "--paired"), qt_env())


def stage_exe(args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """Build and check the selected executable without falling back to another builder."""
    return run(py("deploy.py", "--builder", args.builder), qt_env())


def stage_licences(_args: argparse.Namespace, _stages: Sequence[str]) -> bool:
    """Every shipped package has a licences record."""
    return run(py("-m", "buildtools.licences_check"))


STAGE_FUNCS: dict[str, Callable[[argparse.Namespace, Sequence[str]], bool]] = {
    "env": stage_env,
    "format": stage_format,
    "lint": stage_lint,
    "types": stage_types,
    "i18n": stage_i18n,
    "test": stage_test,
    "coverage": stage_coverage,
    "fuzz": stage_fuzz,
    "mutation": stage_mutation,
    "security": stage_security,
    "bench": stage_bench,
    "exe": stage_exe,
    "licences": stage_licences,
}


def run_stages(
    args: argparse.Namespace, stages: Sequence[str], platform: str = sys.platform
) -> int:
    """Run ``stages`` in order; stop at the first failure. A stage this OS cannot run is
    skipped with its reason; the run then ends with ``CI INCOMPLETE`` (exit
    :data:`INCOMPLETE_EXIT`) unless ``--allow-os-skip`` accepts it."""
    total = time.perf_counter()
    skipped: list[str] = []
    for stage in stages:
        say(f"\n== stage {stage} ==")
        reason = unavailable_reason(stage, platform)
        if reason is not None:
            say(f"-- stage {stage} SKIPPED on {platform}: {reason}")
            skipped.append(stage)
            continue
        started = time.perf_counter()
        ok = STAGE_FUNCS[stage](args, stages)
        took = time.perf_counter() - started
        if not ok:
            say(f"-- stage {stage} FAILED ({took:.1f} s)")
            say(f"\nCI FAILED at stage {stage}")
            return 1
        say(f"-- stage {stage} OK ({took:.1f} s)")
    ran = [s for s in stages if s not in skipped]
    say(f"\nstages: {', '.join(ran) or 'none'} ({time.perf_counter() - total:.1f} s)")
    for stage in skipped:
        say(f"skipped on {platform}: {stage} ({unavailable_reason(stage, platform)})")
    if skipped and not args.allow_os_skip:
        say(
            f"CI INCOMPLETE: not checked on {platform}: {', '.join(skipped)}"
            " (--allow-os-skip accepts this)"
        )
        return INCOMPLETE_EXIT
    if skipped:
        say(f"not checked on {platform} (--allow-os-skip): {', '.join(skipped)}")
    say("CI OK")
    return 0


# ----- venv ----------------------------------------------------------------------------------
def venv_python(venv: Path = VENV) -> Path:
    """Interpreter of ``venv``."""
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def inside(venv: Path = VENV) -> bool:
    """True when the running interpreter belongs to ``venv``."""
    return Path(sys.prefix).resolve() == venv.resolve()


def enter_venv(argv: Sequence[str], args: argparse.Namespace) -> int | None:
    """Create ``venv312`` when needed and run ci.py again inside it.

    Return the child's exit code, or ``None`` when this process runs the stages.
    """
    if args.no_venv or inside():
        return None
    if args.recreate_venv and VENV.exists():
        shutil.rmtree(VENV)
    if not venv_python().exists():
        if shutil.which("uv") is None:
            say("uv is required to create venv312 (https://docs.astral.sh/uv/)")
            return 1
        # A managed 32-bit interpreter can outrank the system Python. Qt has no x86 wheel.
        request = "3.12"
        if sys.platform == "win32" and platform.machine().lower() in {"amd64", "x86_64"}:
            request = "cpython-3.12-windows-x86_64"
        if not run(["uv", "venv", "--python", request, str(VENV)]):
            return 1
    env = dict(os.environ, **{INSIDE_ENV: "1"})
    child = [a for a in argv if a != "--recreate-venv"]
    return subprocess.run(
        [str(venv_python()), str(ROOT / "ci.py"), *child], cwd=ROOT, env=env, check=False
    ).returncode


def expand_preset(arguments: list[str]) -> list[str] | None:
    """Plain flags of ``arguments`` (presets expanded); ``None`` after ``--preset list``."""
    presets = ci_presets.load(PRESETS_FILE)
    if ci_presets.requested(arguments) == ci_presets.LIST:
        ci_presets.render(presets, sys.stdout)
        return None
    flags, name = ci_presets.expand(arguments, presets)
    if name is not None:
        say(f"preset {name}: {' '.join(flags)}")
    return flags


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point."""
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if show_option_help(parser, raw, OPTION_EXAMPLES):
        return 0
    if "-h" in raw or "--help" in raw:
        parser.parse_args(raw)
    try:
        arguments = expand_preset(raw)
    except ci_presets.PresetError as exc:
        say(f"ci.py: {exc}")
        return 2
    if arguments is None:
        return 0
    args = parser.parse_args(arguments)
    if args.stages == "list":
        list_stages()
        return 0
    code = enter_venv(arguments, args)
    if code is not None:
        return code
    if not args.stages:
        default = ci_presets.load(PRESETS_FILE)
        flags = default.get(default.default).args
        args.stages = flags[flags.index("--stages") + 1] if "--stages" in flags else ""
    stages = select_stages(args)
    if not stages:
        say("CI FAILED: no stages selected (--stages and the --skip-* flags leave none)")
        return 2
    if "env" not in stages and not args.skip_env and not stage_env(args, stages):
        say("\nCI FAILED at the install")
        return 1
    return run_stages(args, stages)


if __name__ == "__main__":
    sys.exit(main())
