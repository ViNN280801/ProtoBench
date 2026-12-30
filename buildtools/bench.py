"""Paired base/current and legacy history startup benchmarks (product spec 14.3).

Each round runs a Qt import reference and the program with ``--check-start``. Paired mode warms
and alternates an offline archived base with the current tree, gating first-paint and
reference-adjusted wall-time ratios above :data:`REGRESSION_FACTOR` after a confirming repeat.
History is appended as telemetry and never decides the paired verdict. With no arguments the
legacy single-current history gate remains unchanged. Paired mode also checks channel
capacity and GUI batch time against absolute limits in the current tree.

Every record line names when (UTC), the Python version and the commit it was measured on.
Checksum throughput (MB/s of the table engine, the stdlib fast paths, two sums and byte
stuffing) is recorded beside it in ``build/bench/<host>-checksums.jsonl``; it has no
threshold yet.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import platform
import random
import re
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path

from buildtools import bench_workspace
from buildtools.workspace import source_roots, with_sources

ROOT = Path(__file__).resolve().parent.parent
HISTORY_DIR = ROOT / "build" / "bench"
ROUNDS = 5
REGRESSION_FACTOR = 1.5
HISTORY_WINDOW = 20
_PAINT_RE = re.compile(r"CHECK-START OK first_paint_ms=([0-9.]+)")
REFERENCE = "import PySide6.QtWidgets"


@dataclass(frozen=True)
class Sample:
    """One benchmark result (medians of a series of rounds)."""

    when: str
    first_paint_ms: float
    wall_ms: float
    reference_ms: float

    @property
    def over_reference_ms(self) -> float:
        """Program wall time minus the reference wall time."""
        return self.wall_ms - self.reference_ms


@dataclass(frozen=True)
class PairedSample:
    """Base and current medians of one paired attempt."""

    base: Sample
    current: Sample
    base_commit: str
    current_commit: str
    control: bool
    attempt: int

    @property
    def first_paint_ratio(self) -> float | None:
        if self.base.first_paint_ms <= 0:
            return None
        return self.current.first_paint_ms / self.base.first_paint_ms

    @property
    def over_reference_ratio(self) -> float | None:
        if self.base.over_reference_ms <= 0:
            return None
        return self.current.over_reference_ms / self.base.over_reference_ms


class BaseUnavailable(RuntimeError):
    """The requested paired base cannot be prepared locally."""


def utc_now() -> str:
    """The time of a record line, in UTC."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def commit() -> str:
    """The short hash of the checked-out commit; empty when git fails."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip()


def provenance() -> dict[str, str]:
    """What a record line holds besides its numbers: the Python version and the commit."""
    return {"python": platform.python_version(), "commit": commit()}


def _revision(rev: str, *, required: bool = True) -> str:
    try:
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except OSError as exc:
        raise BaseUnavailable(f"{rev} is not available as a local commit") from exc
    if done.returncode:
        if required:
            raise BaseUnavailable(f"{rev} is not available as a local commit")
        return ""
    return done.stdout.strip()


def resolve_base_revision(revision: str | None = None) -> str:
    """Resolve the explicit or automatic paired base without any network operation."""
    if revision is not None:
        return _revision(revision)
    branch = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    ).stdout.strip()
    if branch == "master":
        return _revision("HEAD^")
    upstream = "origin/master" if _revision("origin/master", required=False) else "master"
    if not _revision(upstream, required=False):
        raise BaseUnavailable(f"{upstream} is not available as a local commit")
    done = subprocess.run(
        ["git", "merge-base", "HEAD", upstream],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if done.returncode or not done.stdout.strip():
        raise BaseUnavailable(f"no merge base between HEAD and {upstream}")
    return done.stdout.strip()


@contextmanager
def materialize_base(sha: str) -> Generator[Path]:
    """Extract one base commit under ignored benchmark scratch, without changing the worktree."""
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="protobench-bench-base-", dir=HISTORY_DIR) as scratch:
        try:
            done = subprocess.run(
                ["git", "archive", "--format=tar.gz", sha],
                cwd=ROOT,
                capture_output=True,
                timeout=120,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BaseUnavailable(f"cannot archive base {sha} locally") from exc
        with tarfile.open(fileobj=io.BytesIO(done.stdout), mode="r:gz") as archive:
            for member in archive.getmembers():
                path = Path(member.name)
                if path.is_absolute() or ".." in path.parts:
                    raise BaseUnavailable("base archive contains an unsafe path")
            archive.extractall(scratch, filter="data")
        base = Path(scratch)
        if not (base / "src" / "protobench" / "__init__.py").is_file():
            raise BaseUnavailable("base archive has no protobench package")
        try:
            same_lock = bench_workspace.compatible(base, ROOT)
        except OSError as exc:
            raise BaseUnavailable("cannot compare dependency lock files") from exc
        if not same_lock:
            raise BaseUnavailable("dependency lock differs from the current tree")
        yield base


def _timed(cmd: list[str], root: Path = ROOT) -> tuple[float, str]:
    # Isolated mode drops the working directory and inherited PYTHONPATH. Even
    # installed editable libraries must be unavailable to pre-split archives.
    paths = list(map(str, bench_workspace.revision_sources(root)))
    code = f"import sys\nsys.path[:0] = {paths!r}\n"
    if len(paths) == 1:
        code += "sys.modules.update(protobench_core=None, protobench_frames=None)\n"
    elif len(paths) != 3:
        raise BaseUnavailable("incomplete source tree")
    executable, mode, target, *args = cmd
    if mode == "-m":
        code += f"import runpy\nrunpy.run_module({target!r}, run_name='__main__', alter_sys=True)"
    elif mode == "-c":
        code += target
    else:
        raise ValueError(f"unknown benchmark mode {mode!r}")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(paths))
    started = time.perf_counter()
    done = subprocess.run(
        [executable, "-I", "-c", code, *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return (time.perf_counter() - started) * 1000, done.stdout


def _measure_once(root: Path, settings: str) -> Sample:
    """Measure one Qt reference followed by one application start."""
    ref_ms, _out = _timed([sys.executable, "-c", REFERENCE], root)
    wall_ms, out = _timed(
        [sys.executable, "-m", "protobench", "--check-start", "--settings-file", settings],
        root,
    )
    match = _PAINT_RE.search(out)
    if match is None:
        raise RuntimeError(f"no CHECK-START line in: {out!r}")
    return Sample(utc_now(), float(match.group(1)), wall_ms, ref_ms)


def _median_samples(samples: list[Sample]) -> Sample:
    return Sample(
        utc_now(),
        statistics.median(sample.first_paint_ms for sample in samples),
        statistics.median(sample.wall_ms for sample in samples),
        statistics.median(sample.reference_ms for sample in samples),
    )


def measure(rounds: int = ROUNDS, root: Path = ROOT) -> Sample:
    """Run ``rounds`` reference and program starts; return the medians."""
    with tempfile.TemporaryDirectory(prefix="protobench-bench-") as scratch:
        settings = str(Path(scratch) / "bench.ini")
        samples = [_measure_once(root, settings) for _ in range(rounds)]
    return _median_samples(samples)


def measure_paired(
    base_root: Path, current_root: Path = ROOT, rounds: int = ROUNDS
) -> tuple[Sample, Sample]:
    """Warm and alternate base/current starts, returning their medians separately."""
    base_samples: list[Sample] = []
    current_samples: list[Sample] = []
    with (
        tempfile.TemporaryDirectory(prefix="protobench-bench-base-") as base_scratch,
        tempfile.TemporaryDirectory(prefix="protobench-bench-current-") as current_scratch,
    ):
        base_settings = str(Path(base_scratch) / "base.ini")
        current_settings = str(Path(current_scratch) / "current.ini")
        _measure_once(base_root, base_settings)
        _measure_once(current_root, current_settings)
        for index in range(rounds):
            variants = [
                (base_root, base_settings, base_samples),
                (current_root, current_settings, current_samples),
            ]
            if index % 2:
                variants.reverse()
            for root, settings, samples in variants:
                samples.append(_measure_once(root, settings))
    return _median_samples(base_samples), _median_samples(current_samples)


def history_file(host: str | None = None) -> Path:
    """History of this computer."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", host or platform.node() or "unknown")
    return HISTORY_DIR / f"{name}.jsonl"


