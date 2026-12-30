"""A feature that may be unavailable on some operating systems.

Shared by the Serial and network capabilities: a disabled capability carries the
translation key of the reason shown next to its control.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Capability:
    """Whether a feature can be applied here; a disabled one names the reason key."""

    supported: bool
    reason_key: str = ""
