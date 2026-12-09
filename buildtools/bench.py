"""Start-time benchmark with a history per computer (product spec 14.3).

Each round runs a reference process (Python starting and importing QtWidgets) and the
program with ``--check-start``; the program's own time to the first paint and the wall time
over the reference are recorded. A regression is believed only when a repeated measurement
confirms it: the median over :data:`ROUNDS` must exceed the history median by
:data:`REGRESSION_FACTOR` twice in a row. History: ``build/bench/<host>.jsonl``.

Every record line names when (UTC), the Python version and the commit it was measured on.

Checksum throughput (MB/s of the table engine, the stdlib fast paths, two sums and byte
stuffing) is recorded beside it in ``build/bench/<host>-checksums.jsonl``; it has no
threshold yet.
"""

from __future__ import annotations

import json
import math
import platform
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path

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


def _timed(cmd: list[str]) -> tuple[float, str]:
    started = time.perf_counter()
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=True)
    return (time.perf_counter() - started) * 1000, done.stdout


def measure(rounds: int = ROUNDS) -> Sample:
    """Run ``rounds`` reference and program starts; return the medians."""
    paints: list[float] = []
    walls: list[float] = []
    refs: list[float] = []
    with tempfile.TemporaryDirectory(prefix="protobench-bench-") as scratch:
        settings = str(Path(scratch) / "bench.ini")
        for _ in range(rounds):
            ref_ms, _out = _timed([sys.executable, "-c", REFERENCE])
            wall_ms, out = _timed(
                [sys.executable, "-m", "protobench", "--check-start", "--settings-file", settings]
            )
            match = _PAINT_RE.search(out)
            if match is None:
                raise RuntimeError(f"no CHECK-START line in: {out!r}")
            refs.append(ref_ms)
            walls.append(wall_ms)
            paints.append(float(match.group(1)))
    return Sample(
        utc_now(),
        statistics.median(paints),
        statistics.median(walls),
        statistics.median(refs),
    )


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
    from protobench.domain.checksums import Rejected, algorithm
    from protobench.domain.frame.escape import HDLC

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


def main() -> int:
    """``python -m buildtools.bench``."""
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


if __name__ == "__main__":
    sys.exit(main())
