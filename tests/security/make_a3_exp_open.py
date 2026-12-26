"""Builder for A3 over-limit YAML experiment open GUI-blocking probe."""

from __future__ import annotations

from pathlib import Path


def write_over_limit_yaml(path: Path, steps: int = 24_000) -> Path:
    header = (
        "format: protobench.experiment\n"
        "format_version: 1\n"
        "app:\n"
        "  version: 0.1.0.0\n"
        "id: a3_yaml_prog\n"
        "name: A3 YAML step limit probe\n"
        "roles:\n"
        "- id: r\n"
        "  protocol:\n"
        "    id: pr\n"
        "  response_timeout_ms: 500\n"
        "series: []\n"
        "variables: []\n"
        "program:\n"
    )
    body = "".join(f"- id: w{i}\n  kind: wait\n  duration_ms: 1\n" for i in range(steps))
    path.write_text(header + body, encoding="utf-8")
    return path
