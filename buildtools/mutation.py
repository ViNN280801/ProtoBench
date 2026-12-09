"""The mutation stage: mutmut on the paths of ``[tool.mutmut]`` in ``pyproject.toml``.

Runs ``mutmut run``, exports its statistics and prints the score (killed / all mutants);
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
MUTANTS = ROOT / "mutants"
STATS = MUTANTS / "mutmut-cicd-stats.json"


# The outcomes mutmut exports next to ``total``; together they must add up to ``total``.
OUTCOMES = (
    "killed",
    "survived",
    "no_tests",
    "skipped",
    "suspicious",
    "timeout",
    "check_was_interrupted_by_user",
    "segfault",
)


def score(stats: dict[str, int]) -> tuple[float, int, int]:
    """Score in percent, killed and all mutants (``total``). Timeouts count as killed; every
    other mutant counts against the score by being in ``total``; nothing generated scores 0."""
    killed = stats.get("killed", 0) + stats.get("timeout", 0)
    total = stats.get("total", 0)
    return (100.0 * killed / total if total else 0.0), killed, total


def verdict(stats: dict[str, int], min_score: float) -> tuple[int, str]:
    """Exit status and the line to print for the exported statistics. Fails when no mutant
    was generated, when the outcomes do not add up to ``total`` (some mutants have no result)
    or when the score is below ``min_score``."""
    percent, killed, total = score(stats)
    if total == 0:
        return 1, f"no mutant was generated; stats {stats}"
    counted = sum(stats.get(key, 0) for key in OUTCOMES)
    if counted != total:
        return 1, f"the outcomes add up to {counted}, not to {total} mutants; stats {stats}"
    text = f"mutation score {percent:.1f} % ({killed} of {total} mutants killed); stats {stats}"
    if percent < min_score:
        return 1, f"{text}\nbelow the minimum {min_score} %"
    return 0, text


def main(argv: list[str] | None = None) -> int:
    """``python -m buildtools.mutation [--min-score P]``."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--min-score", type=float, default=60.0)
    args = parser.parse_args(argv)
    mutmut = Path(sys.executable).with_name("mutmut")
    command = str(mutmut) if mutmut.exists() else (shutil.which("mutmut") or "mutmut")
    # mutmut copies a source file only when its copy is missing, so a copy left by an earlier
    # run can be stale; its old results would also be exported if this run failed.
    shutil.rmtree(MUTANTS, ignore_errors=True)
    run = subprocess.run([command, "run"], cwd=ROOT, check=False)
    if run.returncode != 0:
        print(f"mutmut run failed with exit status {run.returncode}")
        return 1
    if subprocess.run([command, "export-cicd-stats"], cwd=ROOT, check=False).returncode != 0:
        return 1
    if not STATS.exists():
        print("mutmut exported no statistics (no mutation data)")
        return 1
    stats = {
        k: int(v) for k, v in json.loads(STATS.read_text("utf-8")).items() if isinstance(v, int)
    }
    code, text = verdict(stats, args.min_score)
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
