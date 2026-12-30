"""Compatibility imports for :mod:`protobench_transports.ethernet_settings`."""

from protobench_transports.devices import (
    DeviceInfo as DeviceInfo,
    normalise_mac as normalise_mac,
)
from protobench_transports.ethernet_settings import (
    EthernetSettings as EthernetSettings,
    LIMITS as LIMITS,
    MAX_FRAME as MAX_FRAME,
    TEXT as TEXT,
    decode_frame as decode_frame,
    encode_frame as encode_frame,
    interface_error as interface_error,
    unicast as unicast,
)
