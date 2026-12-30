# protobench-frames

Build and decode protocol frames on Python 3.12 and 3.13. The only runtime
dependency is the matching version of `protobench-core`. The caller supplies
bytes and timestamps. No GUI, device driver or network connection is required.

```python
from protobench_frames import Rejected, algorithm

crc = algorithm("CRC-16/MODBUS")
if isinstance(crc, Rejected):
    raise ValueError(crc.issues)
assert crc.compute(b"123456789") == 0x4B37
```

Use `resolve_and_build` to apply command settings and assemble a frame.
Use a separate `Deframer` per connection and peer for incremental decoding.
Pass monotonic timestamps in nanoseconds. Regex framing requires a
caller-supplied compiler with bounded execution. The desktop application's
regex adapter is outside this package.

`protobench_frames.events` defines the shared session events. `Rx` holds raw
input and `Frame` carries the decoded result when available. Match them by
`chunk_id` within a session. The engine and the optional observation library
use these same types, so a subscriber can accept events directly.

The MIT license for the code is in `LICENSE`. The CRC table uses parameters,
check values and residues from Greg Cook's *Catalogue of parametrised CRC
algorithms*. See `reveng-crc-catalogue.txt` for the sources and verification
of the 113 entries. Both notices are included in the wheel and source archive.