def load_history(path: Path) -> list[Sample]:
    """Samples recorded before (broken lines are skipped)."""
    if not path.exists():
        return []
    out: list[Sample] = []
    for line in path.read_text("utf-8").splitlines():
        try:
            data = json.loads(line)
            # Lines of an older format may lack the wall and reference times: they stay in
            # the first-paint history and are left out of the over-reference one.
            out.append(
                Sample(
                    str(data["when"]),
                    float(data["first_paint_ms"]),
                    float(data.get("wall_ms", math.nan)),
                    float(data.get("reference_ms", math.nan)),
                )
            )
        except (ValueError, KeyError, TypeError):
            continue
    return out[-HISTORY_WINDOW:]


def regressed_metrics(sample: Sample, history: list[Sample]) -> list[str]:
    """Names of the numbers of ``sample`` slower than their history median by the factor:
    ``first_paint_ms`` (the clock starts inside ``main``, after the imports) and
    ``over_reference_ms`` (the wall time over the reference, imports included). The second
    is left out while its median is not above zero (a wall time within the noise of the
    reference): a factor of nothing is nothing."""
    out: list[str] = []
    paints = [s.first_paint_ms for s in history]
    if paints and sample.first_paint_ms > statistics.median(paints) * REGRESSION_FACTOR:
        out.append("first_paint_ms")
    overs = [s.over_reference_ms for s in history if not math.isnan(s.over_reference_ms)]
    if overs and (base := statistics.median(overs)) > 0:
        if sample.over_reference_ms > base * REGRESSION_FACTOR:
            out.append("over_reference_ms")
    return out


