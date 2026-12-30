# Protocol simulator

Use a device file to model a command exchange on a virtual clock. The Python
API accepts a protocol and a device document. Opening either file is inert.
The caller selects a channel for framing, binds the two documents and opens
a loopback backend. This path never opens a physical port.

Save this protocol as `meter.json`.

```json
{
  "format": "protobench.protocol",
  "format_version": 1,
  "app": {"version": "1.0.0.0"},
  "protocol": {"id": "meter", "name": "Meter"},
  "defaults": {"layout": {"blocks": [{"id": "cmd", "kind": "code"}]}},
  "commands": [{
    "id": "read", "name": "Read", "code": "51",
    "response": {
      "match": {"mode": "echo"},
      "layout": {"blocks": [
        {"id": "cmd", "kind": "code"},
        {"id": "reading", "kind": "field", "type": "u8"},
        {"id": "check", "kind": "checksum", "algorithm": "XOR",
         "range": {"from": "cmd", "to": "reading"}}
      ]}
    }
  }]
}
```

Save its device as `device.json`.

```json
{
  "format": "protobench.device",
  "format_version": 1,
  "app": {"version": "1.0.0.0"},
  "protocol": "meter",
  "rules": [
    {"id": "cold", "command": "read", "values": {"reading": 42}, "delay_ms": 5},
    {"id": "warm", "command": "read", "after_ms": 1000, "values": {"reading": 43}}
  ]
}
```

Run the following from a Python environment with ProtoBench installed. Keep
file access and binding off the GUI thread.

```python
from pathlib import Path
from protobench import lazy
from protobench.domain.devices import ChannelKind
from protobench.domain.simulator import Scheduler
from protobench.infrastructure.formats import Codec
from protobench.infrastructure.formats.device import DeviceCodec
from protobench.infrastructure.formats.files import Files

devices = DeviceCodec(lazy.load)
protocol = Files(Codec(lazy.load), "1.0.0.0").read(Path("meter.json"))
device = Files(devices, "1.0.0.0").read(Path("device.json"))
meter = devices.bind(device, protocol, ChannelKind.SERIAL)
clock = Scheduler()
link = meter.loopback(clock)
link.open()
try:
    link.write(b"Q", 1)
    assert link.read(3, 0.004) is None
    assert link.read(3, 0.001).data == bytes.fromhex("51 2A 7B")
    clock.advance_to(1_000_000_000)
    link.write(b"Q", 1)
    assert link.read(3, 0).data == bytes.fromhex("51 2B 7A")
finally:
    link.close()
```

## Device format v1

JSON, YAML and INI follow the protocol interchange conventions. Use the
[device schema](packages/ui/src/protobench_ui/resources/schemas/device-v1.json) for structure.
The codec checks file budgets, duplicate IDs and assignments. Only known fields
affect behavior. Inspect `document.issues` for preserved extensions. Binding
requires a matching protocol ID, a supported response layout and one applicable
channel variant when the protocol declares variants. The optional `digest`
pins the protocol to the canonical `protocol.digest`.

- A rule specifies a command ID, optional `params` by parameter ID and an
  optional session `address`. The builder generates an exact request sample.
  Provide a rule for each parameter combination to recognize. Use uppercase
  spaced hex for byte values. Other requests stay silent.
- Supply `values` or `values_expr` by unbound response field or bit field ID.
  Each key has one source. Leave a trailing sequence of optional fields
  unassigned to emit a shorter reply. An optional bit block can be omitted
  when all of its fields are unbound. A missing value before a supplied one
  is an error. Expressions use the bounded frame language and
  request parameters. Binding evaluates each sample once. Request time is
  zero and response time is the rule's `after_ms` threshold. There is no live
  counter. The builder applies the channel's reply layout, computes lengths
  and checksums, then escapes the result. The receive decoder verifies the
  normal response before any fault is injected.
- The initial state defaults to `start`. A rule without `state` applies in the
  initial state. For the current state and request, the highest `after_ms`
  threshold reached since entering that state wins. The default threshold is
  zero. Ties are rejected. A matched `next_state` restarts the timer even
  when re-entering the same state. Disconnect clears partial input and queued
  replies. Reopening the same link preserves state and age. Calling
  `meter.device.reset()` clears queued replies and partial input, and starts
  the initial state at age zero at that instant. The shared clock and link
  fault schedule continue running. On a local server, call reset between
  polls. It also discards unsent output, including the remainder of a short
  write. Bytes already handed to the operating system can still arrive.
- `delay_ms` postpones a reply. Replies keep request order. Set `fault` to
  `silence`, `garbage` with a nonempty `garbage` byte string, `wrong_checksum`
  to change the first checksum before escaping, or `flood` with `count`
  between 2 and 256. Silence and garbage replace the entire reply.
- Optional `link` settings include `stall_until_ms` from first open,
  `late_ms` added to each delay, `chunk_size` and `gap_ms` for trickle reads,
  and paired `up_ms` and `down_ms` for repeating link outages.
- Loopback and UDP preserve whole request boundaries. TCP and PTY match
  complete request byte sequences across reads, skip noise and reject
  request sets where one sample occurs inside another. For a local server
  pass `meter.device` and `faults=meter.faults` to the corresponding factory
  in `protobench.infrastructure.simulator_net`. Use one binding per link.
- For IPv4 UDP, each request and reply must fit in 65507 bytes on the wire.
  This is checked when binding to UDP and when attaching to a UDP server.
  The server sends one datagram per reply by default. Explicitly setting
  `chunk_size` below the reply size injects a fault that sends each piece as
  a separate datagram. `gap_ms` spaces consecutive sends.
- Each device accepts up to 4096 rules, 65536 bytes per frame and 4 MiB of
  request and reply samples combined. A stream matcher has at most 131072
  states. The output queue holds up to 4096 frames or 1 MiB. A flood that
  would exceed the remaining capacity fails before adding any of its copies.
