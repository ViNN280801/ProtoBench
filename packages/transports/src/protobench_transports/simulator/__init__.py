"""Scripted devices and deterministic virtual time."""

from protobench_transports.simulator.behaviors import (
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
from protobench_transports.simulator.device import (
    Device,
    Echo,
    Faults,
    Link,
    Outage,
    Perfect,
    Register,
)
from protobench_transports.simulator.scheduler import Scheduler

__all__ = [
    "CableUnplugged",
    "CorruptedCrc",
    "Device",
    "Disconnecting",
    "Echo",
    "Faults",
    "Fragmented",
    "FrozenDevice",
    "Intermittent",
    "Link",
    "Outage",
    "PartialThenFrozen",
    "Perfect",
    "Register",
    "Scheduler",
    "Silent",
    "SlowTrickle",
    "WorksThenDisconnects",
    "ZeroRead",
]