def regressed(sample: Sample, history: list[Sample]) -> bool:
    """True when a number of ``sample`` is slower than the history median by the factor."""
    return bool(regressed_metrics(sample, history))


def describe(metric: str, sample: Sample, history: list[Sample]) -> str:
    """One line for a regressed number."""
    if metric == "first_paint_ms":
        base = statistics.median(s.first_paint_ms for s in history)
        return f"first paint {sample.first_paint_ms:.1f} ms vs history median {base:.1f} ms"
    base = statistics.median(
        s.over_reference_ms for s in history if not math.isnan(s.over_reference_ms)
    )
    return f"over reference {sample.over_reference_ms:.1f} ms vs history median {base:.1f} ms"


def regression(sample: Sample, history: list[Sample], remeasure: Callable[[], Sample]) -> list[str]:
    """Lines for the numbers that are slower than the history in ``sample`` and again in a
    repeated measurement (the repeat happens only after a first suspicion)."""
    first = regressed_metrics(sample, history)
    if not first:
        return []
    print(f"slower than the history ({', '.join(first)}); measuring again before a verdict")
    again = remeasure()
    print(f"repeat: {_summary(again)}")
    return [describe(m, again, history) for m in regressed_metrics(again, history) if m in first]


def _summary(sample: Sample) -> str:
    return (
        f"first paint {sample.first_paint_ms:.1f} ms, wall {sample.wall_ms:.1f} ms, "
        f"reference {sample.reference_ms:.1f} ms, over reference {sample.over_reference_ms:.1f} ms"
    )


def paired_attempt(
    base_root: Path,
    base_commit: str,
    current_commit: str,
    attempt: int,
    *,
    current_root: Path = ROOT,
    rounds: int = ROUNDS,
) -> PairedSample:
    """Run one complete paired attempt and retain its revision identity."""
    base, current = measure_paired(base_root, current_root, rounds)
    return PairedSample(
        base, current, base_commit, current_commit, base_commit == current_commit, attempt
    )


def paired_regressed_metrics(sample: PairedSample) -> list[str]:
    """Metrics where current exceeds base by more than the regression factor."""
    found: list[str] = []
    if sample.current.first_paint_ms > sample.base.first_paint_ms * REGRESSION_FACTOR:
        found.append("first_paint_ms")
    if (
        sample.base.over_reference_ms > 0
        and sample.current.over_reference_ms > sample.base.over_reference_ms * REGRESSION_FACTOR
    ):
        found.append("over_reference_ms")
    return found


