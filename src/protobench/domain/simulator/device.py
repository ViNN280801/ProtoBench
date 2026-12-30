"""Compatibility imports for :mod:`protobench_transports.simulator.device`."""

from protobench_transports.simulator.scheduler import natural as natural
from protobench_transports.transport import Chunk as Chunk
from protobench_transports.simulator.device import (
    Device as Device,
    Echo as Echo,
    Faults as Faults,
    Link as Link,
    MAX_FRAMES as MAX_FRAMES,
    MAX_IO as MAX_IO,
    Outage as Outage,
    Perfect as Perfect,
    Register as Register,
    payload as payload,
)
