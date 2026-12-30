# Using a transport adapter

The base `protobench-transports` wheel needs only `protobench-core`. Import
the adapter you need from its subpackage under `protobench_transports.backends`.
Constructing an adapter does not load a hardware driver.

| Subpackage | Adapter | Optional dependency |
| --- | --- | --- |
| `serial` | `PySerialBackend` | The `serial` extra installs pyserial |
| `tcp` | `TcpClientBackend`, `TcpServerBackend` | Python sockets and TLS |
| `udp` | `UdpBackend` | Python sockets |
| `usb` | `UsbBackend` | The `usb` extra installs PyUSB and libusb-package |
| `usb` | `HidBackend` | Linux uses hidraw. The `hid` extra installs hidapi on Windows |
| `ethernet` | `EthernetBackend` | Windows uses Npcap. Linux uses packet sockets |

## Try a serial loopback

With the core, transports and pyserial wheels under `dist`, install the
serial extra in a virtual environment.

```sh
python -m pip install --no-index --find-links dist "protobench-transports[serial]"
```

The example uses pyserial's in-memory `loop://` endpoint. It needs no
physical port, network connection or running desktop application.

```python
import sys

from protobench_transports import SerialSettings
from protobench_transports.backends.serial import PySerialBackend

port = PySerialBackend(SerialSettings(port="loop://"), platform=sys.platform)
port.open()
try:
    port.write(b"ok", timeout_s=1)
    reply = port.read(2, timeout_s=1)
    if reply is not None:
        print(reply.data)
finally:
    port.close()
```

The expected output is `b'ok'`. An empty read on this adapter returns
`None`. A missing serial extra raises `ModuleNotFoundError` at open.

## Own the connection

Use one worker thread for opening, reading, writing and closing a backend.
Use finite read and write timeouts. Another thread can call `cancel()` to
request interruption, but a pending system call may continue until it
returns or times out. Wait for the owner to close the connection before
reusing the target. After cancellation, create a fresh backend instance
for USB, HID or Ethernet.

A stream read can return part of a message. Check the byte count from
`write()` and the `Chunk` returned by `read()` in the calling protocol.

USB, HID and Ethernet take the selected `DeviceInfo` and a callback that
returns a fresh `ScanResult`. The caller supplies the device inventory.
Pass the selected `DeviceKey` so the adapter can verify the selection on
open. The USB backend requires a bundled libusb library. If it or its
backend is unavailable, `open()` raises `UsbError` with the message key
`usb.error.library`.

For tests you can supply `load_serial` to `PySerialBackend`, `socket_factory`
to the network adapters, `factory` to `EthernetBackend`, or `load` to the USB
and HID adapters. Supply `backend` as well as `load` to replace libusb in
a USB test. The standalone tests in `packages/tests/test_backends.py`
show these adapters with synthetic devices.
