"""Compatibility imports for :mod:`protobench_transports.simulator.behaviors`."""

from protobench_transports.simulator.device import (
    Device as Device,
    Outage as Outage,
    Perfect as Perfect,
    payload as payload,
)
from protobench_transports.simulator.scheduler import natural as natural
from protobench_transports.transport import Chunk as Chunk
from protobench_transports.simulator.behaviors import (
    CableUnplugged as CableUnplugged,
    CorruptedCrc as CorruptedCrc,
    Disconnecting as Disconnecting,
    Fragmented as Fragmented,
    FrozenDevice as FrozenDevice,
    Intermittent as Intermittent,
    PartialThenFrozen as PartialThenFrozen,
    Silent as Silent,
    SlowTrickle as SlowTrickle,
    WorksThenDisconnects as WorksThenDisconnects,
    ZeroRead as ZeroRead,
)
