"""Virtual devices and deterministic byte exchanges."""

from protobench.domain.simulator.behaviors import (
    CableUnplugged,
    CorruptedCrc,
    Disconnecting,
    Fragmented,
    FrozenDevice,
    Intermittent,
    PartialThenFrozen,
    Silent,
    SlowTrickle,
    WorksThenDisconnects,
    ZeroRead,
)
from protobench.domain.simulator.device import Device, Echo, Faults, Link, Perfect, Register
from protobench.domain.simulator.scheduler import Scheduler
from protobench.domain.simulator.streams import Flood, Garbage, Malicious, Oversized, Repeating

__all__ = [
    "CableUnplugged",
    "CorruptedCrc",
    "Device",
    "Disconnecting",
    "Echo",
    "Faults",
    "Flood",
    "Fragmented",
    "FrozenDevice",
    "Garbage",
    "Intermittent",
    "Link",
    "Malicious",
    "Oversized",
    "PartialThenFrozen",
    "Perfect",
    "Register",
    "Repeating",
    "Scheduler",
    "Silent",
    "SlowTrickle",
    "WorksThenDisconnects",
    "ZeroRead",
]