def describe_paired(metric: str, sample: PairedSample) -> str:
    """One current/base comparison line for a gated metric."""
    if metric == "first_paint_ms":
        base = sample.base.first_paint_ms
        current = sample.current.first_paint_ms
        ratio = sample.first_paint_ratio
        name = "first paint"
    else:
        base = sample.base.over_reference_ms
        current = sample.current.over_reference_ms
        ratio = sample.over_reference_ratio
        name = "over reference"
    ratio_text = "not gated" if ratio is None else f"{ratio:.2f}x"
    if metric in paired_regressed_metrics(sample):
        ratio_text += " > 1.5x"
    return f"{name} current {current:.1f} ms vs base {base:.1f} ms ({ratio_text})"


def record_paired(sample: PairedSample, path: Path, regressed: list[str]) -> None:
    """Append compatible current fields and the complete paired result as telemetry."""
    data = {
        "when": sample.current.when,
        "python": platform.python_version(),
        "commit": sample.current_commit,
        **asdict(sample.current),
        "base_commit": sample.base_commit,
        "current_commit": sample.current_commit,
        "base": asdict(sample.base),
        "current": asdict(sample.current),
        "control": sample.control,
        "attempt": sample.attempt,
        "first_paint_ratio": sample.first_paint_ratio,
        "over_reference_ratio": sample.over_reference_ratio,
        "regressed_metrics": regressed,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(data) + "\n")


def paired_verdict(
    base_root: Path, base_commit: str, current_commit: str, path: Path | None = None
) -> int:
    """Gate one or two paired attempts; history is only an append-only telemetry sink."""
    target = path or history_file()
    previous: list[str] = []
    found: list[str] = []
    for attempt in (1, 2):
        sample = paired_attempt(base_root, base_commit, current_commit, attempt)
        found = paired_regressed_metrics(sample)
        record_paired(sample, target, found)
        print(
            f"base {sample.base_commit} current {sample.current_commit}: "
            f"{describe_paired('first_paint_ms', sample)}; "
            f"{describe_paired('over_reference_ms', sample)}"
        )
        if sample.control:
            print("PAIRED CONTROL: base equals current; measuring harness and environment only")
        if not found:
            break
        if attempt == 1:
            previous = found
            print(f"slower than base ({', '.join(found)}); measuring again before a verdict")
        else:
            found = [metric for metric in previous if metric in found]
    if found:
        print("REGRESSION: " + "; ".join(describe_paired(metric, sample) for metric in found))
        return 1
    print(f"history: {target} (paired telemetry)")
    return 0


def paired_main(revision: str | None = None) -> int:
    """Resolve and archive a base, then run the paired gate on the current tree."""
    try:
        base_commit = resolve_base_revision(revision)
        current_commit = _revision("HEAD")
        with materialize_base(base_commit) as base_root:
            rates = measure_checksums()
            print("checksums MB/s: " + ", ".join(f"{k} {v}" for k, v in rates.items()))
            print(f"checksum history: {record_checksums(rates)}")
            startup = paired_verdict(base_root, base_commit, current_commit)
        path = history_file()
        channels = channel_verdict(path.with_name(path.stem + "-channels.jsonl"), measure_channels)
        return startup or channels
    except BaseUnavailable as exc:
        print(f"BASE UNAVAILABLE: {exc}")
        return 1


def measure_channels() -> dict[str, float]:
    """Isolate Qt state, GIL policy and worker threads in a bounded current-tree process."""
    done = subprocess.run(
        [sys.executable, "-m", "buildtools.channel_bench"],
        cwd=ROOT,
        env=with_sources(ROOT, os.environ),
        stdout=subprocess.PIPE,
        text=True,
        timeout=150,
        check=True,
    )
    return {name: float(value) for name, value in json.loads(done.stdout).items()}


