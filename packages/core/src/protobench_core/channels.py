"""Protocol channel identifiers."""

from enum import StrEnum


class ChannelKind(StrEnum):
    """Connection types of the type drop-down (UX design section 07)."""

    SERIAL = "serial"
    TCP_CLIENT = "tcp_client"
    TCP_SERVER = "tcp_server"
    UDP = "udp"
    ETHERNET = "ethernet"
    USB = "usb"
    HID = "hid"
