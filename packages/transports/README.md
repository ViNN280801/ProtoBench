# ProtoBench Transports

Use the same byte transport interface for simulated devices and physical
adapters. The base installation needs Python 3.12 or 3.13 and the matching
version of `protobench-core`. It runs without Qt or device drivers.

## Run a simulated exchange

With the transport and core wheels in `dist`, run this command in a fresh
virtual environment.

```sh
python -m pip install --no-index --find-links dist --only-binary=:all: protobench-transports==0.1.0.0.dev0
```

Send four bytes and check that the simulated device echoes them back.

```python
from protobench_transports import Echo, LoopbackBackend, Scheduler

link = LoopbackBackend(Echo(), Scheduler())
link.open()
try:
    written = link.write(b"PING", 0.1)
    reply = link.read(4, 0.1)
    assert written == 4 and reply is not None and reply.data == b"PING"
finally:
    link.close()
```

Keep each `Backend` on one worker and use finite timeouts in seconds.
Another thread can call `cancel()` to request interruption. A blocking
operation may continue until its timeout. Wait for the worker to close
the connection. After cancellation, create a new backend for USB, HID or
Ethernet. Reads may return a partial chunk or `None` on timeout. Check the
byte count returned by each write.

## Choose a driver

Use the `serial` extra for pyserial, `usb` for PyUSB with libusb-package
or `hid` for hidapi on Windows. Linux HID uses hidraw. For an offline
installation include the corresponding wheels and dependencies in `dist`.
The default loaders import drivers when the adapter opens.

See [adapter examples](BACKENDS.md) in the source distribution. The library
uses the MIT licence in `LICENSE`. Optional drivers retain their own licences.
