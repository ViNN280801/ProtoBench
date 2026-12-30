"""Compatibility imports for :mod:`protobench_transports.loopback`."""

from protobench_transports.simulator.device import (
    Device as Device,
    Faults as Faults,
    Link as Link,
)
from protobench_transports.simulator.scheduler import (
    MAX_EVENTS as MAX_EVENTS,
    Scheduler as Scheduler,
)
from protobench_transports.transport import (
    Chunk as Chunk,
    ControlOp as ControlOp,
)
from protobench_transports.loopback import LoopbackBackend as LoopbackBackend
