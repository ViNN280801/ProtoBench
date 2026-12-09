"""Start-time benchmark with a history per computer (product spec 14.3).

Each round runs a reference process (Python starting and importing QtWidgets) and the
program with ``--check-start``; the program's own time to the first paint and the wall time
over the reference are recorded. A regression is believed only when a repeated measurement
confirms it: the median over :data:`ROUNDS` must exceed the history median by
:data:`REGRESSION_FACTOR` twice in a row. History: ``build/bench/<host>.jsonl``.
"""

from __future__ import annotations

import json
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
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
        time.strftime("%Y-%m-%dT%H:%M:%S"),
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
            out.append(
                Sample(
                    str(data["when"]),
                    float(data["first_paint_ms"]),
                    float(data["wall_ms"]),
                    float(data["reference_ms"]),
                )
            )
        except (ValueError, KeyError, TypeError):
            continue
    return out[-HISTORY_WINDOW:]


def regressed(sample: Sample, history: list[Sample]) -> bool:
    """True when ``sample`` is slower than the history median by the factor."""
    if not history:
        return False
    base = statistics.median(s.first_paint_ms for s in history)
    return sample.first_paint_ms > base * REGRESSION_FACTOR


def main() -> int:
    """``python -m buildtools.bench``."""
    path = history_file()
    history = load_history(path)
    sample = measure()
    print(
        f"first paint {sample.first_paint_ms:.1f} ms, wall {sample.wall_ms:.1f} ms, "
        f"reference {sample.reference_ms:.1f} ms, over reference {sample.over_reference_ms:.1f} ms"
    )
    if regressed(sample, history):
        print("slower than the history; measuring again before a verdict")
        sample = measure()
        print(f"repeat: first paint {sample.first_paint_ms:.1f} ms")
        if regressed(sample, history):
            base = statistics.median(s.first_paint_ms for s in history)
            print(
                f"REGRESSION: first paint {sample.first_paint_ms:.1f} ms"
                f" vs history median {base:.1f} ms"
            )
            return 1
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(asdict(sample)) + "\n")
    print(f"history: {path} ({len(history) + 1} samples)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