def channel_verdict(path: Path, measure_once: Callable[[], dict[str, float]]) -> int:
    """Require the same limit to be missed twice. History never changes the limits."""
    floors = {"mb_s": 1.0, "frames_s": 1000.0}
    ceilings = {"batch_p99_ms": 33.33, "busy_wake_p99_ms": 10.0, "busy_signal_p99_ms": 20.0}
    previous: list[str] = []
    for attempt in (1, 2):
        sample = measure_once()
        if (
            sample.get("switch_ms") != 1.0
            or not (floors.keys() | ceilings.keys()) <= sample.keys()
            or any(not math.isfinite(value) or value < 0 for value in sample.values())
        ):
            raise ValueError("invalid channel benchmark")
        found = [key for key, low in floors.items() if sample[key] < low]
        found.extend(key for key, high in ceilings.items() if sample[key] > high)
        data = {
            "when": utc_now(),
            **provenance(),
            "platform": sys.platform,
            "attempt": attempt,
            "regressed_metrics": found,
            **sample,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(data, allow_nan=False) + "\n")
        print("channels: " + ", ".join(f"{k} {v:.3f}" for k, v in sample.items()))
        print(f"channel history: {path}")
        if not found:
            return 0
        if attempt == 1:
            print(f"channel limits exceeded ({', '.join(found)}), measuring again")
            previous = found
    confirmed = [key for key in previous if key in found]
    if confirmed:
        print("REGRESSION: " + ", ".join(confirmed))
        return 1
    return 0


CHECKSUM_CASES = (
    "CRC-8/SMBUS",
    "CRC-16/MODBUS",
    "CRC-32/BZIP2",
    "CRC-64/XZ",
    "CRC-16/XMODEM",
    "CRC-32/ISO-HDLC",
    "SUM8",
    "FLETCHER-16",
)
"""Table engine (normal and reflected, 8 to 64 bits), fast paths, sums."""


def measure_checksums(size: int = 1 << 20) -> dict[str, float]:
    """MB/s (10^6 bytes per second) of each case over ``size`` pseudo-random bytes, best of
    three runs; ``escape/HDLC`` is the byte stuffing of the same bytes."""
    paths = list(map(str, source_roots(ROOT)))
    sys.path[:0] = paths
    try:
        from protobench_frames.checksums import Rejected, algorithm
        from protobench_frames.frame.escape import HDLC
    finally:
        del sys.path[: len(paths)]

    data = random.Random(1).randbytes(size)
    jobs: dict[str, Callable[[], object]] = {}
    for name in CHECKSUM_CASES:
        found = algorithm(name)
        assert not isinstance(found, Rejected), name
        jobs[name] = partial(found.compute, data)
    jobs["escape/HDLC"] = partial(HDLC.apply, data)
    out: dict[str, float] = {}
    for name, job in jobs.items():
        best = math.inf
        for _ in range(3):
            started = time.perf_counter()
            job()
            best = min(best, time.perf_counter() - started)
        out[name] = round(size / max(best, 1e-9) / 1e6, 2)
    return out


def record_checksums(rates: dict[str, float], host: str | None = None) -> Path:
    """Append ``rates`` to this computer's checksum history; return the file."""
    path = history_file(host).with_name(history_file(host).stem + "-checksums.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"when": utc_now(), **provenance(), **rates}) + "\n")
    return path


def record_sample(sample: Sample, path: Path) -> None:
    """Append ``sample`` to the start-time history ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({**asdict(sample), **provenance()}) + "\n")


def legacy_main() -> int:
    """The original single-current benchmark and its history gate."""
    rates = measure_checksums()
    print("checksums MB/s: " + ", ".join(f"{k} {v}" for k, v in rates.items()))
    print(f"checksum history: {record_checksums(rates)}")
    path = history_file()
    history = load_history(path)
    sample = measure()
    print(_summary(sample))
    found = regression(sample, history, measure)
    if found:
        print("REGRESSION: " + "; ".join(found))
        return 1
    record_sample(sample, path)
    print(f"history: {path} ({len(history) + 1} samples)")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Keep the no-argument CLI legacy; opt into paired mode explicitly."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paired", action="store_true", help="compare base and current directly")
    parser.add_argument("--base", help="base revision for the paired benchmark")
    args = parser.parse_args(argv)
    if args.paired or args.base is not None:
        return paired_main(args.base)
    return legacy_main()


if __name__ == "__main__":
    sys.exit(main())
