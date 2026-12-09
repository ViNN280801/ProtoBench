"""The mutation stage: mutmut on the paths of ``[tool.mutmut]`` in ``pyproject.toml``.

Runs ``mutmut run``, exports its statistics and prints the score (killed / tested mutants);
fails below ``--min-score`` (percent).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATS = ROOT / "mutants" / "mutmut-cicd-stats.json"


def score(stats: dict[str, int]) -> tuple[float, int, int]:
    """Score in percent, killed and tested mutants (timeouts count as killed)."""
    killed = stats.get("killed", 0) + stats.get("timeout", 0)
    tested = killed + stats.get("survived", 0) + stats.get("suspicious", 0)
    return (100.0 * killed / tested if tested else 100.0), killed, tested


def main(argv: list[str] | None = None) -> int:
    """``python -m buildtools.mutation [--min-score P]``."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--min-score", type=float, default=60.0)
    args = parser.parse_args(argv)
    mutmut = Path(sys.executable).with_name("mutmut")
    command = str(mutmut) if mutmut.exists() else (shutil.which("mutmut") or "mutmut")
    run = subprocess.run([command, "run"], cwd=ROOT, check=False)
    if run.returncode not in (0, 1):
        print(f"mutmut run failed with exit status {run.returncode}")
        return 1
    if subprocess.run([command, "export-cicd-stats"], cwd=ROOT, check=False).returncode != 0:
        return 1
    stats = {
        k: int(v) for k, v in json.loads(STATS.read_text("utf-8")).items() if isinstance(v, int)
    }
    percent, killed, tested = score(stats)
    if tested == 0 and stats.get("total", 0) > 0:
        print(f"no mutant was tested (the clean test run failed?); stats {stats}")
        return 1
    print(f"mutation score {percent:.1f} % ({killed} of {tested} mutants killed); stats {stats}")
    if percent < args.min_score:
        print(f"below the minimum {args.min_score} %")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
