"""Decode an inert device. The caller supplies the protocol at bind time."""

from dataclasses import dataclass
from functools import partial

from protobench.domain.devices import ChannelKind
from protobench.domain.formats.descriptors import DEVICE_KIND, RECORDS, Tree
from protobench.domain.formats.document import Node, fail
from protobench.domain.simulator import Faults, Scheduler
from protobench.domain.simulator.binding import compile_device, link_faults
from protobench.domain.simulator.protocol import ProtocolDevice
from protobench.domain.simulator.scenario import validate_device
from protobench.infrastructure.formats import Document, TreeCodec
from protobench.infrastructure.formats.readers import Budget
from protobench.infrastructure.receive_regex import compile_pattern
from protobench.infrastructure.transports.loopback import LoopbackBackend


@dataclass(frozen=True, slots=True)
class Simulation:
    device: ProtocolDevice
    faults: Faults

    def loopback(self, scheduler: Scheduler) -> LoopbackBackend:
        return LoopbackBackend(self.device, scheduler, self.faults)


class DeviceCodec(TreeCodec):
    kind = DEVICE_KIND
    shape = "Device"

    def _project(self, root: Node, tree: Tree, budget: Budget) -> None:
        validate_device(root.tree(known_only=True))

    def bind(self, document: Document, protocol: Document, channel: ChannelKind) -> Simulation:
        budget = Budget.start()
        if document.root.descriptor != RECORDS[self.shape]:
            fail("format")
        tree = document.root.tree(known_only=True)
        snapshot = protocol.protocol
        metadata = protocol.root.tree(known_only=True)
        if tree["protocol"] != metadata["protocol"]["id"]:
            fail("protocol", "frame.error.reference")
        if "digest" in tree and tree["digest"] != protocol.digest:
            fail("digest", "formats.conflict")
        device = compile_device(
            tree,
            snapshot,
            metadata,
            channel,
            partial(compile_pattern, load=self.load),
            budget.check_time,
        )
        return Simulation(device, link_faults(tree.get("link", {})))
